"""Customer home delivery endpoints (services.customer_delivery).

Staff (orders:fulfill, branch scope):  /orders/{id}/delivery/assign|reassign|release, GET /orders/{id}/deliveries,
                                       GET /deliveries, GET /deliveries/drivers, GET /deliveries/{id}/proof/{kind}
Cash on delivery (payments:record):    GET /deliveries/cod, POST /deliveries/{id}/cod/settle
Driver (own deliveries only):          GET /driver/deliveries[/{id}], POST /driver/deliveries/{id}/pickup|start|deliver|fail
                                       (Idempotency-Key), POST /driver/deliveries/locations
Customer (own order only):             GET /customer/orders/{id}/delivery
"""
import asyncio
import json
import threading
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.api.v1.commerce import current_customer
from app.api.v1.driver import current_driver
from app.api.v1.tracking import _tx
from app.core.config import settings
from app.core.db import SessionLocal, get_db
from app.core.deps import accessible_location_ids, get_current_user, get_scoped_location, require_permission
from app.core.permissions import Perm
from app.models import (
    Customer, CustomerDelivery, CustomerDeliveryStatus, FailedDeliveryReturn, FailedReturnStatus, Order, OrderStatus, User,
)
from app.models.common import utcnow
from app.schemas import GpsBatchIn
from app.schemas.delivery import (
    AssignIn, CodCustodyOut, CustomerDeliveryOut, DecisionIn, DeliverIn, DriverDeliveryDetailOut, DriverDeliveryOut, EligibleDriverOut,
    FailedReturnOut, FailIn, InspectIn, LocationIngestOut, ReassignIn, ReleaseIn, ReturnRefundIn, SettleIn, StaffDeliveryOut,
)
from app.services import commerce, failed_returns, storage
from app.services import customer_delivery as svc
from app.services.transfers import TransferError

staff = APIRouter(tags=["customer delivery"])
driver = APIRouter(prefix="/driver", tags=["driver"])
customer = APIRouter(prefix="/customer", tags=["customer"])
Key = Header(..., alias="Idempotency-Key", min_length=8, max_length=100)
OptKey = Header(None, alias="Idempotency-Key", min_length=8, max_length=100)
FULFIL = Depends(require_permission(Perm.ORDERS_FULFILL))

_customer_streams: dict[int, int] = {}
_customer_streams_lock = threading.Lock()


# --- staff --------------------------------------------------------------------------------------------------------------

@staff.post("/orders/{order_id}/delivery/assign", response_model=StaffDeliveryOut)
def assign(order_id: int, body: AssignIn, key: str | None = OptKey, db: Session = Depends(get_db), user: User = FULFIL):
    with _tx(db):
        out = svc.staff_view(db, svc.assign(db, user, order_id, body.driver_user_id, key))
    return out


@staff.post("/orders/{order_id}/delivery/reassign", response_model=StaffDeliveryOut)
def reassign(order_id: int, body: ReassignIn, key: str | None = OptKey, db: Session = Depends(get_db), user: User = FULFIL):
    with _tx(db):
        out = svc.staff_view(db, svc.reassign(db, user, order_id, body.driver_user_id, body.reason, key))
    return out


@staff.post("/orders/{order_id}/delivery/release", response_model=StaffDeliveryOut)
def release(order_id: int, body: ReleaseIn, db: Session = Depends(get_db), user: User = FULFIL):
    with _tx(db):
        out = svc.staff_view(db, svc.release(db, user, order_id, body.reason))
    return out


