"""Customer home delivery by drivers (models.delivery).

Lifecycle of one attempt:  ASSIGNED --pickup--> PICKED_UP --start--> OUT_FOR_DELIVERY --deliver--> DELIVERED
                                                        \\--fail--> FAILED (order on hold: delivery_failed exception)
                           ASSIGNED --release / reassign / order cancelled--> RELEASED
The order follows through commerce.delivery_transition (dispatched at pickup: stock leaves the branch; out for delivery;
delivered), so the customer's tracking history and notifications are the order's own recorded events.

Rules:
* Staff with orders:fulfill and access to the order's branch assign, reassign and release. The driver must be an active
  driver of the same organization whose location scope includes the branch, with a valid licence and not off duty.
* One live attempt per order (partial unique index + order row lock): concurrent assignments cannot both win.
* Only the assigned driver acts on an attempt (404 for anyone else). Every driver and staff action is recorded in the
  append-only event history with its Idempotency-Key: a replay returns the first result; a key reused for something
  else is refused.
* Cash on delivery: the driver records collecting exactly the order total (custody). The order is paid only when branch
  staff with payments:record take the cash over (commerce.record_payment, unchanged), which settles the custody.
* Location: accepted only while one of the driver's deliveries is out for delivery. The customer sees the driver's latest
  position for their own order only while it is out for delivery and the fix is fresh; never a route, history or ETA.
"""
import hashlib
import json
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, Role, has_permission
from app.models import (
    CodStatus, Customer, CustomerDelivery, CustomerDeliveryEvent, CustomerDeliveryStatus, DriverAvailability, DriverLocationEvent,
    DriverProfile, FulfillmentType, Location, Order, OrderExceptionKind, OrderItem, OrderStatus, PaymentMethod, PaymentStatus, User,
)
from app.models.common import utcnow
from app.services import audit, commerce, fleet, storage
from app.services.transfers import TransferError

S = CustomerDeliveryStatus
O = OrderStatus  # noqa: E741
LIVE = (S.ASSIGNED, S.PICKED_UP, S.OUT_FOR_DELIVERY)
ASSIGNABLE_ORDER = (O.CONFIRMED, O.PICKING, O.PACKED, O.READY_FOR_DISPATCH, O.DISPATCHED, O.OUT_FOR_DELIVERY)
FAILURE_REASONS = {
    "customer_unavailable": "Customer not available",
    "address_not_found": "Address not found",
    "refused": "Customer refused the delivery",
    "payment_not_ready": "Cash not ready for cash on delivery",
    "unsafe_access": "Could not reach the address safely",
    "damaged_in_transit": "Goods damaged on the way",
    "other": "Other",
}


# --- helpers ---------------------------------------------------------------------------------------------------------

def _event(db: Session, d: CustomerDelivery, action: str, actor: User | None, key: str | None = None, **details) -> None:
    db.add(CustomerDeliveryEvent(org_id=d.org_id, delivery_id=d.id, order_id=d.order_id, action=action,
                                 actor_user_id=actor.id if actor else None, idempotency_key=key, details=details))
    audit.record(db, actor, d.org_id, f"customer_delivery.{action}", "order", d.order_id, location_id=d.location_id,
                 data={"delivery_id": d.id, **details})


def _flush_event(db: Session) -> None:
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "This request was already recorded; refresh and try again")


def _replay(db: Session, user: User, key: str | None, action: str, delivery_id: int | None = None) -> CustomerDelivery | None:
    """The delivery a previous request with this key acted on, or None. A key reused for a different action is refused."""
    if key is None:
        return None
    ev = db.scalar(select(CustomerDeliveryEvent).where(CustomerDeliveryEvent.org_id == user.org_id, CustomerDeliveryEvent.idempotency_key == key))
    if ev is None:
        return None
    if ev.action != action or ev.actor_user_id != user.id or (delivery_id is not None and ev.delivery_id != delivery_id):
        raise TransferError(409, "Idempotency-Key was already used for a different request")
    return db.get(CustomerDelivery, ev.delivery_id)


def _live(db: Session, order_id: int, lock: bool = False) -> CustomerDelivery | None:
    stmt = select(CustomerDelivery).where(CustomerDelivery.order_id == order_id, CustomerDelivery.status.in_(LIVE))
    if lock:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def _require_staff(db: Session, user: User, o: Order) -> None:
    if not has_permission(user.role, Perm.ORDERS_FULFILL):
        raise TransferError(403, "Insufficient permissions")


