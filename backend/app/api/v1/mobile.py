"""Phase 3 mobile retail endpoints (services.mobile_retail).

Staff (/mobile, branch scope):     mobile stores (mobile:manage), loads / counts (mobile:stock, approval inventory:adjust_approve),
                                   zones, stops, runs, reassignment, costs (mobile:manage), insights (mobile:manage)
Driver (/driver/mobile-runs):      own runs only; start / arrive / depart / missed / complete (Idempotency-Key), positions
Public (/shop/{org}/mobile):       upcoming visits and the van's items (availability labels, no stock counts)
Customer (/customer/...):          reservations at a visit, cancel, e-receipts of store purchases
Selling on the van is the Store POS (/pos) at the mobile store's location.
"""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.commerce import _org, current_customer
from app.api.v1.driver import current_driver
from app.api.v1.tracking import _tx
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm
from app.models import Customer, Location, PosSale, Sku, User, Vehicle
from app.models.mobile import (
    MobileReservation, MobileRun, MobileStore, RunCost, RunEvent, RunStatus, RunStop, ServiceStop, ServiceZone, VehicleCount, VehicleLoad,
)
from app.schemas.mobile import (
    CompleteLoadIn, CostIn, CostOut, CountIn, CountOut, DecideCountIn, DriverActionIn, LoadIn, LoadOut, MobileStoreIn, MobileStoreOut,
    MobileStorePatch, MoveStopIn, PositionsIn, ReasonIn, ReassignIn, ReservationOut, ReserveIn, RunEventOut, RunIn, RunOut, RunStopOut,
    StockLineOut, StopIn, StopOut, StopPatch, StoreReceiptSummaryOut, VisitInventoryOut, VisitOut, ZoneIn, ZoneOut, ZonePatch,
)
from app.schemas.pos import PosReceiptOut
from app.services import mobile_retail as svc
from app.services import pos as pos_svc
from app.services.transfers import TransferError

staff = APIRouter(prefix="/mobile", tags=["mobile retail"])
driver = APIRouter(prefix="/driver/mobile-runs", tags=["driver"])
public = APIRouter(prefix="/shop/{org_code}/mobile", tags=["shop"])
customer = APIRouter(prefix="/customer", tags=["customer"])
Key = Header(..., alias="Idempotency-Key", min_length=8, max_length=100)
OptKey = Header(None, alias="Idempotency-Key", min_length=8, max_length=100)
MANAGE = Depends(require_permission(Perm.MOBILE_MANAGE))
STOCK = Depends(require_permission(Perm.MOBILE_STOCK))


def _store(db: Session, s: MobileStore) -> dict:
    v = db.get(Vehicle, s.vehicle_id)
    load = svc.load_kg(db, s)
    return {"id": s.id, "code": s.code, "name": s.name, "vehicle_id": v.id, "registration_number": v.registration_number,
            "vehicle_type": v.vehicle_type.value, "max_load_kg": v.max_load_kg, "location_id": s.location_id, "base_location_id": s.base_location_id,
            "classification": s.classification.value, "approved_category_ids": s.approved_category_ids, "min_shelf_life_days": s.min_shelf_life_days,
            "is_active": s.is_active, "load_known_kg": load["known_kg"], "unknown_weight_skus": load["unknown_weight_skus"]}


def _code(db: Session, sku_id: int) -> str:
    s = db.get(Sku, sku_id)
    return s.code if s else str(sku_id)


def _load(db: Session, ld: VehicleLoad) -> dict:
    return {"id": ld.id, "store_id": ld.store_id, "direction": ld.direction.value, "other_location_id": ld.other_location_id, "run_id": ld.run_id,
            "status": ld.status.value, "note": ld.note, "load_check": ld.load_check, "prepared_by": ld.prepared_by, "completed_by": ld.completed_by,
            "completed_at": ld.completed_at, "created_at": ld.created_at,
            "lines": [{"sku_id": ln.sku_id, "sku_code": _code(db, ln.sku_id), "planned_quantity": ln.planned_quantity, "received_quantity": ln.received_quantity,
                       "damaged_quantity": ln.damaged_quantity, "expiry_date": ln.expiry_date} for ln in ld.lines]}