@staff.get("/orders/{order_id}/deliveries", response_model=list[StaffDeliveryOut])
def order_deliveries(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    with _tx(db):
        o = commerce.get_order(db, user, order_id)
        out = [svc.staff_view(db, d) for d in db.scalars(select(CustomerDelivery).where(CustomerDelivery.order_id == o.id).order_by(CustomerDelivery.id))]
    return out


@staff.get("/deliveries", response_model=list[StaffDeliveryOut])
def deliveries(status: CustomerDeliveryStatus | None = None, location_id: int | None = None, driver_user_id: int | None = None,
               limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db),
               user: User = Depends(require_permission(Perm.ORDERS_READ))):
    stmt = select(CustomerDelivery).where(CustomerDelivery.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(CustomerDelivery.location_id.in_(allowed))
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(CustomerDelivery.location_id == location_id)
    if status is not None:
        stmt = stmt.where(CustomerDelivery.status == status)
    if driver_user_id is not None:
        stmt = stmt.where(CustomerDelivery.driver_user_id == driver_user_id)
    return [svc.staff_view(db, d) for d in db.scalars(stmt.order_by(CustomerDelivery.id.desc()).limit(limit).offset(offset))]


@staff.get("/deliveries/drivers", response_model=list[EligibleDriverOut])
def eligible_drivers(location_id: int, db: Session = Depends(get_db), user: User = FULFIL):
    get_scoped_location(db, user, location_id)
    return svc.eligible_drivers(db, user, location_id)


@staff.get("/deliveries/cod", response_model=list[CodCustodyOut])
def cod_custody(location_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_RECORD))):
    if location_id is not None:
        get_scoped_location(db, user, location_id)
    return svc.cod_custody(db, user, location_id)


@staff.post("/deliveries/{delivery_id}/cod/settle", response_model=StaffDeliveryOut)
def settle_cod(delivery_id: int, body: SettleIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_RECORD))):
    with _tx(db):
        out = svc.staff_view(db, svc.settle_cod(db, user, delivery_id, body.reference))
    return out


# --- failed delivery: redelivery or final return ---------------------------------------------------------------------------

@staff.post("/orders/{order_id}/delivery/decision", response_model=FailedReturnOut | None)
def decide(order_id: int, body: DecisionIn, key: str | None = OptKey, db: Session = Depends(get_db), user: User = FULFIL):
    """After a failed attempt: redeliver (the hold is resolved; assign a driver again) or send the goods back for good."""
    with _tx(db):
        failed_returns.decide(db, user, order_id, body.decision, body.note, key)
        ret = failed_returns.return_for_order(db, order_id) if body.decision == "return" else None
        out = failed_returns.staff_view(db, ret) if ret else None
    return out


@staff.get("/orders/{order_id}/delivery/return", response_model=FailedReturnOut | None)
def order_return(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    with _tx(db):
        o = commerce.get_order(db, user, order_id)
        ret = failed_returns.return_for_order(db, o.id)
        out = failed_returns.staff_view(db, ret) if ret else None
    return out


@staff.post("/orders/{order_id}/delivery/return/inspect", response_model=FailedReturnOut)
def inspect_return(order_id: int, body: InspectIn, key: str = Key, db: Session = Depends(get_db),
                   user: User = Depends(require_permission(Perm.RETURNS_MANAGE))):
    with _tx(db):
        ret = failed_returns.inspect(db, user, order_id, [ln.model_dump() for ln in body.lines], body.note, key)
        out = failed_returns.staff_view(db, ret)
    return out


@staff.post("/orders/{order_id}/delivery/return/refund", response_model=FailedReturnOut)
def refund_return(order_id: int, body: ReturnRefundIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REFUNDS_INITIATE))):
    with _tx(db):
        ret = failed_returns.refund(db, user, order_id, body.offline_reference)
        out = failed_returns.staff_view(db, ret)
    return out