def eligible_driver(db: Session, user: User, o: Order, driver_user_id: int) -> tuple[User, DriverProfile]:
    drv = db.get(User, driver_user_id)
    if drv is None or drv.org_id != o.org_id or drv.role != Role.DRIVER:
        raise TransferError(404, "Driver not found")
    if not drv.is_active:
        raise TransferError(422, "This driver account is deactivated")
    prof = db.scalar(select(DriverProfile).where(DriverProfile.user_id == drv.id, DriverProfile.org_id == o.org_id))
    if prof is None:
        raise TransferError(422, "This driver has no driver profile (licence) yet")
    if prof.availability in (DriverAvailability.OFF_DUTY, DriverAvailability.INACTIVE):
        raise TransferError(409, f"Driver {prof.driver_code} is {prof.availability.value.replace('_', ' ')}")
    if issues := fleet.blocking(fleet.driver_compliance(prof)):
        raise TransferError(422, {"message": "The driver's licence is not valid", "issues": issues})
    allowed = accessible_location_ids(db, drv)
    if allowed is not None and o.location_id not in allowed:
        raise TransferError(422, "This driver does not work at the order's branch")
    return drv, prof


def eligible_drivers(db: Session, user: User, location_id: int) -> list[dict]:
    """Drivers who may be assigned deliveries of this branch, with their current load (live customer deliveries)."""
    rows = []
    loads = dict(db.execute(select(CustomerDelivery.driver_user_id, func.count()).where(
        CustomerDelivery.org_id == user.org_id, CustomerDelivery.status.in_(LIVE)).group_by(CustomerDelivery.driver_user_id)).all())
    for u, p in db.execute(select(User, DriverProfile).join(DriverProfile, DriverProfile.user_id == User.id).where(
            User.org_id == user.org_id, User.role == Role.DRIVER, User.is_active,
            DriverProfile.availability.not_in((DriverAvailability.OFF_DUTY, DriverAvailability.INACTIVE))).order_by(User.full_name)):
        allowed = accessible_location_ids(db, u)
        if allowed is not None and location_id not in allowed:
            continue
        if fleet.blocking(fleet.driver_compliance(p)):
            continue
        rows.append({"user_id": u.id, "name": u.full_name, "driver_code": p.driver_code, "availability": p.availability.value,
                     "live_deliveries": loads.get(u.id, 0)})
    return rows


def _notify_driver(db: Session, d: CustomerDelivery, o: Order, kind: str, title: str, dedup: str, user_id: int | None = None) -> None:
    from app.services import driver as driver_svc
    branch = db.get(Location, d.location_id)
    area = (o.delivery_address or {}).get("city") or ""
    driver_svc.notify(db, user_id or d.driver_user_id, d.org_id, kind, title, f"Order {o.reference}: {branch.name} → {area}".rstrip(" →"), dedup)


# --- staff: assignment -----------------------------------------------------------------------------------------------

def assign(db: Session, user: User, order_id: int, driver_user_id: int, key: str | None) -> CustomerDelivery:
    if (prior := _replay(db, user, key, "assigned")) is not None:
        return prior
    o = commerce.get_order(db, user, order_id, lock=True)              # branch scope; serializes assignments of this order
    _require_staff(db, user, o)
    if o.fulfillment_type != FulfillmentType.DELIVERY:
        raise TransferError(409, "Pickup orders are collected at the store, not delivered")
    if o.status not in ASSIGNABLE_ORDER:
        raise TransferError(409, f"A {o.status.value.replace('_', ' ')} order cannot be assigned for delivery")
    drv, prof = eligible_driver(db, user, o, driver_user_id)
    from app.services import robotics
    if robotics.live_mission(db, o.id) is not None:                     # one live delivery agent per order
        raise TransferError(409, "The order is assigned to a delivery robot; cancel the robot mission first")
    live = _live(db, o.id, lock=True)
    if live is not None:
        if live.driver_user_id == drv.id:
            return live                                                  # the same booking again: no-op
        raise TransferError(409, "The order already has a driver; reassign instead")
    attempts = db.scalar(select(func.count()).select_from(CustomerDelivery).where(
        CustomerDelivery.order_id == o.id, CustomerDelivery.status.in_((S.FAILED, S.DELIVERED)))) or 0
    cod_due = o.payment_method == PaymentMethod.CASH_ON_DELIVERY and o.payment_status == PaymentStatus.PENDING
    d = CustomerDelivery(org_id=o.org_id, order_id=o.id, location_id=o.location_id, driver_user_id=drv.id, attempt=attempts + 1,
                         status=S.ASSIGNED, assigned_by=user.id, cod_status=CodStatus.DUE if cod_due else CodStatus.NOT_APPLICABLE,
                         cod_amount=o.grand_total if cod_due else None, version=0)
    db.add(d)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "The order was assigned concurrently; refresh and try again")
    _event(db, d, "assigned", user, key, driver_user_id=drv.id, attempt=d.attempt)
    _flush_event(db)
    _notify_driver(db, d, o, "delivery.assigned", "New customer delivery", f"cdel-assign:{d.id}")
    return d