def _count(db: Session, c: VehicleCount) -> dict:
    return {"id": c.id, "store_id": c.store_id, "run_id": c.run_id, "status": c.status.value, "note": c.note, "counted_by": c.counted_by,
            "decided_by": c.decided_by, "decided_at": c.decided_at, "decision_note": c.decision_note, "created_at": c.created_at,
            "lines": [{"sku_id": ln.sku_id, "sku_code": _code(db, ln.sku_id), "expected_quantity": ln.expected_quantity, "counted_quantity": ln.counted_quantity,
                       "damaged_quantity": ln.damaged_quantity, "missing_quantity": ln.missing_quantity, "surplus_quantity": ln.surplus_quantity} for ln in c.lines]}


def _zone(z: ServiceZone) -> dict:
    return {k: getattr(z, k) for k in ("id", "code", "name", "city", "postal_codes", "base_location_id", "is_active")}


def _stop(s: ServiceStop) -> dict:
    return {k: getattr(s, k) for k in ("id", "zone_id", "name", "kind", "address", "postal_code", "lat", "lng", "max_bookings_per_visit", "access_note", "is_active")}


def _cost(c: RunCost) -> dict:
    return {k: getattr(c, k) for k in ("id", "run_id", "kind", "amount", "currency", "reference", "recorded_by", "verified_by", "verified_at")}


def _reservation(db: Session, r: MobileReservation, replayed: bool = False) -> dict:
    rs = db.get(RunStop, r.run_stop_id)
    stop = db.get(ServiceStop, rs.stop_id)
    store = db.get(MobileStore, r.store_id)
    sale = db.get(PosSale, r.pos_sale_id) if r.pos_sale_id else None
    return {"id": r.id, "reference": r.reference, "status": r.status.value, "store_name": store.name, "stop_name": stop.name, "address": stop.address,
            "window_start": rs.window_start, "window_end": rs.window_end, "visit_status": rs.status.value, "arrived_at": rs.arrived_at,
            "estimated_total": r.estimated_total, "currency": r.currency, "receipt_number": sale.number if sale else None, "closed_reason": r.closed_reason,
            "created_at": r.created_at, "replayed": replayed,
            "lines": [{"sku_id": ln.sku_id, "sku_code": ln.sku_code, "product_name": ln.product_name, "quantity": ln.quantity, "unit_price": ln.unit_price}
                      for ln in r.lines]}


# --- mobile stores ----------------------------------------------------------------------------------------------------

@staff.get("/stores", response_model=list[MobileStoreOut])
def stores(db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.MOBILE_MANAGE, Perm.FLEET_READ))):
    with _tx(db):
        out = [_store(db, s) for s in db.scalars(svc.visible_stores_stmt(db, user).order_by(MobileStore.code))]
    return out


@staff.post("/stores", response_model=MobileStoreOut, status_code=201)
def register_store(body: MobileStoreIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _store(db, svc.register_store(db, user, body.model_dump()))
    return out


@staff.patch("/stores/{store_id}", response_model=MobileStoreOut)
def update_store(store_id: int, body: MobileStorePatch, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _store(db, svc.update_store(db, user, store_id, body.model_dump()))
    return out


@staff.get("/stores/{store_id}/stock", response_model=list[StockLineOut])
def store_stock(store_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVENTORY_READ))):
    with _tx(db):
        out = svc.stock_view(db, svc.get_store(db, user, store_id))
    return out


@staff.get("/stores/{store_id}/expiring")
def store_expiring(store_id: int, within_days: int = Query(3, ge=0, le=60), db: Session = Depends(get_db),
                   user: User = Depends(require_permission(Perm.INVENTORY_READ))) -> list[dict]:
    with _tx(db):
        out = [{**e, "expiry_date": e["expiry_date"].isoformat()} for e in svc.expiring(db, user, store_id, within_days)]
    return out


# --- loads and counts -------------------------------------------------------------------------------------------------

@staff.post("/loads", response_model=LoadOut, status_code=201)
def prepare_load(body: LoadIn, key: str = Key, db: Session = Depends(get_db), user: User = STOCK):
    with _tx(db):
        out = _load(db, svc.prepare_load(db, user, body.store_id, body.direction, body.other_location_id, [ln.model_dump() for ln in body.lines],
                                         body.run_id, body.note, key))
    return out