@staff.get("/deliveries/returns", response_model=list[FailedReturnOut])
def failed_returns_list(status: FailedReturnStatus | None = None, location_id: int | None = None, limit: int = Query(50, le=200), offset: int = 0,
                        db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    stmt = select(FailedDeliveryReturn).where(FailedDeliveryReturn.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(FailedDeliveryReturn.location_id.in_(allowed))
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(FailedDeliveryReturn.location_id == location_id)
    if status is not None:
        stmt = stmt.where(FailedDeliveryReturn.status == status)
    return [failed_returns.staff_view(db, r) for r in db.scalars(stmt.order_by(FailedDeliveryReturn.id.desc()).limit(limit).offset(offset))]


@staff.get("/deliveries/{delivery_id}/proof/{kind}")
def proof(delivery_id: int, kind: str, db: Session = Depends(get_db), user: User = FULFIL):
    """Delivery photo / signature for branch staff of that order (no public URL exists for them)."""
    if kind not in ("photo", "signature"):
        raise HTTPException(404, "Not found")
    d = db.scalar(select(CustomerDelivery).where(CustomerDelivery.id == delivery_id, CustomerDelivery.org_id == user.org_id))
    if d is None:
        raise HTTPException(404, "Not found")
    with _tx(db):
        commerce.get_order(db, user, d.order_id)
    key, ctype = (d.photo_key, d.photo_type) if kind == "photo" else (d.signature_key, d.signature_type)
    if key is None:
        raise HTTPException(404, "Not found")
    return Response(storage.storage().get(key), media_type=ctype,
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


# --- driver -------------------------------------------------------------------------------------------------------------

@driver.get("/deliveries", response_model=list[DriverDeliveryOut])
def my_deliveries(scope: str = Query("active", pattern="^(active|history)$"), limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
                  db: Session = Depends(get_db), user: User = Depends(current_driver)):
    stmt = select(CustomerDelivery).where(CustomerDelivery.org_id == user.org_id, CustomerDelivery.driver_user_id == user.id)
    # active work: live attempts, and failed attempts whose goods are still with the driver (awaiting the store's decision,
    # or a final return to bring back to the store)
    later = CustomerDelivery.__table__.alias("later_attempt")
    holding = (CustomerDelivery.status == CustomerDeliveryStatus.FAILED) & Order.status.in_((OrderStatus.EXCEPTION,)) & ~exists().where(
        FailedDeliveryReturn.delivery_id == CustomerDelivery.id, FailedDeliveryReturn.status != FailedReturnStatus.AWAITING_DRIVER) & ~exists().where(
        later.c.order_id == CustomerDelivery.order_id, later.c.id > CustomerDelivery.id)
    stmt = stmt.join(Order, Order.id == CustomerDelivery.order_id)
    if scope == "active":
        stmt = stmt.where(CustomerDelivery.status.in_(svc.LIVE) | holding).order_by(CustomerDelivery.id)
    else:
        stmt = stmt.where(CustomerDelivery.status.not_in(svc.LIVE) & ~holding).order_by(CustomerDelivery.updated_at.desc(), CustomerDelivery.id.desc())
    return svc.driver_view(db, list(db.scalars(stmt.limit(limit).offset(offset))))


def _mine(db: Session, user: User, delivery_id: int) -> CustomerDelivery:
    d = db.scalar(select(CustomerDelivery).where(CustomerDelivery.id == delivery_id, CustomerDelivery.org_id == user.org_id,
                                                 CustomerDelivery.driver_user_id == user.id))
    if d is None:
        raise HTTPException(404, "Delivery not found")
    return d


@driver.get("/deliveries/{delivery_id}", response_model=DriverDeliveryDetailOut)
def my_delivery(delivery_id: int, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    return svc.driver_view(db, [_mine(db, user, delivery_id)], detail=True)[0]


def _act(db: Session, fn) -> dict:
    """Runs one driver action (ownership and replay are checked by the service) and returns the fresh delivery."""
    with _tx(db):
        d = fn()
    db.expire_all()
    return svc.driver_view(db, [db.get(CustomerDelivery, d.id)], detail=True)[0]


@driver.post("/deliveries/{delivery_id}/pickup", response_model=DriverDeliveryDetailOut)
def pickup(delivery_id: int, key: str = Key, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    return _act(db, lambda: svc.pickup(db, user, delivery_id, key))


@driver.post("/deliveries/{delivery_id}/start", response_model=DriverDeliveryDetailOut)
def start(delivery_id: int, key: str = Key, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    return _act(db, lambda: svc.start(db, user, delivery_id, key))


@driver.post("/deliveries/{delivery_id}/deliver", response_model=DriverDeliveryDetailOut)
def deliver(delivery_id: int, body: DeliverIn, key: str = Key, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    return _act(db, lambda: svc.deliver(db, user, delivery_id, body.model_dump(), key))


@driver.post("/deliveries/{delivery_id}/fail", response_model=DriverDeliveryDetailOut)
def fail(delivery_id: int, body: FailIn, key: str = Key, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    return _act(db, lambda: svc.fail(db, user, delivery_id, body.reason, body.note, key))


@driver.post("/deliveries/{delivery_id}/return", response_model=DriverDeliveryDetailOut)
def return_to_branch(delivery_id: int, key: str = Key, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    """The goods of a failed delivery are handed back at the originating store (after the store chose a final return)."""
    with _tx(db):
        failed_returns.driver_return(db, user, delivery_id, key)
    db.expire_all()
    return svc.driver_view(db, [_mine(db, user, delivery_id)], detail=True)[0]


@driver.post("/deliveries/locations", response_model=LocationIngestOut)
def locations(body: GpsBatchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    with _tx(db):
        out = svc.ingest_location(db, user, [e.model_dump() for e in body.events])
    return out


# --- customer -----------------------------------------------------------------------------------------------------------

@customer.get("/orders/{order_id}/delivery", response_model=CustomerDeliveryOut | None)
def my_order_delivery(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = svc.customer_view(db, c, order_id)
    return out


@customer.get("/orders/{order_id}/tracking/stream")
async def customer_tracking_stream(
    order_id: int,
    request: Request,
    max_seconds: int = Query(300, ge=1, le=600),
    c: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    """Server-Sent Events with authoritative live delivery tracking for the customer's own order.
    Emits an initial snapshot immediately, then streams location or status updates when state changes.
    Ends location sharing and closes with a terminal event when the delivery completes, fails, or is cancelled."""
    cid, token_version = c.id, c.token_version
    # Verify order exists and belongs to this customer
    try:
        commerce.customer_order(db, c, order_id)
    except TransferError as e:
        raise HTTPException(e.status_code, e.detail)

    with _customer_streams_lock:
        if _customer_streams.get(cid, 0) >= settings.stream_max_per_user:
            raise HTTPException(429, "Too many open tracking streams")
        _customer_streams[cid] = _customer_streams.get(cid, 0) + 1

    async def gen():
        last_sig = None
        started = last_beat = time.monotonic()
        seq = 0
        try:
            yield "retry: 3000\n\n"
            while time.monotonic() - started < max_seconds:
                if await request.is_disconnected():
                    break

                def _get_state():
                    with SessionLocal() as s:
                        curr_c = s.get(Customer, cid)
                        if curr_c is None or curr_c.status.value != "active" or curr_c.token_version != token_version:
                            return "revoked", None
                        try:
                            snap = svc.customer_tracking_snapshot(s, curr_c, order_id)
                            return "ok", snap
                        except TransferError:
                            return "revoked", None

                status, snapshot = await asyncio.to_thread(_get_state)
                if status == "revoked":
                    yield "event: revoked\ndata: {}\n\n"
                    return

                if snapshot is not None:
                    loc = snapshot.get("location") or {}
                    sig = (
                        snapshot.get("delivery_id"),
                        snapshot.get("status"),
                        snapshot.get("location_status"),
                        str(loc.get("lat")),
                        str(loc.get("lng")),
                        str(loc.get("recorded_at")),
                        snapshot.get("is_terminal"),
                        snapshot.get("return_status"),
                    )
                    if sig != last_sig:
                        last_sig = sig
                        seq += 1
                        deliv_id = snapshot.get("delivery_id") or 0
                        eid = f"{order_id}-{deliv_id}-{seq}"
                        payload = CustomerDeliveryOut(**snapshot).model_dump(mode="json")
                        yield f"event: tracking\nid: {eid}\ndata: {json.dumps(payload)}\n\n"

                    if snapshot.get("is_terminal"):
                        seq += 1
                        deliv_id = snapshot.get("delivery_id") or 0
                        eid = f"{order_id}-{deliv_id}-{seq}"
                        payload = CustomerDeliveryOut(**snapshot).model_dump(mode="json")
                        yield f"event: terminal\nid: {eid}\ndata: {json.dumps(payload)}\n\n"
                        return

                now_mono = time.monotonic()
                if now_mono - last_beat > 15:
                    last_beat = now_mono
                    yield f": ping {utcnow().isoformat()}\n\n"

                await asyncio.sleep(2)
        finally:
            with _customer_streams_lock:
                _customer_streams[cid] = max(0, _customer_streams.get(cid, 1) - 1)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