def reassign(db: Session, user: User, order_id: int, driver_user_id: int, reason: str, key: str | None) -> CustomerDelivery:
    if (prior := _replay(db, user, key, "assigned")) is not None:
        return prior
    o = commerce.get_order(db, user, order_id, lock=True)
    _require_staff(db, user, o)
    live = _live(db, o.id, lock=True)
    if live is None:
        raise TransferError(409, "The order has no driver to replace; assign one")
    if live.driver_user_id == driver_user_id:
        return live
    if live.status != S.ASSIGNED:
        raise TransferError(409, "The goods are already with the driver; record a failed delivery first, then reassign")
    eligible_driver(db, user, o, driver_user_id)
    _release(db, user, live, f"reassigned: {reason}", "reassigned")
    _notify_driver(db, live, o, "delivery.unassigned", "Customer delivery reassigned", f"cdel-unassign:{live.id}")
    db.flush()
    return assign(db, user, order_id, driver_user_id, key)


def _release(db: Session, user: User | None, d: CustomerDelivery, reason: str, action: str = "released") -> None:
    d.status, d.released_at, d.release_reason, d.version = S.RELEASED, utcnow(), reason[:300], d.version + 1
    _event(db, d, action, user, reason=reason)


def release(db: Session, user: User, order_id: int, reason: str) -> CustomerDelivery:
    o = commerce.get_order(db, user, order_id, lock=True)
    _require_staff(db, user, o)
    live = _live(db, o.id, lock=True)
    if live is None:
        raise TransferError(409, "The order has no driver assigned")
    if live.status != S.ASSIGNED:
        raise TransferError(409, "The goods are already with the driver; record a failed delivery instead")
    _release(db, user, live, reason)
    _notify_driver(db, live, o, "delivery.unassigned", "Customer delivery cancelled", f"cdel-release:{live.id}")
    return live


def on_order_cancelled(db: Session, o: Order, user: User | None, reason: str) -> None:
    """Order cancelled before it left the store: its pending assignment is released (the driver is told)."""
    live = _live(db, o.id, lock=True)
    if live is not None and live.status == S.ASSIGNED:
        _release(db, user, live, f"order cancelled: {reason}")
        _notify_driver(db, live, o, "delivery.unassigned", "Customer delivery cancelled", f"cdel-release:{live.id}")


# --- driver actions ----------------------------------------------------------------------------------------------------

def _own(db: Session, driver: User, delivery_id: int) -> tuple[CustomerDelivery, Order]:
    if driver.role != Role.DRIVER:
        raise TransferError(403, "The driver app is for driver accounts only")
    d = db.scalar(select(CustomerDelivery).where(CustomerDelivery.id == delivery_id, CustomerDelivery.org_id == driver.org_id,
                                                 CustomerDelivery.driver_user_id == driver.id))
    if d is None:
        raise TransferError(404, "Delivery not found")
    o = db.scalar(select(Order).where(Order.id == d.order_id).with_for_update().execution_options(populate_existing=True))
    d = db.scalar(select(CustomerDelivery).where(CustomerDelivery.id == d.id).with_for_update().execution_options(populate_existing=True))
    return d, o