@staff.get("/loads", response_model=list[LoadOut])
def loads(store_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVENTORY_READ))):
    with _tx(db):
        store = svc.get_store(db, user, store_id)
        out = [_load(db, ld) for ld in db.scalars(select(VehicleLoad).where(VehicleLoad.store_id == store.id).order_by(VehicleLoad.id.desc()).limit(100))]
    return out


@staff.post("/loads/{load_id}/complete", response_model=LoadOut)
def complete_load(load_id: int, body: CompleteLoadIn, db: Session = Depends(get_db), user: User = STOCK):
    with _tx(db):
        out = _load(db, svc.complete_load(db, user, load_id, [ln.model_dump() for ln in body.lines]))
    return out


@staff.post("/loads/{load_id}/cancel", response_model=LoadOut)
def cancel_load(load_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = STOCK):
    with _tx(db):
        out = _load(db, svc.cancel_load(db, user, load_id, body.reason))
    return out


@staff.post("/counts", response_model=CountOut, status_code=201)
def submit_count(body: CountIn, db: Session = Depends(get_db), user: User = STOCK):
    with _tx(db):
        out = _count(db, svc.submit_count(db, user, body.store_id, [ln.model_dump() for ln in body.lines], body.run_id, body.note))
    return out


@staff.get("/counts", response_model=list[CountOut])
def counts(store_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVENTORY_READ))):
    with _tx(db):
        store = svc.get_store(db, user, store_id)
        out = [_count(db, c) for c in db.scalars(select(VehicleCount).where(VehicleCount.store_id == store.id).order_by(VehicleCount.id.desc()).limit(100))]
    return out


@staff.post("/counts/{count_id}/decide", response_model=CountOut)
def decide_count(count_id: int, body: DecideCountIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVENTORY_ADJUST_APPROVE))):
    with _tx(db):
        out = _count(db, svc.decide_count(db, user, count_id, body.approve, body.note))
    return out


# --- zones and stops --------------------------------------------------------------------------------------------------

@staff.get("/zones", response_model=list[ZoneOut])
def zones(db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.MOBILE_MANAGE, Perm.FLEET_READ))):
    from app.core.deps import accessible_location_ids
    allowed = accessible_location_ids(db, user)
    stmt = select(ServiceZone).where(ServiceZone.org_id == user.org_id)
    if allowed is not None:
        stmt = stmt.where(ServiceZone.base_location_id.in_(allowed))
    return [_zone(z) for z in db.scalars(stmt.order_by(ServiceZone.code))]


@staff.post("/zones", response_model=ZoneOut, status_code=201)
def create_zone(body: ZoneIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _zone(svc.create_zone(db, user, body.model_dump()))
    return out


@staff.patch("/zones/{zone_id}", response_model=ZoneOut)
def update_zone(zone_id: int, body: ZonePatch, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _zone(svc.update_zone(db, user, zone_id, body.model_dump()))
    return out


@staff.get("/stops", response_model=list[StopOut])
def stops(zone_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.MOBILE_MANAGE, Perm.FLEET_READ))):
    with _tx(db):
        z = svc.get_zone(db, user, zone_id)
        out = [_stop(s) for s in db.scalars(select(ServiceStop).where(ServiceStop.zone_id == z.id).order_by(ServiceStop.name))]
    return out


@staff.post("/stops", response_model=StopOut, status_code=201)
def create_stop(body: StopIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _stop(svc.create_stop(db, user, body.model_dump()))
    return out


@staff.patch("/stops/{stop_id}", response_model=StopOut)
def update_stop(stop_id: int, body: StopPatch, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _stop(svc.update_stop(db, user, stop_id, body.model_dump(exclude_unset=True)))
    return out


# --- runs -------------------------------------------------------------------------------------------------------------

@staff.post("/runs", response_model=RunOut, status_code=201)
def create_run(body: RunIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = svc.run_view(db, svc.create_run(db, user, body.model_dump()))
    return out


@staff.get("/runs", response_model=list[RunOut])
def runs(store_id: int | None = None, date_from: date | None = None, date_to: date | None = None, status: RunStatus | None = None,
         limit: int = Query(50, le=200), db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.MOBILE_MANAGE, Perm.FLEET_READ))):
    with _tx(db):
        stmt = select(MobileRun).where(MobileRun.org_id == user.org_id, MobileRun.store_id.in_(svc.visible_stores_stmt(db, user).with_only_columns(MobileStore.id)))
        if store_id is not None:
            stmt = stmt.where(MobileRun.store_id == store_id)
        if date_from is not None:
            stmt = stmt.where(MobileRun.run_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(MobileRun.run_date <= date_to)
        if status is not None:
            stmt = stmt.where(MobileRun.status == status)
        out = [svc.run_view(db, r) for r in db.scalars(stmt.order_by(MobileRun.run_date.desc(), MobileRun.id.desc()).limit(limit))]
    return out


@staff.get("/runs/{run_id}", response_model=RunOut)
def run(run_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.MOBILE_MANAGE, Perm.FLEET_READ))):
    with _tx(db):
        out = svc.run_view(db, svc.get_run(db, user, run_id))
    return out