def pickup(db: Session, driver: User, delivery_id: int, key: str) -> CustomerDelivery:
    """Handover at the branch: the order is dispatched (stock leaves the branch's ledger)."""
    if (prior := _replay(db, driver, key, "picked_up", delivery_id)) is not None:
        return prior
    d, o = _own(db, driver, delivery_id)
    if d.status != S.ASSIGNED:
        raise TransferError(409, f"Pickup is confirmed once, before departure (the delivery is {d.status.value.replace('_', ' ')})")
    if o.status == O.EXCEPTION:
        raise TransferError(409, "The order is on hold at the branch; ask the store to resolve it first")
    if o.status == O.READY_FOR_DISPATCH:
        commerce.delivery_transition(db, driver, o, O.DISPATCHED, delivery_id=d.id)
    elif o.status not in (O.DISPATCHED, O.OUT_FOR_DELIVERY):          # a repeat attempt: the goods already left once
        raise TransferError(409, "The store has not marked this order ready for dispatch yet")
    d.status, d.picked_up_at, d.version = S.PICKED_UP, utcnow(), d.version + 1
    _event(db, d, "picked_up", driver, key)
    _flush_event(db)
    return d


def start(db: Session, driver: User, delivery_id: int, key: str) -> CustomerDelivery:
    if (prior := _replay(db, driver, key, "out_for_delivery", delivery_id)) is not None:
        return prior
    d, o = _own(db, driver, delivery_id)
    if d.status != S.PICKED_UP:
        raise TransferError(409, "Confirm pickup at the store before leaving" if d.status == S.ASSIGNED
                            else f"The delivery is already {d.status.value.replace('_', ' ')}")
    if o.status == O.EXCEPTION:
        raise TransferError(409, "The order is on hold at the branch; ask the store to resolve it first")
    commerce.delivery_transition(db, driver, o, O.OUT_FOR_DELIVERY, delivery_id=d.id)
    d.status, d.out_for_delivery_at, d.version = S.OUT_FOR_DELIVERY, utcnow(), d.version + 1
    _event(db, d, "out_for_delivery", driver, key)
    _flush_event(db)
    return d


def _store(data_b64: str | None, ctype: str | None, what: str) -> tuple[str | None, str | None]:
    from app.services.tracking import _decode
    data = _decode(data_b64)
    if data is None:
        return None, None
    try:
        ctype = storage.sniff(data, ctype or "")
    except storage.StorageError as e:
        raise TransferError(422, f"{what}: {e}")
    return storage.storage().put(data), ctype


def deliver(db: Session, driver: User, delivery_id: int, body: dict, key: str) -> CustomerDelivery:
    """Proof of delivery (recipient + photo and/or signature) and, for cash on delivery, the exact total collected."""
    if (prior := _replay(db, driver, key, "delivered", delivery_id)) is not None:
        return prior
    d, o = _own(db, driver, delivery_id)
    if d.status != S.OUT_FOR_DELIVERY:
        raise TransferError(409, "Start the delivery before confirming it" if d.status in (S.ASSIGNED, S.PICKED_UP)
                            else f"The delivery is already {d.status.value.replace('_', ' ')}")
    if o.status != O.OUT_FOR_DELIVERY:
        raise TransferError(409, "The order is on hold at the branch; ask the store to resolve it first")
    if not body.get("photo_base64") and not body.get("signature_base64"):
        raise TransferError(422, "Add a photo of the delivered goods or the recipient's signature")
    cod = None
    if d.cod_status == CodStatus.DUE:
        got = body.get("cod_collected_amount")
        if got is None:
            raise TransferError(422, f"Cash on delivery: enter the cash collected ({o.currency} {d.cod_amount})")
        if Decimal(str(got)).quantize(Decimal("0.01")) != d.cod_amount:
            raise TransferError(422, f"Collect exactly the order total {o.currency} {d.cod_amount}; partial payments are not accepted")
        cod = d.cod_amount
    photo, ptype = _store(body.get("photo_base64"), body.get("photo_content_type"), "photo")
    sig, stype = _store(body.get("signature_base64"), body.get("signature_content_type") or "image/png", "signature")
    now = utcnow()
    commerce.delivery_transition(db, driver, o, O.DELIVERED, delivery_id=d.id)
    d.status, d.delivered_at, d.version = S.DELIVERED, now, d.version + 1
    d.recipient_name, d.recipient_relation = body["recipient_name"], body.get("recipient_relation")
    d.pod_lat, d.pod_lng, d.pod_notes = body.get("lat"), body.get("lng"), body.get("notes")
    d.photo_key, d.photo_type, d.signature_key, d.signature_type = photo, ptype, sig, stype
    if cod is not None:
        d.cod_status, d.cod_collected_amount, d.cod_collected_at = CodStatus.COLLECTED, cod, now
    _event(db, d, "delivered", driver, key, has_photo=photo is not None, has_signature=sig is not None,
           cod_collected=str(cod) if cod is not None else None,
           request=hashlib.sha256(json.dumps({k: v for k, v in body.items() if not k.endswith("_base64")}, sort_keys=True, default=str).encode()).hexdigest())
    _flush_event(db)
    return d


def fail(db: Session, driver: User, delivery_id: int, reason: str, note: str, key: str) -> CustomerDelivery:
    """Failed attempt: the order goes on hold (delivery_failed) for the branch; the driver brings the goods back."""
    if (prior := _replay(db, driver, key, "failed", delivery_id)) is not None:
        return prior
    if reason not in FAILURE_REASONS:
        raise TransferError(422, "Unknown failure reason")
    d, o = _own(db, driver, delivery_id)
    if d.status not in (S.PICKED_UP, S.OUT_FOR_DELIVERY):
        raise TransferError(409, "Only a delivery you have picked up can fail; ask the store to unassign it otherwise")
    d.status, d.failed_at, d.failure_reason, d.failure_note, d.version = S.FAILED, utcnow(), reason, note, d.version + 1
    if o.status != O.EXCEPTION:
        commerce.raise_exception(db, o, OrderExceptionKind.DELIVERY_FAILED, f"{FAILURE_REASONS[reason]}: {note}"[:1000], user=driver)
    _event(db, d, "failed", driver, key, reason=reason)
    _flush_event(db)
    return d


# --- driver location ----------------------------------------------------------------------------------------------------

def ingest_location(db: Session, driver: User, events: list[dict]) -> dict:
    if driver.role != Role.DRIVER:
        raise TransferError(403, "Only drivers can submit app GPS")
    started = db.scalar(select(func.min(CustomerDelivery.out_for_delivery_at)).where(
        CustomerDelivery.org_id == driver.org_id, CustomerDelivery.driver_user_id == driver.id, CustomerDelivery.status == S.OUT_FOR_DELIVERY))
    if started is None:
        raise TransferError(409, "No customer delivery is out for delivery; location is only accepted during one")
    now = utcnow()
    recent = db.scalar(select(func.count()).select_from(DriverLocationEvent).where(
        DriverLocationEvent.driver_user_id == driver.id, DriverLocationEvent.received_at >= now - timedelta(minutes=1)))
    if recent + len(events) > settings.gps_max_events_per_minute:
        raise TransferError(429, "Too many location updates; slow down")
    earliest = max(now - timedelta(hours=settings.gps_max_age_hours), started - timedelta(minutes=10))
    latest_ok = now + timedelta(seconds=settings.gps_max_future_skew_seconds)
    accepted = duplicates = 0
    rejected = []
    for e in events:
        ts = e["recorded_at"]
        if ts.tzinfo is None or ts > latest_ok or ts < earliest:
            rejected.append({"event_id": e["event_id"], "reason": "recorded_at outside the delivery window"})
            continue
        try:
            lat = float(e["lat"])
            lng = float(e["lng"])
        except (ValueError, TypeError):
            rejected.append({"event_id": e["event_id"], "reason": "invalid coordinates"})
            continue
        if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lng <= 180.0):
            rejected.append({"event_id": e["event_id"], "reason": "coordinates out of bounds"})
            continue
        acc = e.get("accuracy_m")
        if acc is not None:
            try:
                acc_val = float(acc)
                if acc_val < 0 or acc_val > 5000:
                    rejected.append({"event_id": e["event_id"], "reason": "implausible accuracy"})
                    continue
            except (ValueError, TypeError):
                rejected.append({"event_id": e["event_id"], "reason": "invalid accuracy"})
                continue
        heading = e.get("heading_deg")
        if heading is not None:
            try:
                heading = float(heading) % 360.0
            except (ValueError, TypeError):
                heading = None
        speed = e.get("speed_kmh")
        if speed is not None:
            try:
                speed_val = float(speed)
                speed = None if (speed_val < 0 or speed_val > 250) else speed_val
            except (ValueError, TypeError):
                speed = None
        res = db.execute(pg_insert(DriverLocationEvent).values(
            org_id=driver.org_id, driver_user_id=driver.id, lat=lat, lng=lng, accuracy_m=acc,
            speed_kmh=speed, heading_deg=heading, recorded_at=ts, received_at=now, event_id=e["event_id"],
        ).on_conflict_do_nothing(constraint="uq_driver_location_event").returning(DriverLocationEvent.id)).scalar()
        if res is None:
            duplicates += 1
        else:
            accepted += 1
    return {"accepted": accepted, "duplicates": duplicates, "rejected": rejected}