@staff.get("/runs/{run_id}/events", response_model=list[RunEventOut])
def run_events(run_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.MOBILE_MANAGE, Perm.FLEET_READ))):
    with _tx(db):
        r = svc.get_run(db, user, run_id)
        out = [{k: getattr(e, k) for k in ("id", "event", "run_stop_id", "actor_user_id", "lat", "lng", "recorded_at", "received_at", "details")}
               for e in db.scalars(select(RunEvent).where(RunEvent.run_id == r.id).order_by(RunEvent.id))]
    return out


@staff.post("/runs/{run_id}/reassign", response_model=RunOut)
def reassign(run_id: int, body: ReassignIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = svc.run_view(db, svc.reassign_run(db, user, run_id, body.driver_user_id, body.crew_user_ids, body.reason))
    return out


@staff.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = svc.run_view(db, svc.cancel_run(db, user, run_id, body.reason))
    return out


@staff.post("/run-stops/{run_stop_id}/move", response_model=RunStopOut)
def move_stop(run_stop_id: int, body: MoveStopIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        new = svc.move_stop(db, user, run_stop_id, body.target_run_id, body.window_start, body.window_end, body.reason)
        out = next(s for s in svc.run_view(db, db.get(MobileRun, new.run_id))["stops"] if s["id"] == new.id)
    return out


@staff.post("/runs/{run_id}/costs", response_model=CostOut, status_code=201)
def add_cost(run_id: int, body: CostIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _cost(svc.add_cost(db, user, run_id, body.kind, body.amount, body.reference))
    return out


@staff.get("/runs/{run_id}/costs", response_model=list[CostOut])
def costs(run_id: int, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        r = svc.get_run(db, user, run_id)
        out = [_cost(c) for c in db.scalars(select(RunCost).where(RunCost.run_id == r.id).order_by(RunCost.id))]
    return out


@staff.post("/costs/{cost_id}/verify", response_model=CostOut)
def verify_cost(cost_id: int, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _cost(svc.verify_cost(db, user, cost_id))
    return out


# --- insights ---------------------------------------------------------------------------------------------------------

@staff.get("/insights/runs/{run_id}")
def insight_run(run_id: int, db: Session = Depends(get_db), user: User = MANAGE) -> dict:
    with _tx(db):
        out = svc.run_analysis(db, user, run_id)
    return out


@staff.get("/insights/utilization")
def insight_utilization(store_id: int, date_from: date | None = None, date_to: date | None = None, db: Session = Depends(get_db), user: User = MANAGE) -> dict:
    end = date_to or date.today()
    with _tx(db):
        out = svc.utilization(db, user, store_id, date_from or end - timedelta(days=30), end)
    return {**out, "start": out["start"].isoformat(), "end": out["end"].isoformat()}


@staff.get("/insights/allocation")
def insight_allocation(store_id: int, lookback_runs: int = Query(8, ge=1, le=60), db: Session = Depends(get_db), user: User = MANAGE) -> dict:
    with _tx(db):
        out = svc.allocation_suggestions(db, user, store_id, lookback_runs)
    return out


@staff.get("/insights/consolidation")
def insight_consolidation(days: int = Query(3, ge=1, le=14), db: Session = Depends(get_db), user: User = MANAGE) -> list[dict]:
    with _tx(db):
        out = [{**o, "window_start": o["window_start"].isoformat()} for o in svc.consolidation(db, user, days)]
    return out


@staff.get("/insights/demand")
def insight_demand(days: int = Query(90, ge=7, le=365), db: Session = Depends(get_db), user: User = MANAGE) -> dict:
    with _tx(db):
        out = svc.demand(db, user, days)
    return out


# --- driver -----------------------------------------------------------------------------------------------------------

@driver.get("", response_model=list[RunOut])
def my_runs(db: Session = Depends(get_db), user: User = Depends(current_driver)):
    today = date.today()
    with _tx(db):
        out = [svc.run_view(db, r) for r in db.scalars(select(MobileRun).where(
            MobileRun.org_id == user.org_id, MobileRun.driver_user_id == user.id, MobileRun.run_date >= today - timedelta(days=1),
            MobileRun.status.in_([RunStatus.PLANNED, RunStatus.IN_PROGRESS])).order_by(MobileRun.run_date))]
    return out


@driver.get("/{run_id}", response_model=RunOut)
def my_run(run_id: int, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    with _tx(db):
        out = svc.run_view(db, svc.get_run(db, user, run_id))
    return out


@driver.post("/{run_id}/positions")
def positions(run_id: int, body: PositionsIn, db: Session = Depends(get_db), user: User = Depends(current_driver)) -> dict:
    with _tx(db):
        n = svc.record_positions(db, user, run_id, [p.model_dump() for p in body.points])
    return {"accepted": n}


@driver.post("/{run_id}/{action}", response_model=RunOut)
def driver_action(run_id: int, action: str, body: DriverActionIn, key: str = Key, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    if action not in ("start", "arrive", "depart", "missed", "complete"):
        raise HTTPException(404, "Unknown action")
    with _tx(db):
        out = svc.run_view(db, svc.driver_action(db, user, run_id, action, run_stop_id=body.run_stop_id, lat=body.lat, lng=body.lng,
                                                 recorded_at=body.recorded_at, reason=body.reason, key=key))
    return out


# --- public discovery and customer ------------------------------------------------------------------------------------

@public.get("/visits", response_model=list[VisitOut])
def visits(org_code: str, postal_code: str | None = Query(None, max_length=12), zone_id: int | None = None, days: int = Query(7, ge=1, le=14),
           db: Session = Depends(get_db)):
    org = _org(db, org_code)
    return svc.upcoming_visits(db, org.id, postal_code, zone_id, days)


@public.get("/visits/{run_stop_id}/items", response_model=VisitInventoryOut)
def visit_items(org_code: str, run_stop_id: int, q: str | None = Query(None, max_length=100), db: Session = Depends(get_db)):
    org = _org(db, org_code)
    with _tx(db):
        out = svc.visit_inventory(db, org.id, run_stop_id, q)
    return out


@customer.post("/mobile/reservations", response_model=ReservationOut, status_code=201)
def reserve(body: ReserveIn, key: str = Key, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        r, replayed = svc.reserve(db, c, body.run_stop_id, [i.model_dump() for i in body.items], key)
        out = _reservation(db, r, replayed)
    return out


@customer.get("/mobile/reservations", response_model=list[ReservationOut])
def my_reservations(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = [_reservation(db, r) for r in db.scalars(select(MobileReservation).where(MobileReservation.customer_id == c.id)
                                                       .order_by(MobileReservation.id.desc()).limit(50))]
    return out


@customer.post("/mobile/reservations/{reservation_id}/cancel", response_model=ReservationOut)
def cancel_reservation(reservation_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = _reservation(db, svc.cancel_by_customer(db, c, reservation_id))
    return out


@customer.get("/store-receipts", response_model=list[StoreReceiptSummaryOut])
def store_receipts(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Electronic receipts of in-store and mobile-store purchases billed to this registered customer."""
    with _tx(db):
        out = []
        for s in db.scalars(select(PosSale).where(PosSale.customer_id == c.id, PosSale.org_id == c.org_id).order_by(PosSale.id.desc()).limit(50)):
            loc = db.get(Location, s.location_id)
            out.append({"id": s.id, "number": s.number, "sold_at": s.sold_at, "store": loc.name, "grand_total": s.grand_total, "currency": s.currency,
                        "status": s.status.value})
    return out


@customer.get("/store-receipts/{sale_id}", response_model=PosReceiptOut)
def store_receipt(sale_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        s = db.scalar(select(PosSale).where(PosSale.id == sale_id, PosSale.customer_id == c.id, PosSale.org_id == c.org_id))
        if s is None:
            raise TransferError(404, "Receipt not found")
        out = pos_svc.receipt(db, s)
        out["cashier"] = None                       # staff names are not shown to customers
    return out