def purge_locations(db: Session) -> int:
    from sqlalchemy import delete
    cutoff = utcnow() - timedelta(days=settings.gps_retention_days)
    return db.execute(delete(DriverLocationEvent).where(DriverLocationEvent.recorded_at < cutoff)).rowcount or 0


# --- cash on delivery ----------------------------------------------------------------------------------------------------

def settle_cod(db: Session, user: User, delivery_id: int, reference: str) -> CustomerDelivery:
    """Branch staff take over the cash a driver collected: recorded as the order's payment (existing rules)."""
    d = db.scalar(select(CustomerDelivery).where(CustomerDelivery.id == delivery_id, CustomerDelivery.org_id == user.org_id))
    if d is None:
        raise TransferError(404, "Delivery not found")
    commerce.get_order(db, user, d.order_id)                           # branch scope (404 outside it)
    if d.cod_status == CodStatus.SETTLED:
        if d.cod_reference == reference:
            return d
        raise TransferError(409, "This cash was already settled")
    if d.cod_status != CodStatus.COLLECTED:
        raise TransferError(409, "No cash collected on this delivery")
    commerce.record_payment(db, user, d.order_id, d.cod_collected_amount, reference)    # payments:record, exact total
    db.flush()                                          # on_cash_recorded marked this delivery settled (same session object)
    return d


def on_cash_recorded(db: Session, user: User, o: Order, reference: str) -> None:
    d = db.scalar(select(CustomerDelivery).where(CustomerDelivery.order_id == o.id, CustomerDelivery.cod_status == CodStatus.COLLECTED)
                  .with_for_update())
    if d is not None:
        d.cod_status, d.cod_settled_at, d.cod_settled_by, d.cod_reference, d.version = CodStatus.SETTLED, utcnow(), user.id, reference, d.version + 1
        _event(db, d, "cod_settled", user, amount=str(d.cod_collected_amount), reference=reference)
    # cash recorded by staff before the driver got to the door: nothing is left to collect
    live = _live(db, o.id, lock=True)
    if live is not None and live.cod_status == CodStatus.DUE:
        live.cod_status, live.cod_amount, live.version = CodStatus.NOT_APPLICABLE, None, live.version + 1
        _event(db, live, "cod_cancelled", user, reason="paid at the store")


def cod_custody(db: Session, user: User, location_id: int | None = None) -> list[dict]:
    """Cash collected by drivers and not yet handed over, within the caller's branches."""
    stmt = select(CustomerDelivery, Order.reference, User.full_name).join(Order, Order.id == CustomerDelivery.order_id).join(
        User, User.id == CustomerDelivery.driver_user_id).where(CustomerDelivery.org_id == user.org_id, CustomerDelivery.cod_status == CodStatus.COLLECTED)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(CustomerDelivery.location_id.in_(allowed))
    if location_id is not None:
        stmt = stmt.where(CustomerDelivery.location_id == location_id)
    return [{"delivery_id": d.id, "order_id": d.order_id, "order_reference": ref, "driver_user_id": d.driver_user_id, "driver_name": name,
             "location_id": d.location_id, "amount": d.cod_collected_amount, "collected_at": d.cod_collected_at}
            for d, ref, name in db.execute(stmt.order_by(CustomerDelivery.cod_collected_at))]


# --- views ------------------------------------------------------------------------------------------------------------------

def _first_name(full: str | None) -> str | None:
    return (full or "").strip().split(" ")[0] or None


def driver_view(db: Session, deliveries: list[CustomerDelivery], detail: bool = False) -> list[dict]:
    """What the assigned driver needs, and only while it is needed: the recipient's name, phone and address while the
    delivery is live; after it ends only the order reference and the area remain visible to the driver."""
    if not deliveries:
        return []
    orders = {o.id: o for o in db.scalars(select(Order).where(Order.id.in_({d.order_id for d in deliveries})))}
    branches = {loc.id: loc for loc in db.scalars(select(Location).where(Location.id.in_({d.location_id for d in deliveries})))}
    items: dict[int, list] = {}
    if detail:
        for i in db.scalars(select(OrderItem).where(OrderItem.order_id.in_(list(orders))).order_by(OrderItem.id)):
            items.setdefault(i.order_id, []).append({"sku_code": i.sku_code, "product_name": i.product_name, "quantity": i.quantity})
    from app.models import FailedDeliveryReturn
    returns = dict(db.execute(select(FailedDeliveryReturn.delivery_id, FailedDeliveryReturn.status).where(
        FailedDeliveryReturn.delivery_id.in_([d.id for d in deliveries]))).all())
    latest = dict(db.execute(select(CustomerDelivery.order_id, func.max(CustomerDelivery.id)).where(
        CustomerDelivery.order_id.in_(list(orders))).group_by(CustomerDelivery.order_id)).all())
    out = []
    for d in deliveries:
        o, b = orders[d.order_id], branches[d.location_id]
        live = d.status in LIVE
        a = o.delivery_address or {}
        row = {
            "id": d.id, "order_id": o.id, "order_reference": o.reference, "status": d.status.value, "order_status": o.status.value,
            "attempt": d.attempt, "branch": {"id": b.id, "code": b.code, "name": b.name, "type": b.type.value, "city": b.city,
                                            "address": b.address, "lat": b.latitude, "lng": b.longitude},
            "area": ", ".join(x for x in (a.get("city"), a.get("postal_code")) if x),
            "recipient_name": a.get("recipient_name") if live else _first_name(a.get("recipient_name")),
            "recipient_phone": a.get("phone") if live else None,
            "address": {k: a.get(k) for k in ("line1", "line2", "city", "state", "postal_code")} if live else None,
            "customer_note": o.customer_note if live else None,
            "payment_method": o.payment_method.value, "cod_status": d.cod_status.value, "cod_amount": d.cod_amount,
            "cod_collected_amount": d.cod_collected_amount, "currency": o.currency,
            "item_count": len(items.get(o.id, [])) if detail else None,
            "assigned_at": d.created_at, "picked_up_at": d.picked_up_at, "out_for_delivery_at": d.out_for_delivery_at,
            "delivered_at": d.delivered_at, "failed_at": d.failed_at, "failure_reason": d.failure_reason,
            "recipient_signed_by": d.recipient_name, "has_photo": d.photo_key is not None, "has_signature": d.signature_key is not None,
            "version": d.version, "updated_at": d.updated_at,
            "return_status": returns[d.id].value if d.id in returns else None,
            # failed, goods still with the driver, and the store has not decided between redelivery and a return yet
            "awaiting_decision": d.status == S.FAILED and d.id not in returns and latest.get(o.id) == d.id and o.status == O.EXCEPTION,
        }
        if detail:
            row["items"] = items.get(o.id, [])
        out.append(row)
    return out


def staff_view(db: Session, d: CustomerDelivery) -> dict:
    drv = db.get(User, d.driver_user_id)
    events = db.scalars(select(CustomerDeliveryEvent).where(CustomerDeliveryEvent.delivery_id == d.id).order_by(CustomerDeliveryEvent.id)).all()
    return {"id": d.id, "order_id": d.order_id, "attempt": d.attempt, "status": d.status.value, "driver_user_id": d.driver_user_id,
            "driver_name": drv.full_name, "assigned_at": d.created_at, "picked_up_at": d.picked_up_at, "out_for_delivery_at": d.out_for_delivery_at,
            "delivered_at": d.delivered_at, "failed_at": d.failed_at, "failure_reason": d.failure_reason, "failure_note": d.failure_note,
            "released_at": d.released_at, "release_reason": d.release_reason, "recipient_name": d.recipient_name,
            "recipient_relation": d.recipient_relation, "has_photo": d.photo_key is not None, "has_signature": d.signature_key is not None,
            "cod_status": d.cod_status.value, "cod_amount": d.cod_amount, "cod_collected_amount": d.cod_collected_amount,
            "cod_collected_at": d.cod_collected_at, "cod_settled_at": d.cod_settled_at, "cod_reference": d.cod_reference,
            "events": [{"action": e.action, "actor_user_id": e.actor_user_id, "at": e.created_at,
                        "details": {k: v for k, v in e.details.items() if k != "request"}} for e in events]}


def customer_view(db: Session, c: Customer, order_id: int) -> dict | None:
    """The customer's own order only: recorded delivery times, the driver's first name and, only while out for
    delivery, the driver's latest fresh position. Never a route, a history of positions, an ETA or the driver's phone."""
    o = commerce.customer_order(db, c, order_id)
    d = db.scalar(select(CustomerDelivery).where(CustomerDelivery.order_id == o.id, CustomerDelivery.status != S.RELEASED)
                  .order_by(CustomerDelivery.id.desc()).limit(1))
    if d is None:
        return None
    drv = db.get(User, d.driver_user_id)
    location, location_status = None, "not_shared"
    now = utcnow()
    is_terminal = d.status in (S.DELIVERED, S.FAILED, S.RELEASED) or o.status in (O.DELIVERED, O.CANCELLED)
    if d.status == S.OUT_FOR_DELIVERY and not is_terminal and o.status == O.OUT_FOR_DELIVERY:
        fix = db.scalar(select(DriverLocationEvent).where(DriverLocationEvent.driver_user_id == d.driver_user_id,
                                                          DriverLocationEvent.recorded_at >= d.out_for_delivery_at)
                        .order_by(DriverLocationEvent.recorded_at.desc()).limit(1))
        if fix is None:
            location_status = "no_signal"
        elif (now - fix.recorded_at).total_seconds() > settings.gps_stale_seconds:
            location_status = "stale"
        else:
            location_status = "live"
            location = {
                "lat": fix.lat,
                "lng": fix.lng,
                "accuracy_m": fix.accuracy_m,
                "heading_deg": fix.heading_deg,
                "speed_kmh": fix.speed_kmh,
                "recorded_at": fix.recorded_at,
            }
    from app.models import FailedDeliveryReturn
    ret = db.scalar(select(FailedDeliveryReturn).where(FailedDeliveryReturn.delivery_id == d.id))
    return_status = None if ret is None else {"awaiting_driver": "returning", "at_branch": "returned", "refund_pending": "refund_pending",
                                               "refunded": "refunded", "closed": "no_refund_due"}[ret.status.value]
    tracking_active = d.status == S.OUT_FOR_DELIVERY and location_status == "live"
    can_track = d.status in (S.ASSIGNED, S.PICKED_UP, S.OUT_FOR_DELIVERY) and not is_terminal
    milestones = {
        "assigned_at": d.created_at,
        "picked_up_at": d.picked_up_at,
        "out_for_delivery_at": d.out_for_delivery_at,
        "delivered_at": d.delivered_at,
        "failed_at": d.failed_at,
    }
    return {
        "order_id": o.id,
        "delivery_id": d.id,
        "status": d.status.value,
        "attempt": d.attempt,
        "driver_first_name": _first_name(drv.full_name) if drv else None,
        "picked_up_at": d.picked_up_at,
        "out_for_delivery_at": d.out_for_delivery_at,
        "delivered_at": d.delivered_at,
        "failed_at": d.failed_at,
        "failed": d.status == S.FAILED,
        "received_by": d.recipient_name if d.status == S.DELIVERED else None,
        "cash_collected": d.cod_collected_amount if d.cod_status in (CodStatus.COLLECTED, CodStatus.SETTLED) else None,
        "location_status": location_status,
        "location": location,
        "return_status": return_status,
        "tracking_active": tracking_active,
        "is_terminal": is_terminal,
        "can_track": can_track,
        "milestones": milestones,
        "server_time": now,
    }


def customer_tracking_snapshot(db: Session, c: Customer, order_id: int) -> dict:
    """Always returns a valid tracking snapshot for an authorized customer order, even if a driver
    has not yet been assigned."""
    view = customer_view(db, c, order_id)
    if view is not None:
        return view
    o = commerce.customer_order(db, c, order_id)
    now = utcnow()
    is_terminal = o.status in (O.DELIVERED, O.CANCELLED)
    return {
        "order_id": o.id,
        "delivery_id": None,
        "status": o.status.value,
        "attempt": 1,
        "driver_first_name": None,
        "picked_up_at": None,
        "out_for_delivery_at": None,
        "delivered_at": None,
        "failed_at": None,
        "failed": False,
        "received_by": None,
        "cash_collected": None,
        "location_status": "not_shared",
        "location": None,
        "return_status": None,
        "tracking_active": False,
        "is_terminal": is_terminal,
        "can_track": False,
        "milestones": {
            "assigned_at": None,
            "picked_up_at": None,
            "out_for_delivery_at": None,
            "delivered_at": None,
            "failed_at": None,
        },
        "server_time": now,
    }
