"""Phase 3 mobile retail: mobile stores (vans with their own stock location), loading / replenishment / unloading,
expiry-dated lots, van stock counts, service zones and stops, daily runs (route manifests), recorded arrival / departure
events, customer reservations at a stop, and run insights.

Reused building blocks
  * inventory.apply_movement / lock_balances: the van is a Location (type VEHICLE), so every unit is in exactly one
    place of the single ledger: loading moves it out of the branch, reserving it for a customer takes it out of the van's
    available stock, and the van's Store POS sells only the van's available stock.
  * Store POS (services.pos): registers and sessions at the van's location bill walk-ins and reserved pickups;
    pos.create_sale calls collect_reservation_lines / consume_lots here.
  * fleet: vehicles, driver profiles and their licence / authorization checks.
  * customer_notifications.notify, audit.record, support tickets.

Times: planned windows come from people; arrived_at / departed_at come from recorded events. Distances are labelled
straight-line (no road network is available). Costs count only once a second person verified the document.
"""
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, Role, has_permission
from app.models import (
    CapacityUnit, Category, Customer, CustomerStatus, DriverProfile, FulfillmentType, InventoryBalance, Location, LocationType, MovementType, Order,
    OrderStatus, PosSale, Product, ProductStatus, Sku, User, Vehicle, VehicleStatus,
)
from app.models.common import utcnow
from app.models.mobile import (
    CountStatus, LoadDirection, LoadStatus, MobileReservation, MobileReservationLine, MobileRun, MobileStore, MobileStoreClass,
    ReservationStatus, RunCost, RunEvent, RunStatus, RunStop, ServiceStop, ServiceZone, StopVisitStatus, VehicleCount,
    VehicleCountLine, VehicleLoad, VehicleLoadLine, VehicleStockLot,
)
from app.services import audit
from app.services.inventory import InventoryError, MovementRequest, apply_movement, lock_balances
from app.services.transfers import TransferError

IST = ZoneInfo("Asia/Kolkata")
REF_LOAD, REF_COUNT, REF_RES = "vehicle_load", "vehicle_count", "mobile_reservation"
STOP_KINDS = ("apartment", "community", "office", "market", "other")
COST_KINDS = ("fuel", "crew", "toll", "parking", "maintenance", "other")
MAX_RES_LINES, MAX_RES_QTY = 20, 20
R, V = ReservationStatus, StopVisitStatus


def _need(user: User, perm: Perm) -> None:
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")


def _in_scope(db: Session, user: User, location_id: int) -> bool:
    allowed = accessible_location_ids(db, user)
    return allowed is None or location_id in allowed


def _event(db: Session, run: MobileRun, event: str, user: User | None, *, stop: RunStop | None = None, lat=None, lng=None,
           recorded_at: datetime | None = None, key: str | None = None, **details) -> RunEvent:
    e = RunEvent(org_id=run.org_id, run_id=run.id, run_stop_id=stop.id if stop else None, event=event, actor_user_id=user.id if user else None,
                 lat=lat, lng=lng, recorded_at=recorded_at or utcnow(), idempotency_key=key,
                 details={k: (str(v) if isinstance(v, (Decimal, datetime, date)) else v) for k, v in details.items()})
    db.add(e)
    db.flush()
    if user is not None and event != "position":
        audit.record(db, user, run.org_id, f"mobile_run.{event}", "mobile_run", run.id, data={"run_stop_id": e.run_stop_id, **e.details})
    return e


# --- mobile stores ----------------------------------------------------------------------------------------------------

def get_store(db: Session, user: User, store_id: int, lock: bool = False) -> MobileStore:
    stmt = select(MobileStore).where(MobileStore.id == store_id, MobileStore.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    s = db.scalar(stmt)
    if s is None or not (_in_scope(db, user, s.location_id) or _in_scope(db, user, s.base_location_id)):
        raise TransferError(404, "Mobile store not found")
    return s


def visible_stores_stmt(db: Session, user: User):
    stmt = select(MobileStore).where(MobileStore.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(MobileStore.location_id.in_(allowed) | MobileStore.base_location_id.in_(allowed))
    return stmt


def _branch_in_scope(db: Session, user: User, location_id: int, types=(LocationType.BRANCH,)) -> Location:
    loc = db.get(Location, location_id)
    if loc is None or loc.org_id != user.org_id or not _in_scope(db, user, loc.id) or not loc.is_active:
        raise TransferError(404, "Location not found")
    if loc.type not in types:
        raise TransferError(422, "Choose a branch" if types == (LocationType.BRANCH,) else "Choose a branch or a godown")
    return loc


def register_store(db: Session, user: User, body: dict) -> MobileStore:
    """Registers a fleet vehicle as a mobile store and creates its stock location (type VEHICLE, in the base branch's
    region, capacity in kilograms from the vehicle's registered load)."""
    _need(user, Perm.MOBILE_MANAGE)
    v = db.scalar(select(Vehicle).where(Vehicle.id == body["vehicle_id"], Vehicle.org_id == user.org_id).with_for_update())
    if v is None:
        raise TransferError(404, "Vehicle not found")
    if v.status in (VehicleStatus.INACTIVE, VehicleStatus.UNDER_MAINTENANCE):
        raise TransferError(409, f"The vehicle is {v.status.value.replace('_', ' ')}")
    base = _branch_in_scope(db, user, body["base_location_id"])
    cats = sorted(set(body.get("approved_category_ids") or []))
    if cats and len(cats) != db.scalar(select(func.count()).select_from(Category).where(Category.id.in_(cats), Category.org_id == user.org_id)):
        raise TransferError(422, "Unknown category in the approved merchandise list")
    code = body["code"].strip().upper()
    loc = Location(org_id=user.org_id, region_id=base.region_id, type=LocationType.VEHICLE, code=f"MS-{code}", name=body["name"].strip(),
                   city=base.city, address=f"Mobile store {v.registration_number}", capacity_unit=CapacityUnit.KILOGRAMS,
                   capacity_total=Decimal(v.max_load_kg), is_active=True)
    db.add(loc)
    try:
        with db.begin_nested():
            db.flush()
            s = MobileStore(org_id=user.org_id, code=code, name=body["name"].strip(), vehicle_id=v.id, location_id=loc.id, base_location_id=base.id,
                            classification=body["classification"], approved_category_ids=cats,
                            min_shelf_life_days=body.get("min_shelf_life_days") or 0, is_active=True, created_by=user.id)
            db.add(s)
            db.flush()
    except IntegrityError:
        raise TransferError(409, "This vehicle or code is already a mobile store")
    audit.record(db, user, user.org_id, "mobile_store.registered", "mobile_store", s.id, location_id=loc.id,
                 data={"vehicle_id": v.id, "code": code, "base_location_id": base.id, "classification": s.classification.value})
    return s


def update_store(db: Session, user: User, store_id: int, changes: dict) -> MobileStore:
    _need(user, Perm.MOBILE_MANAGE)
    s = get_store(db, user, store_id, lock=True)
    for k in ("name", "classification", "approved_category_ids", "min_shelf_life_days", "is_active"):
        if changes.get(k) is not None:
            setattr(s, k, sorted(set(changes[k])) if k == "approved_category_ids" else changes[k])
    if changes.get("name"):
        db.get(Location, s.location_id).name = changes["name"]
    if changes.get("is_active") is False:
        if db.scalar(select(MobileRun.id).where(MobileRun.store_id == s.id, MobileRun.status.in_([RunStatus.PLANNED, RunStatus.IN_PROGRESS]))):
            raise TransferError(409, "Cancel or complete this store's planned runs first")
    audit.record(db, user, user.org_id, "mobile_store.updated", "mobile_store", s.id, location_id=s.location_id,
                 data={k: v for k, v in changes.items() if v is not None})
    return s


def store_for_location(db: Session, location_id: int) -> MobileStore | None:
    return db.scalar(select(MobileStore).where(MobileStore.location_id == location_id))


def _approved(store: MobileStore, prod: Product) -> bool:
    return not store.approved_category_ids or prod.category_id in store.approved_category_ids


def _weight(db: Session, sku_ids: list[int]) -> dict[int, Decimal | None]:
    return {sid: (Decimal(w) if w is not None else None) for sid, w in db.execute(select(Sku.id, Sku.weight_kg).where(Sku.id.in_(sku_ids)))}


def load_kg(db: Session, store: MobileStore) -> dict:
    """Known weight on the van (on hand x SKU weight) and the SKUs whose weight is unknown (never guessed)."""
    rows = db.execute(select(InventoryBalance.sku_id, InventoryBalance.on_hand).where(InventoryBalance.location_id == store.location_id,
                                                                                    InventoryBalance.on_hand > 0)).all()
    w = _weight(db, [r[0] for r in rows])
    known = sum((Decimal(q) * w[s] for s, q in rows if w.get(s) is not None), Decimal(0))
    return {"known_kg": known, "unknown_weight_skus": sorted(s for s, _ in rows if w.get(s) is None)}


# --- loading, replenishment, unloading --------------------------------------------------------------------------------

def _shelf_ok(store: MobileStore, expiry: date | None) -> bool:
    return expiry is not None and expiry >= datetime.now(IST).date() + timedelta(days=store.min_shelf_life_days)


def prepare_load(db: Session, user: User, store_id: int, direction: LoadDirection, other_location_id: int, lines: list[dict],
                 run_id: int | None, note: str | None, key: str) -> VehicleLoad:
    """The sending side picks the goods: its units are reserved (RESERVE) until the receiving side confirms."""
    _need(user, Perm.MOBILE_STOCK)
    store = get_store(db, user, store_id, lock=True)
    prior = db.scalar(select(VehicleLoad).where(VehicleLoad.org_id == user.org_id, VehicleLoad.idempotency_key == key))
    if prior is not None:
        return prior
    if not store.is_active:
        raise TransferError(409, "This mobile store is deactivated")
    other = _branch_in_scope(db, user, other_location_id, (LocationType.BRANCH, LocationType.WAREHOUSE))
    ids = [ln["sku_id"] for ln in lines]
    if not ids or len(set(ids)) != len(ids):
        raise TransferError(422, "List each item once")
    found = {sku.id: (sku, p) for sku, p in db.execute(select(Sku, Product).join(Product, Product.id == Sku.product_id)
                                                       .where(Sku.org_id == user.org_id, Sku.id.in_(ids))).all()}
    if missing := [i for i in ids if i not in found]:
        raise TransferError(422, f"Unknown items: {missing}")
    if run_id is not None:
        run = db.scalar(select(MobileRun).where(MobileRun.id == run_id, MobileRun.store_id == store.id))
        if run is None or run.status not in (RunStatus.PLANNED, RunStatus.IN_PROGRESS):
            raise TransferError(409, "Replenishment is for a planned or running run of this store")
    for ln in lines:
        sku, prod = found[ln["sku_id"]]
        if direction == LoadDirection.LOAD:
            if not (sku.is_active and prod.status == ProductStatus.ACTIVE):
                raise TransferError(422, f"{sku.code} is not active")
            if not _approved(store, prod):
                raise TransferError(422, f"{sku.code} is not approved merchandise for this mobile store")
            if prod.track_batches and not _shelf_ok(store, ln.get("expiry_date")):
                raise TransferError(422, f"{sku.code} is expiry-tracked: enter an expiry date at least {store.min_shelf_life_days} days ahead")
        elif ln.get("expiry_date"):
            raise TransferError(422, "Expiry dates are entered when loading, not unloading")
    check = None
    if direction == LoadDirection.LOAD:
        v = db.get(Vehicle, store.vehicle_id)
        w = _weight(db, ids)
        cur = load_kg(db, store)
        adding = sum((Decimal(ln["quantity"]) * w[ln["sku_id"]] for ln in lines if w.get(ln["sku_id"]) is not None), Decimal(0))
        check = {"max_load_kg": str(v.max_load_kg), "on_van_known_kg": str(cur["known_kg"]), "adding_known_kg": str(adding),
                 "unknown_weight_skus": sorted({*cur["unknown_weight_skus"], *[i for i in ids if w.get(i) is None]})}
        if cur["known_kg"] + adding > Decimal(v.max_load_kg):
            raise TransferError(409, {"message": f"Over the vehicle's registered load: {cur['known_kg'] + adding} kg of {v.max_load_kg} kg", "load_check": check})
    sender = other.id if direction == LoadDirection.LOAD else store.location_id
    ld = VehicleLoad(org_id=user.org_id, store_id=store.id, direction=direction, other_location_id=other.id, run_id=run_id, status=LoadStatus.PREPARED,
                     note=note, load_check=check or {}, prepared_by=user.id, idempotency_key=key,
                     lines=[VehicleLoadLine(sku_id=ln["sku_id"], planned_quantity=ln["quantity"], expiry_date=ln.get("expiry_date")) for ln in lines])
    db.add(ld)
    db.flush()
    lock_balances(db, user.org_id, {(sender, i) for i in ids})
    for ln in sorted(ld.lines, key=lambda x: x.sku_id):
        try:
            apply_movement(db, user, MovementRequest(location_id=sender, sku_id=ln.sku_id, type=MovementType.RESERVE, reserved_delta=ln.planned_quantity,
                                                     reference_type=REF_LOAD, reference_id=str(ld.id)), f"vload:{ld.id}:reserve:{ln.sku_id}")
        except InventoryError as e:
            raise TransferError(409, f"{found[ln.sku_id][0].code}: {e}")
    audit.record(db, user, user.org_id, f"vehicle_load.prepared_{direction.value}", "vehicle_load", ld.id, location_id=store.location_id,
                 data={"other_location_id": other.id, "lines": [{"sku_id": ln.sku_id, "quantity": ln.planned_quantity} for ln in ld.lines]})
    return ld


def get_load(db: Session, user: User, load_id: int, lock: bool = False) -> VehicleLoad:
    stmt = select(VehicleLoad).where(VehicleLoad.id == load_id, VehicleLoad.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    ld = db.scalar(stmt)
    if ld is None:
        raise TransferError(404, "Load not found")
    get_store(db, user, ld.store_id)
    return ld


def complete_load(db: Session, user: User, load_id: int, received: list[dict]) -> VehicleLoad:
    """The receiving side confirms what arrived (a different person from the one who prepared it). Units that left the
    sender move once; shortfalls stay at the sender; units arriving damaged on an unload are written off, not stocked."""
    _need(user, Perm.MOBILE_STOCK)
    ld = get_load(db, user, load_id, lock=True)
    if ld.status == LoadStatus.COMPLETED:
        return ld
    if ld.status != LoadStatus.PREPARED:
        raise TransferError(409, "This load was cancelled")
    if ld.prepared_by == user.id:
        raise TransferError(403, "A different person must confirm what was received")
    store = db.get(MobileStore, ld.store_id)
    got = {r["sku_id"]: r for r in received}
    lines = {ln.sku_id: ln for ln in ld.lines}
    if set(got) != set(lines):
        raise TransferError(422, "Confirm every line of the load (0 if nothing arrived)")
    sender, receiver = (ld.other_location_id, store.location_id) if ld.direction == LoadDirection.LOAD else (store.location_id, ld.other_location_id)
    for sid, ln in lines.items():
        q, dmg = got[sid]["received_quantity"], got[sid].get("damaged_quantity") or 0
        if not 0 <= q <= ln.planned_quantity or not 0 <= dmg <= q:
            raise TransferError(422, f"SKU {sid}: received must be 0..{ln.planned_quantity} and damaged at most received")
        if dmg and ld.direction == LoadDirection.LOAD:
            raise TransferError(422, "Do not load damaged goods onto the van: leave them at the branch")
        ln.received_quantity, ln.damaged_quantity = q, dmg
    lock_balances(db, user.org_id, {(loc, sid) for sid in lines for loc in (sender, receiver)})
    for sid, ln in sorted(lines.items()):
        apply_movement(db, user, MovementRequest(location_id=sender, sku_id=sid, type=MovementType.VEHICLE_LOAD_OUT, on_hand_delta=-ln.received_quantity,
                                                 reserved_delta=-ln.planned_quantity, reference_type=REF_LOAD, reference_id=str(ld.id),
                                                 reason=f"{ld.direction.value} {store.code}"), f"vload:{ld.id}:out:{sid}")
        if ln.received_quantity - ln.damaged_quantity > 0:
            apply_movement(db, user, MovementRequest(location_id=receiver, sku_id=sid, type=MovementType.VEHICLE_LOAD_IN,
                                                     on_hand_delta=ln.received_quantity - ln.damaged_quantity, reference_type=REF_LOAD,
                                                     reference_id=str(ld.id), reason=f"{ld.direction.value} {store.code}"), f"vload:{ld.id}:in:{sid}")
        if ld.direction == LoadDirection.LOAD and ln.expiry_date is not None and ln.received_quantity:
            _add_lot(db, store, sid, ln.expiry_date, ln.received_quantity)
        elif ld.direction == LoadDirection.UNLOAD and ln.received_quantity:
            consume_lots(db, store, sid, ln.received_quantity)
    ld.status, ld.completed_by, ld.completed_at, ld.version = LoadStatus.COMPLETED, user.id, utcnow(), ld.version + 1
    audit.record(db, user, user.org_id, f"vehicle_load.completed_{ld.direction.value}", "vehicle_load", ld.id, location_id=store.location_id,
                 data={"lines": [{"sku_id": ln.sku_id, "planned": ln.planned_quantity, "received": ln.received_quantity, "damaged": ln.damaged_quantity}
                                 for ln in ld.lines]})
    return ld


def cancel_load(db: Session, user: User, load_id: int, reason: str) -> VehicleLoad:
    _need(user, Perm.MOBILE_STOCK)
    ld = get_load(db, user, load_id, lock=True)
    if ld.status == LoadStatus.CANCELLED:
        return ld
    if ld.status != LoadStatus.PREPARED:
        raise TransferError(409, "A completed load cannot be cancelled; unload instead")
    store = db.get(MobileStore, ld.store_id)
    sender = ld.other_location_id if ld.direction == LoadDirection.LOAD else store.location_id
    lock_balances(db, user.org_id, {(sender, ln.sku_id) for ln in ld.lines})
    for ln in sorted(ld.lines, key=lambda x: x.sku_id):
        apply_movement(db, user, MovementRequest(location_id=sender, sku_id=ln.sku_id, type=MovementType.RELEASE, reserved_delta=-ln.planned_quantity,
                                                 reference_type=REF_LOAD, reference_id=str(ld.id), reason=reason), f"vload:{ld.id}:release:{ln.sku_id}")
    ld.status, ld.note, ld.version = LoadStatus.CANCELLED, f"{ld.note or ''} Cancelled: {reason}".strip(), ld.version + 1
    audit.record(db, user, user.org_id, "vehicle_load.cancelled", "vehicle_load", ld.id, location_id=store.location_id, data={"reason": reason})
    return ld


# --- expiry-dated lots ------------------------------------------------------------------------------------------------

def _add_lot(db: Session, store: MobileStore, sku_id: int, expiry: date, qty: int) -> None:
    lot = db.scalar(select(VehicleStockLot).where(VehicleStockLot.store_id == store.id, VehicleStockLot.sku_id == sku_id,
                                                  VehicleStockLot.expiry_date == expiry).with_for_update())
    if lot is None:
        db.add(VehicleStockLot(org_id=store.org_id, store_id=store.id, sku_id=sku_id, expiry_date=expiry, quantity=qty))
        db.flush()
    else:
        lot.quantity += qty


def consume_lots(db: Session, store: MobileStore, sku_id: int, qty: int) -> None:
    """Earliest expiry first. Units without a lot (not expiry-tracked, or restocked by a return) consume nothing."""
    for lot in db.scalars(select(VehicleStockLot).where(VehicleStockLot.store_id == store.id, VehicleStockLot.sku_id == sku_id,
                                                        VehicleStockLot.quantity > 0).order_by(VehicleStockLot.expiry_date).with_for_update()):
        take = min(lot.quantity, qty)
        lot.quantity -= take
        qty -= take
        if qty == 0:
            return


def sellable_lot_units(db: Session, store: MobileStore, sku_id: int) -> int:
    today = datetime.now(IST).date()
    return int(db.scalar(select(func.coalesce(func.sum(VehicleStockLot.quantity), 0)).where(
        VehicleStockLot.store_id == store.id, VehicleStockLot.sku_id == sku_id, VehicleStockLot.expiry_date >= today)))


def check_expiry_for_sale(db: Session, location_id: int, lines: list[tuple[int, int]]) -> MobileStore | None:
    """Store POS hook: on a van, expiry-tracked items can only be sold from unexpired lots."""
    store = store_for_location(db, location_id)
    if store is None:
        return None
    tracked = set(db.scalars(select(Sku.id).join(Product, Product.id == Sku.product_id).where(Sku.id.in_([s for s, _ in lines]), Product.track_batches)))
    for sku_id, qty in lines:
        if sku_id in tracked and qty > (ok := sellable_lot_units(db, store, sku_id)):
            code = db.get(Sku, sku_id).code
            raise TransferError(409, f"{code}: only {ok} unexpired unit(s) on this van; expired stock cannot be sold")
    return store


def expiring(db: Session, user: User, store_id: int, within_days: int = 3) -> list[dict]:
    store = get_store(db, user, store_id)
    limit = datetime.now(IST).date() + timedelta(days=within_days)
    rows = db.execute(select(VehicleStockLot, Sku.code).join(Sku, Sku.id == VehicleStockLot.sku_id).where(
        VehicleStockLot.store_id == store.id, VehicleStockLot.quantity > 0, VehicleStockLot.expiry_date <= limit).order_by(VehicleStockLot.expiry_date)).all()
    today = datetime.now(IST).date()
    return [{"sku_id": lot.sku_id, "sku_code": code, "expiry_date": lot.expiry_date, "quantity": lot.quantity, "expired": lot.expiry_date < today}
            for lot, code in rows]


# --- van stock counts -------------------------------------------------------------------------------------------------

def submit_count(db: Session, user: User, store_id: int, lines: list[dict], run_id: int | None, note: str | None) -> VehicleCount:
    _need(user, Perm.MOBILE_STOCK)
    store = get_store(db, user, store_id, lock=True)
    ids = [ln["sku_id"] for ln in lines]
    if not ids or len(set(ids)) != len(ids):
        raise TransferError(422, "List each item once")
    on_hand = dict(db.execute(select(InventoryBalance.sku_id, InventoryBalance.on_hand).where(InventoryBalance.location_id == store.location_id,
                                                                                            InventoryBalance.sku_id.in_(ids))).all())
    c = VehicleCount(org_id=user.org_id, store_id=store.id, run_id=run_id, status=CountStatus.SUBMITTED, note=note, counted_by=user.id)
    for ln in lines:
        exp = int(on_hand.get(ln["sku_id"], 0))
        good, dmg = ln["counted_quantity"], ln.get("damaged_quantity") or 0
        c.lines.append(VehicleCountLine(sku_id=ln["sku_id"], expected_quantity=exp, counted_quantity=good, damaged_quantity=dmg,
                                        missing_quantity=max(exp - good - dmg, 0), surplus_quantity=max(good + dmg - exp, 0)))
    db.add(c)
    db.flush()
    audit.record(db, user, user.org_id, "vehicle_count.submitted", "vehicle_count", c.id, location_id=store.location_id,
                 data={"lines": [{"sku_id": ln.sku_id, "expected": ln.expected_quantity, "counted": ln.counted_quantity, "damaged": ln.damaged_quantity,
                                  "missing": ln.missing_quantity, "surplus": ln.surplus_quantity} for ln in c.lines]})
    return c


def get_count(db: Session, user: User, count_id: int, lock: bool = False) -> VehicleCount:
    stmt = select(VehicleCount).where(VehicleCount.id == count_id, VehicleCount.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    c = db.scalar(stmt)
    if c is None:
        raise TransferError(404, "Count not found")
    get_store(db, user, c.store_id)
    return c


def decide_count(db: Session, user: User, count_id: int, approve: bool, note: str) -> VehicleCount:
    """A second person approves the write-off of damaged and missing units (VEHICLE_DAMAGED / VEHICLE_MISSING, once)."""
    _need(user, Perm.INVENTORY_ADJUST_APPROVE)
    c = get_count(db, user, count_id, lock=True)
    if c.status != CountStatus.SUBMITTED:
        if (c.status == CountStatus.APPROVED) == approve:
            return c
        raise TransferError(409, f"This count was already {c.status.value}")
    if c.counted_by == user.id:
        raise TransferError(403, "A different person must approve this count")
    store = db.get(MobileStore, c.store_id)
    if approve:
        lock_balances(db, user.org_id, {(store.location_id, ln.sku_id) for ln in c.lines})
        for ln in sorted(c.lines, key=lambda x: x.sku_id):
            for qty, mtype, tag in ((ln.damaged_quantity, MovementType.VEHICLE_DAMAGED, "dmg"), (ln.missing_quantity, MovementType.VEHICLE_MISSING, "miss")):
                if qty <= 0:
                    continue
                try:
                    apply_movement(db, user, MovementRequest(location_id=store.location_id, sku_id=ln.sku_id, type=mtype, on_hand_delta=-qty,
                                                             reference_type=REF_COUNT, reference_id=str(c.id), reason=note), f"vcount:{c.id}:{ln.sku_id}:{tag}")
                except InventoryError as e:
                    raise TransferError(409, f"SKU {ln.sku_id}: {e}. Units reserved for customers cannot be written off; release them first")
                consume_lots(db, store, ln.sku_id, qty)
    c.status, c.decided_by, c.decided_at, c.decision_note = (CountStatus.APPROVED if approve else CountStatus.REJECTED), user.id, utcnow(), note
    audit.record(db, user, user.org_id, f"vehicle_count.{c.status.value}", "vehicle_count", c.id, location_id=store.location_id, data={"note": note})
    return c


# --- zones and stops --------------------------------------------------------------------------------------------------

def create_zone(db: Session, user: User, body: dict) -> ServiceZone:
    _need(user, Perm.MOBILE_MANAGE)
    base = _branch_in_scope(db, user, body["base_location_id"])
    z = ServiceZone(org_id=user.org_id, code=body["code"].strip().upper(), name=body["name"].strip(), city=body["city"].strip(),
                    postal_codes=sorted({p.strip().upper() for p in body.get("postal_codes") or [] if p.strip()}), base_location_id=base.id)
    db.add(z)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Zone code already used")
    audit.record(db, user, user.org_id, "service_zone.created", "service_zone", z.id, location_id=base.id, data={"code": z.code})
    return z


def get_zone(db: Session, user: User, zone_id: int) -> ServiceZone:
    z = db.scalar(select(ServiceZone).where(ServiceZone.id == zone_id, ServiceZone.org_id == user.org_id))
    if z is None or not _in_scope(db, user, z.base_location_id):
        raise TransferError(404, "Zone not found")
    return z


def update_zone(db: Session, user: User, zone_id: int, changes: dict) -> ServiceZone:
    _need(user, Perm.MOBILE_MANAGE)
    z = get_zone(db, user, zone_id)
    for k in ("name", "city", "is_active"):
        if changes.get(k) is not None:
            setattr(z, k, changes[k])
    if changes.get("postal_codes") is not None:
        z.postal_codes = sorted({p.strip().upper() for p in changes["postal_codes"] if p.strip()})
    audit.record(db, user, user.org_id, "service_zone.updated", "service_zone", z.id, location_id=z.base_location_id, data={k: v for k, v in changes.items() if v is not None})
    return z


def create_stop(db: Session, user: User, body: dict) -> ServiceStop:
    _need(user, Perm.MOBILE_MANAGE)
    z = get_zone(db, user, body["zone_id"])
    if body["kind"] not in STOP_KINDS:
        raise TransferError(422, "Unknown stop kind")
    if (body.get("lat") is None) != (body.get("lng") is None):
        raise TransferError(422, "Give both latitude and longitude, or neither")
    s = ServiceStop(org_id=user.org_id, zone_id=z.id, name=body["name"].strip(), kind=body["kind"], address=body["address"].strip(),
                    postal_code=body["postal_code"].strip().upper(), lat=body.get("lat"), lng=body.get("lng"),
                    max_bookings_per_visit=body.get("max_bookings_per_visit") or 30, access_note=body.get("access_note"))
    db.add(s)
    db.flush()
    audit.record(db, user, user.org_id, "service_stop.created", "service_stop", s.id, location_id=z.base_location_id, data={"zone_id": z.id, "name": s.name})
    return s


def get_stop(db: Session, user: User, stop_id: int) -> ServiceStop:
    s = db.scalar(select(ServiceStop).where(ServiceStop.id == stop_id, ServiceStop.org_id == user.org_id))
    if s is None:
        raise TransferError(404, "Stop not found")
    get_zone(db, user, s.zone_id)
    return s


def update_stop(db: Session, user: User, stop_id: int, changes: dict) -> ServiceStop:
    _need(user, Perm.MOBILE_MANAGE)
    s = get_stop(db, user, stop_id)
    for k in ("name", "address", "max_bookings_per_visit", "access_note", "is_active"):
        if changes.get(k) is not None:
            setattr(s, k, changes[k])
    if "lat" in changes and "lng" in changes and changes["lat"] is not None:
        s.lat, s.lng = changes["lat"], changes["lng"]
    audit.record(db, user, user.org_id, "service_stop.updated", "service_stop", s.id, data={k: str(v) for k, v in changes.items() if v is not None})
    return s


# --- runs (route manifests) -------------------------------------------------------------------------------------------

def _check_driver(db: Session, user: User, vehicle: Vehicle, driver_user_id: int, run_date: date) -> User:
    d = db.get(User, driver_user_id)
    if d is None or d.org_id != user.org_id or d.role != Role.DRIVER or not d.is_active:
        raise TransferError(422, "Choose an active driver")
    p = db.scalar(select(DriverProfile).where(DriverProfile.user_id == d.id))
    if p is None:
        raise TransferError(422, "This driver has no fleet profile")
    if p.license_expiry < run_date:
        raise TransferError(409, "The driver's licence expires before the run date")
    if vehicle.vehicle_type.value not in (p.authorized_vehicle_types or []):
        raise TransferError(409, f"The driver is not authorized for {vehicle.vehicle_type.value} vehicles")
    return d


def _check_vehicle(vehicle: Vehicle, run_date: date) -> None:
    if vehicle.status in (VehicleStatus.INACTIVE, VehicleStatus.UNDER_MAINTENANCE):
        raise TransferError(409, f"The vehicle is {vehicle.status.value.replace('_', ' ')}")
    for label, d in (("insurance", vehicle.insurance_expiry), ("fitness certificate", vehicle.fitness_expiry)):
        if d < run_date:
            raise TransferError(409, f"The vehicle's {label} expires before the run date")


def _check_crew(db: Session, user: User, store: MobileStore, crew_ids: list[int]) -> list[int]:
    out = []
    for uid in sorted(set(crew_ids)):
        u = db.get(User, uid)
        if u is None or u.org_id != user.org_id or not u.is_active or not has_permission(u.role, Perm.POS_SELL):
            raise TransferError(422, f"User {uid} cannot bill on the van (needs the Store POS permission)")
        allowed = accessible_location_ids(db, u)
        if allowed is not None and store.location_id not in allowed:
            raise TransferError(422, f"{u.full_name} is not assigned to this mobile store's location")
        out.append(uid)
    return out


def _windows(run_date: date, stops: list[dict]) -> None:
    prev_end = None
    for i, s in enumerate(stops, 1):
        start, end = s["window_start"], s["window_end"]
        if start.astimezone(IST).date() != run_date or end.astimezone(IST).date() != run_date:
            raise TransferError(422, f"Stop {i}: the planned window must be on the run date (India time)")
        if end <= start:
            raise TransferError(422, f"Stop {i}: the window must end after it starts")
        if prev_end is not None and start < prev_end:
            raise TransferError(422, f"Stop {i}: windows must follow the stop order without overlapping")
        prev_end = end


def create_run(db: Session, user: User, body: dict) -> MobileRun:
    _need(user, Perm.MOBILE_MANAGE)
    store = get_store(db, user, body["store_id"], lock=True)
    if not store.is_active:
        raise TransferError(409, "This mobile store is deactivated")
    run_date: date = body["run_date"]
    if run_date < datetime.now(IST).date():
        raise TransferError(422, "Runs are planned for today or later")
    vehicle = db.get(Vehicle, store.vehicle_id)
    _check_vehicle(vehicle, run_date)
    _check_driver(db, user, vehicle, body["driver_user_id"], run_date)
    crew = _check_crew(db, user, store, body.get("crew_user_ids") or [])
    stops = body["stops"]
    if not stops:
        raise TransferError(422, "Add at least one stop")
    _windows(run_date, stops)
    run = MobileRun(org_id=user.org_id, store_id=store.id, run_date=run_date, driver_user_id=body["driver_user_id"], crew_user_ids=crew,
                    status=RunStatus.PLANNED, created_by=user.id)
    for i, s in enumerate(stops, 1):
        st = get_stop(db, user, s["stop_id"])
        if not st.is_active or not db.get(ServiceZone, st.zone_id).is_active:
            raise TransferError(409, f"Stop {st.name} or its zone is inactive")
        run.stops.append(RunStop(stop_id=st.id, sequence=i, window_start=s["window_start"], window_end=s["window_end"],
                                 max_bookings=s.get("max_bookings") or st.max_bookings_per_visit))
    db.add(run)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "This mobile store or driver already has a run that day")
    _event(db, run, "planned", user, stops=len(run.stops), driver_user_id=run.driver_user_id, crew=crew)
    return run


def get_run(db: Session, user: User, run_id: int, lock: bool = False) -> MobileRun:
    stmt = select(MobileRun).where(MobileRun.id == run_id, MobileRun.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    run = db.scalar(stmt)
    if run is None:
        raise TransferError(404, "Run not found")
    if user.role == Role.DRIVER:
        if run.driver_user_id != user.id:
            raise TransferError(404, "Run not found")
    else:
        get_store(db, user, run.store_id)
    return run


def reassign_run(db: Session, user: User, run_id: int, driver_user_id: int | None, crew_user_ids: list[int] | None, reason: str) -> MobileRun:
    _need(user, Perm.MOBILE_MANAGE)
    run = get_run(db, user, run_id, lock=True)
    if run.status not in (RunStatus.PLANNED, RunStatus.IN_PROGRESS):
        raise TransferError(409, "Only planned or running runs can be reassigned")
    store = db.get(MobileStore, run.store_id)
    before = {"driver_user_id": run.driver_user_id, "crew": run.crew_user_ids}
    if driver_user_id is not None and driver_user_id != run.driver_user_id:
        _check_driver(db, user, db.get(Vehicle, store.vehicle_id), driver_user_id, run.run_date)
        run.driver_user_id = driver_user_id
    if crew_user_ids is not None:
        run.crew_user_ids = _check_crew(db, user, store, crew_user_ids)
    run.version += 1
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "That driver already has a run that day")
    _event(db, run, "reassigned", user, reason=reason, before=before, after={"driver_user_id": run.driver_user_id, "crew": run.crew_user_ids})
    return run


def _close_reservations(db: Session, actor: User | None, rs: RunStop, status: ReservationStatus, why: str) -> int:
    """Releases the van units of every open reservation at this stop visit and tells the customers."""
    from app.services.customer_notifications import notify
    run = db.get(MobileRun, rs.run_id)
    store = db.get(MobileStore, run.store_id)
    stop = db.get(ServiceStop, rs.stop_id)
    res = list(db.scalars(select(MobileReservation).where(MobileReservation.run_stop_id == rs.id, MobileReservation.status == R.RESERVED)
                          .order_by(MobileReservation.id).with_for_update()))
    for r in res:
        _release_reservation(db, actor, store, r, status, why)
        notify(db, r.org_id, r.customer_id, "mobile_reservation", {R.EXPIRED: "Reservation expired", R.MISSED: "Mobile store visit missed",
                                                                    R.CANCELLED: "Reservation cancelled"}.get(status, "Reservation update"),
               f"{r.reference} at {stop.name}: {why}", {"reservation_id": r.id, "status": status.value}, f"mres:{r.id}:{status.value}")
    return len(res)


def _release_reservation(db: Session, actor: User | None, store: MobileStore, r: MobileReservation, status: ReservationStatus, why: str,
                         keep: dict[int, int] | None = None) -> None:
    from app.services.commerce import SystemActor
    who = actor or SystemActor(org_id=r.org_id)
    lock_balances(db, r.org_id, {(store.location_id, ln.sku_id) for ln in r.lines})
    for ln in sorted(r.lines, key=lambda x: x.sku_id):
        qty = ln.quantity - (keep or {}).get(ln.sku_id, 0)
        if qty > 0:
            apply_movement(db, who, MovementRequest(location_id=store.location_id, sku_id=ln.sku_id, type=MovementType.RELEASE, reserved_delta=-qty,
                                                    reference_type=REF_RES, reference_id=str(r.id), reason=why), f"mres:{r.id}:release:{ln.sku_id}")
    r.status, r.closed_reason, r.closed_at, r.version = status, why, utcnow(), r.version + 1


def _driver_run(db: Session, driver: User, run_id: int) -> MobileRun:
    if driver.role != Role.DRIVER:
        raise TransferError(403, "Driver accounts only")
    run = db.scalar(select(MobileRun).where(MobileRun.id == run_id, MobileRun.org_id == driver.org_id).with_for_update()
                    .execution_options(populate_existing=True))
    if run is None or run.driver_user_id != driver.id:
        raise TransferError(404, "Run not found")
    return run


def _replay(db: Session, org_id: int, key: str | None) -> RunEvent | None:
    return db.scalar(select(RunEvent).where(RunEvent.org_id == org_id, RunEvent.idempotency_key == key)) if key else None


def _when(recorded_at: datetime | None) -> datetime:
    now = utcnow()
    if recorded_at is None:
        return now
    if recorded_at > now + timedelta(minutes=5):
        raise TransferError(422, "The device time is in the future; check the phone's clock")
    return recorded_at


def driver_action(db: Session, driver: User, run_id: int, action: str, *, run_stop_id: int | None = None, lat=None, lng=None,
                  recorded_at: datetime | None = None, reason: str | None = None, key: str | None = None) -> MobileRun:
    """start | arrive | depart | missed | complete, by the run's driver, replayable with an Idempotency-Key (offline queue).
    Times are the device's recorded times of what happened; nothing is estimated."""
    run = _driver_run(db, driver, run_id)
    if (prior := _replay(db, run.org_id, key)) is not None:
        if prior.run_id != run.id or prior.event != action:
            raise TransferError(409, "This Idempotency-Key was used for another action")
        return run
    when = _when(recorded_at)
    if (lat is None) != (lng is None):
        raise TransferError(422, "Give both latitude and longitude, or neither")
    rs = None
    if action in ("arrive", "depart", "missed"):
        rs = next((s for s in run.stops if s.id == run_stop_id), None)
        if rs is None:
            raise TransferError(404, "Stop not on this run")
    if action == "start":
        if run.status == RunStatus.IN_PROGRESS:
            return run
        if run.status != RunStatus.PLANNED:
            raise TransferError(409, f"The run is {run.status.value}")
        run.status, run.started_at = RunStatus.IN_PROGRESS, when
    elif run.status != RunStatus.IN_PROGRESS:
        raise TransferError(409, "Start the run first")
    elif action == "arrive":
        if rs.status == V.ARRIVED:
            return run
        if rs.status != V.SCHEDULED:
            raise TransferError(409, f"This stop is {rs.status.value}")
        if any(s.status == V.ARRIVED for s in run.stops):
            raise TransferError(409, "Leave the current stop before arriving at the next one")
        rs.status, rs.arrived_at = V.ARRIVED, when
    elif action == "depart":
        if rs.status == V.DEPARTED:
            return run
        if rs.status != V.ARRIVED:
            raise TransferError(409, "Arrive at this stop first")
        rs.status, rs.departed_at = V.DEPARTED, when
        _close_reservations(db, driver, rs, R.EXPIRED, "Not collected before the mobile store left the stop")
    elif action == "missed":
        if rs.status == V.MISSED:
            return run
        if rs.status not in (V.SCHEDULED, V.ARRIVED):
            raise TransferError(409, f"This stop is {rs.status.value}")
        if not reason or len(reason.strip()) < 3:
            raise TransferError(422, "Give the reason the stop is missed")
        rs.status, rs.missed_reason = V.MISSED, reason.strip()
        _close_reservations(db, driver, rs, R.MISSED, f"The mobile store could not make this stop: {reason.strip()}")
    elif action == "complete":
        if any(s.status == V.ARRIVED for s in run.stops):
            raise TransferError(409, "Leave the current stop first")
        for s in run.stops:
            if s.status == V.SCHEDULED:
                s.status, s.missed_reason = V.MISSED, "Run completed before this stop"
                _close_reservations(db, driver, s, R.MISSED, "The mobile store finished its route without this stop")
        run.status, run.completed_at = RunStatus.COMPLETED, when
    else:
        raise TransferError(422, "Unknown action")
    run.version += 1
    _event(db, run, action, driver, stop=rs, lat=lat, lng=lng, recorded_at=when, key=key, reason=reason)
    return run


def record_positions(db: Session, driver: User, run_id: int, points: list[dict]) -> int:
    """GPS points while the run is in progress (never before start or after completion). Each point is idempotent."""
    run = _driver_run(db, driver, run_id)
    if run.status != RunStatus.IN_PROGRESS:
        raise TransferError(409, "Positions are only shared while the run is in progress")
    n = 0
    for p in points:
        key = f"pos:{run.id}:{p['event_id']}"
        if _replay(db, run.org_id, key) is not None:
            continue
        _event(db, run, "position", driver, lat=p["lat"], lng=p["lng"], recorded_at=_when(p["recorded_at"]), key=key)
        n += 1
    return n


def cancel_run(db: Session, user: User, run_id: int, reason: str) -> MobileRun:
    _need(user, Perm.MOBILE_MANAGE)
    run = get_run(db, user, run_id, lock=True)
    if run.status == RunStatus.CANCELLED:
        return run
    if run.status != RunStatus.PLANNED:
        raise TransferError(409, "Only a planned run can be cancelled; the driver completes a running one")
    for s in run.stops:
        if s.status == V.SCHEDULED:
            s.status = V.CANCELLED
            _close_reservations(db, user, s, R.MISSED, f"The visit was cancelled: {reason}")
    run.status, run.cancel_reason, run.version = RunStatus.CANCELLED, reason, run.version + 1
    _event(db, run, "cancelled", user, reason=reason)
    return run


def move_stop(db: Session, user: User, run_stop_id: int, target_run_id: int, window_start: datetime, window_end: datetime, reason: str) -> RunStop:
    """Reassigns a scheduled stop visit (and its reservations) to another run. All or nothing: every reserved unit must be
    re-reserved on the target van, otherwise nothing moves."""
    _need(user, Perm.MOBILE_MANAGE)
    rs = db.scalar(select(RunStop).where(RunStop.id == run_stop_id).with_for_update())
    if rs is None:
        raise TransferError(404, "Stop visit not found")
    src = get_run(db, user, rs.run_id, lock=True)
    dst = get_run(db, user, target_run_id, lock=True)
    if rs.status != V.SCHEDULED or src.status not in (RunStatus.PLANNED, RunStatus.IN_PROGRESS):
        raise TransferError(409, "Only a scheduled visit of a live run can be moved")
    if dst.id == src.id or dst.status != RunStatus.PLANNED:
        raise TransferError(409, "Move it to another planned run")
    stops = [{"window_start": s.window_start, "window_end": s.window_end} for s in dst.stops if s.status == V.SCHEDULED]
    stops = sorted([*stops, {"window_start": window_start, "window_end": window_end}], key=lambda s: s["window_start"])
    _windows(dst.run_date, stops)
    new = RunStop(run_id=dst.id, stop_id=rs.stop_id, sequence=max((s.sequence for s in dst.stops), default=0) + 1, window_start=window_start,
                  window_end=window_end, max_bookings=rs.max_bookings)
    dst.stops.append(new)
    db.flush()
    src_store, dst_store = db.get(MobileStore, src.store_id), db.get(MobileStore, dst.store_id)
    for r in db.scalars(select(MobileReservation).where(MobileReservation.run_stop_id == rs.id, MobileReservation.status == R.RESERVED).with_for_update()):
        if dst_store.id != src_store.id:
            lock_balances(db, r.org_id, {(loc, ln.sku_id) for ln in r.lines for loc in (src_store.location_id, dst_store.location_id)})
            for ln in sorted(r.lines, key=lambda x: x.sku_id):
                apply_movement(db, user, MovementRequest(location_id=src_store.location_id, sku_id=ln.sku_id, type=MovementType.RELEASE, reserved_delta=-ln.quantity,
                                                         reference_type=REF_RES, reference_id=str(r.id), reason="Stop moved"), f"mres:{r.id}:move-out:{new.id}:{ln.sku_id}")
                try:
                    apply_movement(db, user, MovementRequest(location_id=dst_store.location_id, sku_id=ln.sku_id, type=MovementType.RESERVE, reserved_delta=ln.quantity,
                                                             reference_type=REF_RES, reference_id=str(r.id), reason="Stop moved"), f"mres:{r.id}:move-in:{new.id}:{ln.sku_id}")
                except InventoryError:
                    raise TransferError(409, f"The other van cannot hold reservation {r.reference} ({ln.sku_code}); nothing was moved")
            r.store_id = dst_store.id
        r.run_stop_id, r.version = new.id, r.version + 1
    rs.status, rs.moved_to_id = V.MOVED, new.id
    _event(db, src, "stop_moved", user, stop=rs, reason=reason, to_run_id=dst.id, to_run_stop_id=new.id)
    _event(db, dst, "stop_added", user, stop=new, reason=reason, from_run_stop_id=rs.id)
    return new


# --- customer: discovery and reservations -----------------------------------------------------------------------------

def _visit_open(rs: RunStop, run: MobileRun) -> bool:
    return run.status in (RunStatus.PLANNED, RunStatus.IN_PROGRESS) and rs.status in (V.SCHEDULED, V.ARRIVED) and rs.window_end > utcnow()


def _booked(db: Session, rs: RunStop) -> int:
    return db.scalar(select(func.count()).select_from(MobileReservation).where(
        MobileReservation.run_stop_id == rs.id, MobileReservation.status.in_([R.RESERVED, R.COLLECTED]))) or 0


def upcoming_visits(db: Session, org_id: int, postal_code: str | None, zone_id: int | None, days: int = 7) -> list[dict]:
    now = utcnow()
    stmt = (select(RunStop, MobileRun, ServiceStop, ServiceZone, MobileStore).join(MobileRun, MobileRun.id == RunStop.run_id)
            .join(ServiceStop, ServiceStop.id == RunStop.stop_id).join(ServiceZone, ServiceZone.id == ServiceStop.zone_id)
            .join(MobileStore, MobileStore.id == MobileRun.store_id)
            .where(MobileRun.org_id == org_id, MobileRun.status.in_([RunStatus.PLANNED, RunStatus.IN_PROGRESS]),
                   RunStop.status.in_([V.SCHEDULED, V.ARRIVED]), RunStop.window_end > now, RunStop.window_start < now + timedelta(days=days),
                   MobileStore.is_active, ServiceStop.is_active, ServiceZone.is_active).order_by(RunStop.window_start))
    if zone_id is not None:
        stmt = stmt.where(ServiceZone.id == zone_id)
    rows = db.execute(stmt.limit(200)).all()
    out = []
    for rs, _run, stop, zone, store in rows:
        if postal_code and postal_code.strip().upper() not in {stop.postal_code, *zone.postal_codes}:
            continue
        booked = _booked(db, rs)
        out.append({"run_stop_id": rs.id, "store_name": store.name, "classification": store.classification.value, "stop_name": stop.name,
                    "stop_kind": stop.kind, "address": stop.address, "postal_code": stop.postal_code, "zone": zone.name, "city": zone.city,
                    "window_start": rs.window_start, "window_end": rs.window_end, "status": rs.status.value, "arrived_at": rs.arrived_at,
                    "reservations_open": rs.status == V.SCHEDULED and booked < rs.max_bookings, "full": booked >= rs.max_bookings})
    return out


def _visit(db: Session, org_id: int, run_stop_id: int, lock: bool = False) -> tuple[RunStop, MobileRun, MobileStore]:
    stmt = select(RunStop).where(RunStop.id == run_stop_id)
    if lock:
        stmt = stmt.with_for_update()
    rs = db.scalar(stmt)
    run = db.get(MobileRun, rs.run_id) if rs else None
    if rs is None or run.org_id != org_id:
        raise TransferError(404, "Visit not found")
    return rs, run, db.get(MobileStore, run.store_id)


def visit_inventory(db: Session, org_id: int, run_stop_id: int, q: str | None) -> dict:
    """What the van carries for this visit: approved, sellable items with an availability label (no stock counts) and the
    van's price list (estimate: the van bills its current prices)."""
    from app.services.commerce import stock_label
    from app.services.pos import line_math, settings_for
    rs, run, store = _visit(db, org_id, run_stop_id)
    if not _visit_open(rs, run) or not store.is_active:
        raise TransferError(404, "Visit not found")
    st = settings_for(db, org_id, store.location_id)
    stmt = (select(Sku, Product, InventoryBalance).join(Product, Product.id == Sku.product_id)
            .join(InventoryBalance, (InventoryBalance.sku_id == Sku.id) & (InventoryBalance.location_id == store.location_id))
            .where(Sku.org_id == org_id, Sku.is_active, Sku.price > 0, Product.status == ProductStatus.ACTIVE, InventoryBalance.on_hand > 0)
            .order_by(Product.name, Sku.code))
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q.strip()}%"))
    items = []
    for sku, prod, bal in db.execute(stmt.limit(200)).all():
        if not _approved(store, prod):
            continue
        avail = bal.on_hand - bal.reserved
        if prod.track_batches:
            avail = min(avail, sellable_lot_units(db, store, sku.id))
        price = line_math(Decimal(sku.price), Decimal(sku.price), 1, Decimal(prod.tax_rate_pct), st.prices_include_tax, Decimal(0))["line_total"] if st else None
        items.append({"sku_id": sku.id, "sku_code": sku.code, "product_name": prod.name, "attributes": sku.attributes or {}, "unit_price": price,
                      "availability": stock_label(avail), "reservable": rs.status == V.SCHEDULED and avail > 0 and st is not None and st.enabled})
    return {"run_stop_id": rs.id, "currency": st.currency if st else "INR", "prices_include_tax": True, "items": items,
            "notice": "Prices are the van's current prices; you pay at the van." if st else "This van is not billing yet."}


def reserve(db: Session, c: Customer, run_stop_id: int, items: list[dict], key: str) -> tuple[MobileReservation, bool]:
    from app.services.pos import line_math, settings_for
    prior = db.scalar(select(MobileReservation).where(MobileReservation.customer_id == c.id, MobileReservation.idempotency_key == key))
    if prior is not None:
        return prior, True
    if c.status != CustomerStatus.ACTIVE:
        raise TransferError(403, "Account not active")
    rs, run, store = _visit(db, c.org_id, run_stop_id, lock=True)       # serializes bookings of this visit (capacity)
    if not _visit_open(rs, run) or rs.status != V.SCHEDULED or not store.is_active:
        raise TransferError(409, "Reservations are closed for this visit")
    st = settings_for(db, c.org_id, store.location_id)
    if st is None or not st.enabled:
        raise TransferError(409, "This mobile store does not take reservations yet")
    if _booked(db, rs) >= rs.max_bookings:
        raise TransferError(409, "This stop is fully booked for this visit")
    if db.scalar(select(MobileReservation.id).where(MobileReservation.run_stop_id == rs.id, MobileReservation.customer_id == c.id,
                                                    MobileReservation.status == R.RESERVED)):
        raise TransferError(409, "You already have a reservation for this visit; cancel it to change it")
    ids = [i["sku_id"] for i in items]
    if not ids or len(ids) > MAX_RES_LINES or len(set(ids)) != len(ids) or any(not 1 <= i["quantity"] <= MAX_RES_QTY for i in items):
        raise TransferError(422, f"Reserve 1-{MAX_RES_LINES} different items, 1-{MAX_RES_QTY} of each")
    found = {sku.id: (sku, p) for sku, p in db.execute(select(Sku, Product).join(Product, Product.id == Sku.product_id).where(
        Sku.org_id == c.org_id, Sku.id.in_(ids), Sku.is_active, Sku.price > 0, Product.status == ProductStatus.ACTIVE)).all()}
    lines, total = [], Decimal("0.00")
    for i in items:
        if i["sku_id"] not in found or not _approved(store, found[i["sku_id"]][1]):
            raise TransferError(404, "This item is not sold on this mobile store")
        sku, prod = found[i["sku_id"]]
        if prod.track_batches and sellable_lot_units(db, store, sku.id) < i["quantity"]:
            raise TransferError(409, f"{prod.name}: not enough on the van")
        m = line_math(Decimal(sku.price), Decimal(sku.price), i["quantity"], Decimal(prod.tax_rate_pct), st.prices_include_tax, Decimal(0))
        total += m["line_total"]
        lines.append(MobileReservationLine(sku_id=sku.id, sku_code=sku.code, product_name=prod.name, quantity=i["quantity"], unit_price=sku.price))
    now = utcnow()
    r = MobileReservation(org_id=c.org_id, reference=f"pending-{key}"[:30], customer_id=c.id, store_id=store.id, run_stop_id=rs.id, status=R.RESERVED,
                          estimated_total=total, currency=st.currency, idempotency_key=key, lines=lines)
    db.add(r)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Duplicate reservation request")
    r.reference = f"MRV-{now:%Y%m%d}-{r.id:06d}"
    from app.services.commerce import SystemActor
    lock_balances(db, c.org_id, {(store.location_id, i) for i in ids})
    for ln in sorted(r.lines, key=lambda x: x.sku_id):
        try:
            apply_movement(db, SystemActor(org_id=c.org_id), MovementRequest(location_id=store.location_id, sku_id=ln.sku_id, type=MovementType.RESERVE,
                                                                            reserved_delta=ln.quantity, reference_type=REF_RES, reference_id=str(r.id)),
                           f"mres:{r.id}:reserve:{ln.sku_id}")
        except InventoryError:
            raise TransferError(409, f"{ln.product_name} just sold out on the van; nothing was reserved")
    audit.record(db, None, c.org_id, "mobile_reservation.created", "mobile_reservation", r.id, location_id=store.location_id,
                 data={"customer_id": c.id, "run_stop_id": rs.id, "lines": [{"sku_id": ln.sku_id, "quantity": ln.quantity} for ln in r.lines]})
    return r, False


def customer_reservation(db: Session, c: Customer, reservation_id: int, lock: bool = False) -> MobileReservation:
    stmt = select(MobileReservation).where(MobileReservation.id == reservation_id, MobileReservation.customer_id == c.id, MobileReservation.org_id == c.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    r = db.scalar(stmt)
    if r is None:
        raise TransferError(404, "Reservation not found")
    return r


def cancel_by_customer(db: Session, c: Customer, reservation_id: int) -> MobileReservation:
    r = customer_reservation(db, c, reservation_id, lock=True)
    if r.status == R.CANCELLED:
        return r
    if r.status != R.RESERVED:
        raise TransferError(409, f"This reservation is {r.status.value}")
    _release_reservation(db, None, db.get(MobileStore, r.store_id), r, R.CANCELLED, "Cancelled by the customer")
    audit.record(db, None, r.org_id, "mobile_reservation.cancelled", "mobile_reservation", r.id, data={"customer_id": c.id})
    return r


# --- Store POS integration (pickup at the van) ------------------------------------------------------------------------

def reservation_for_pickup(db: Session, user: User, location_id: int, reference: str) -> MobileReservation:
    """Locks the reservation being collected at this van (called by pos.create_sale)."""
    r = db.scalar(select(MobileReservation).where(MobileReservation.org_id == user.org_id, MobileReservation.reference == reference.strip())
                  .with_for_update().execution_options(populate_existing=True))
    store = db.get(MobileStore, r.store_id) if r else None
    if r is None or store.location_id != location_id:
        raise TransferError(404, "No reservation with this reference on this van")
    if r.status != R.RESERVED:
        raise TransferError(409, f"This reservation is {r.status.value}")
    rs = db.get(RunStop, r.run_stop_id)
    if rs.status != V.ARRIVED:
        raise TransferError(409, "Reserved items are handed over while the van is at the customer's stop")
    return r


def finish_pickup(db: Session, user: User, r: MobileReservation, sale: PosSale, bought: dict[int, int]) -> None:
    """After the POS sale took the reserved units it bought, releases any reserved units the customer did not take."""
    store = db.get(MobileStore, r.store_id)
    _release_reservation(db, user, store, r, R.COLLECTED, f"Collected: receipt {sale.number}", keep={k: min(v, next(
        (ln.quantity for ln in r.lines if ln.sku_id == k), 0)) for k, v in bought.items()})
    r.pos_sale_id = sale.id
    audit.record(db, user, r.org_id, "mobile_reservation.collected", "mobile_reservation", r.id, location_id=store.location_id,
                 data={"sale_id": sale.id, "number": sale.number})


# --- staff views ------------------------------------------------------------------------------------------------------

def run_view(db: Session, run: MobileRun, staff: bool = True) -> dict:
    store = db.get(MobileStore, run.store_id)
    driver = db.get(User, run.driver_user_id)
    stops = []
    for rs in run.stops:
        st = db.get(ServiceStop, rs.stop_id)
        res = list(db.scalars(select(MobileReservation).where(MobileReservation.run_stop_id == rs.id).order_by(MobileReservation.id)))
        stops.append({"id": rs.id, "sequence": rs.sequence, "stop_id": st.id, "stop_name": st.name, "kind": st.kind, "address": st.address,
                      "postal_code": st.postal_code, "lat": st.lat, "lng": st.lng, "access_note": st.access_note, "window_start": rs.window_start,
                      "window_end": rs.window_end, "max_bookings": rs.max_bookings, "status": rs.status.value, "arrived_at": rs.arrived_at,
                      "departed_at": rs.departed_at, "missed_reason": rs.missed_reason, "moved_to_id": rs.moved_to_id,
                      "booked": sum(1 for r in res if r.status in (R.RESERVED, R.COLLECTED)),
                      "reservations": [{"id": r.id, "reference": r.reference, "status": r.status.value, "items": sum(ln.quantity for ln in r.lines),
                                        "lines": [{"sku_code": ln.sku_code, "product_name": ln.product_name, "quantity": ln.quantity} for ln in r.lines]}
                                       for r in res]})
    return {"id": run.id, "store_id": store.id, "store_code": store.code, "store_name": store.name, "location_id": store.location_id,
            "run_date": run.run_date, "status": run.status.value, "driver_user_id": run.driver_user_id, "driver_name": driver.full_name if driver else "",
            "crew_user_ids": run.crew_user_ids, "started_at": run.started_at, "completed_at": run.completed_at, "cancel_reason": run.cancel_reason,
            "stops": stops}


def stock_view(db: Session, store: MobileStore) -> list[dict]:
    rows = db.execute(select(InventoryBalance, Sku, Product).join(Sku, Sku.id == InventoryBalance.sku_id).join(Product, Product.id == Sku.product_id)
                      .where(InventoryBalance.location_id == store.location_id, (InventoryBalance.on_hand > 0) | (InventoryBalance.reserved > 0))
                      .order_by(Product.name)).all()
    lots = defaultdict(list)
    for lot in db.scalars(select(VehicleStockLot).where(VehicleStockLot.store_id == store.id, VehicleStockLot.quantity > 0).order_by(VehicleStockLot.expiry_date)):
        lots[lot.sku_id].append({"expiry_date": lot.expiry_date, "quantity": lot.quantity})
    return [{"sku_id": sku.id, "sku_code": sku.code, "product_name": p.name, "on_hand": b.on_hand, "reserved": b.reserved, "available": b.on_hand - b.reserved,
             "weight_kg": sku.weight_kg, "expiry_tracked": p.track_batches, "lots": lots.get(sku.id, [])} for b, sku, p in rows]


# --- costs ------------------------------------------------------------------------------------------------------------

def add_cost(db: Session, user: User, run_id: int, kind: str, amount: Decimal, reference: str) -> RunCost:
    _need(user, Perm.MOBILE_MANAGE)
    run = get_run(db, user, run_id)
    if kind not in COST_KINDS:
        raise TransferError(422, "Unknown cost kind")
    c = RunCost(org_id=user.org_id, run_id=run.id, kind=kind, amount=amount, reference=reference.strip(), recorded_by=user.id)
    db.add(c)
    db.flush()
    audit.record(db, user, user.org_id, "mobile_run.cost_recorded", "mobile_run", run.id, data={"cost_id": c.id, "kind": kind, "amount": str(amount), "reference": c.reference})
    return c


def verify_cost(db: Session, user: User, cost_id: int) -> RunCost:
    _need(user, Perm.MOBILE_MANAGE)
    c = db.scalar(select(RunCost).where(RunCost.id == cost_id, RunCost.org_id == user.org_id).with_for_update())
    if c is None:
        raise TransferError(404, "Cost not found")
    get_run(db, user, c.run_id)
    if c.verified_at is not None:
        return c
    if c.recorded_by == user.id:
        raise TransferError(403, "A different person must verify this cost against its document")
    c.verified_by, c.verified_at = user.id, utcnow()
    audit.record(db, user, user.org_id, "mobile_run.cost_verified", "mobile_run", c.run_id, data={"cost_id": c.id})
    return c


# --- insights (real data only) ----------------------------------------------------------------------------------------

def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = [(math.radians(float(x)), math.radians(float(y))) for x, y in (a, b)]
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(h))


def _sales_in_run(db: Session, store: MobileStore, run: MobileRun):
    if run.started_at is None:
        return []
    end = run.completed_at or utcnow()
    return list(db.scalars(select(PosSale).where(PosSale.location_id == store.location_id, PosSale.sold_at >= run.started_at, PosSale.sold_at <= end)))


def run_analysis(db: Session, user: User, run_id: int) -> dict:
    run = get_run(db, user, run_id)
    store = db.get(MobileStore, run.store_id)
    base = db.get(Location, store.base_location_id)
    pts = [(float(base.latitude), float(base.longitude))] if base.latitude is not None and base.longitude is not None else []
    planned_missing = []
    for rs in run.stops:
        st = db.get(ServiceStop, rs.stop_id)
        if st.lat is None:
            planned_missing.append(st.name)
        else:
            pts.append((float(st.lat), float(st.lng)))
    planned_km = round(sum(haversine_km(pts[i], pts[i + 1]) for i in range(len(pts) - 1)), 2) if len(pts) > 1 and not planned_missing else None
    gps = [(float(e.lat), float(e.lng)) for e in db.scalars(select(RunEvent).where(RunEvent.run_id == run.id, RunEvent.lat.is_not(None))
                                                                 .order_by(RunEvent.recorded_at, RunEvent.id))]
    sales = _sales_in_run(db, store, run)
    visited = [rs for rs in run.stops if rs.status in (V.ARRIVED, V.DEPARTED)]
    on_time = [rs for rs in visited if rs.arrived_at and rs.window_start <= rs.arrived_at <= rs.window_end]
    res = list(db.scalars(select(MobileReservation).where(MobileReservation.run_stop_id.in_([rs.id for rs in run.stops]))))
    costs = list(db.scalars(select(RunCost).where(RunCost.run_id == run.id)))
    verified = [c for c in costs if c.verified_at is not None]
    v = db.get(Vehicle, store.vehicle_id)
    load = load_kg(db, store)
    return {"run_id": run.id, "status": run.status.value,
            "planned_straight_line_km": planned_km, "planned_distance_note": "Straight-line between stops (no road network); "
            + (f"missing coordinates: {', '.join(planned_missing)}" if planned_missing else "from the base branch when it has coordinates"),
            "recorded_gps_km": round(sum(haversine_km(gps[i], gps[i + 1]) for i in range(len(gps) - 1)), 2) if len(gps) > 1 else None,
            "gps_points": len(gps), "stops_planned": len(run.stops), "stops_visited": len(visited),
            "stops_missed": sum(1 for rs in run.stops if rs.status == V.MISSED), "arrived_within_window": len(on_time),
            "sales_count": len(sales), "sales_total": str(sum((Decimal(s.grand_total) for s in sales), Decimal("0.00"))),
            "reservations": {s.value: sum(1 for r in res if r.status == s) for s in ReservationStatus},
            "load_now_known_kg": str(load["known_kg"]), "vehicle_max_load_kg": str(v.max_load_kg),
            "load_utilization_pct": str(round(load["known_kg"] * 100 / Decimal(v.max_load_kg), 1)) if not load["unknown_weight_skus"] else None,
            "unknown_weight_skus": load["unknown_weight_skus"],
            "verified_cost_total": str(sum((Decimal(c.amount) for c in verified), Decimal("0.00"))) if verified else None,
            "unverified_costs": len(costs) - len(verified),
            "cost_per_visited_stop": str(round(sum(Decimal(c.amount) for c in verified) / len(visited), 2)) if verified and visited else None}


def utilization(db: Session, user: User, store_id: int, start: date, end: date) -> dict:
    store = get_store(db, user, store_id)
    runs = list(db.scalars(select(MobileRun).where(MobileRun.store_id == store.id, MobileRun.run_date >= start, MobileRun.run_date <= end)
                           .order_by(MobileRun.run_date)))
    done = [r for r in runs if r.status == RunStatus.COMPLETED]
    stops = [rs for r in done for rs in r.stops]
    visited = [rs for rs in stops if rs.status == V.DEPARTED]
    hours = sum(((r.completed_at - r.started_at).total_seconds() / 3600 for r in done if r.started_at and r.completed_at), 0.0)
    at_stops = sum(((rs.departed_at - rs.arrived_at).total_seconds() / 3600 for rs in visited if rs.arrived_at and rs.departed_at), 0.0)
    sales = [s for r in done for s in _sales_in_run(db, store, r)]
    total = sum((Decimal(s.grand_total) for s in sales), Decimal("0.00"))
    loads = list(db.scalars(select(VehicleLoad).where(VehicleLoad.store_id == store.id, VehicleLoad.direction == LoadDirection.LOAD,
                                                      VehicleLoad.status == LoadStatus.COMPLETED)))
    pct = [Decimal(ld.load_check["on_van_known_kg"]) + Decimal(ld.load_check["adding_known_kg"]) for ld in loads
           if ld.load_check and not ld.load_check.get("unknown_weight_skus")]
    return {"store_id": store.id, "start": start, "end": end, "runs_planned": len(runs), "runs_completed": len(done),
            "runs_cancelled": sum(1 for r in runs if r.status == RunStatus.CANCELLED), "stops_planned": len(stops), "stops_visited": len(visited),
            "route_hours": round(hours, 2), "hours_at_stops": round(at_stops, 2), "share_of_time_at_stops_pct": round(at_stops * 100 / hours, 1) if hours else None,
            "sales_count": len(sales), "sales_total": str(total), "sales_per_visited_stop": str(round(total / len(visited), 2)) if visited else None,
            "loads_with_known_weight": len(pct), "avg_loaded_pct_of_capacity": str(round(sum(pct) / len(pct) * 100 / Decimal(db.get(Vehicle, store.vehicle_id).max_load_kg), 1))
            if pct else None}


def allocation_suggestions(db: Session, user: User, store_id: int, lookback_runs: int = 8) -> dict:
    """Units sold on the van per completed run (recent runs) vs what is available on it now. Only real sales; no sales
    history means no suggestion."""
    store = get_store(db, user, store_id)
    runs = list(db.scalars(select(MobileRun).where(MobileRun.store_id == store.id, MobileRun.status == RunStatus.COMPLETED)
                           .order_by(MobileRun.run_date.desc()).limit(lookback_runs)))
    sold: dict[int, int] = defaultdict(int)
    for r in runs:
        for s in _sales_in_run(db, store, r):
            for ln in s.lines:
                sold[ln.sku_id] += ln.quantity
    if not runs or not sold:
        return {"store_id": store.id, "runs_considered": len(runs), "suggestions": [], "note": "No completed runs with sales yet: no suggestion is made"}
    avail = dict(db.execute(select(InventoryBalance.sku_id, InventoryBalance.on_hand - InventoryBalance.reserved).where(
        InventoryBalance.location_id == store.location_id)).all())
    codes = dict(db.execute(select(Sku.id, Sku.code).where(Sku.id.in_(list(sold)))).all())
    out = []
    for sku_id, units in sorted(sold.items(), key=lambda x: -x[1]):
        per_run = math.ceil(units / len(runs))
        out.append({"sku_id": sku_id, "sku_code": codes.get(sku_id), "sold_in_runs": units, "avg_per_run": round(units / len(runs), 2),
                    "available_on_van": int(avail.get(sku_id, 0)), "suggested_load": max(per_run - int(avail.get(sku_id, 0)), 0)})
    return {"store_id": store.id, "runs_considered": len(runs), "suggestions": out,
            "note": f"Average units sold per completed run over the last {len(runs)} run(s), minus what is on the van now"}


def consolidation(db: Session, user: User, days: int = 3) -> list[dict]:
    """Open home-delivery orders whose postal code is served by an upcoming mobile-store visit from the same branch:
    candidates to hand over at the stop. A suggestion for staff only; nothing changes automatically."""
    allowed = accessible_location_ids(db, user)
    stmt = select(Order).where(Order.org_id == user.org_id, Order.fulfillment_type == FulfillmentType.DELIVERY,
                               Order.status.in_([OrderStatus.CONFIRMED, OrderStatus.PICKING, OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH]))
    if allowed is not None:
        stmt = stmt.where(Order.location_id.in_(allowed))
    orders = list(db.scalars(stmt.limit(500)))
    if not orders:
        return []
    now = utcnow()
    visits = db.execute(select(RunStop, MobileRun, ServiceStop, ServiceZone, MobileStore).join(MobileRun, MobileRun.id == RunStop.run_id)
                        .join(ServiceStop, ServiceStop.id == RunStop.stop_id).join(ServiceZone, ServiceZone.id == ServiceStop.zone_id)
                        .join(MobileStore, MobileStore.id == MobileRun.store_id)
                        .where(MobileRun.org_id == user.org_id, MobileRun.status == RunStatus.PLANNED, RunStop.status == V.SCHEDULED,
                               RunStop.window_start > now, RunStop.window_start < now + timedelta(days=days)).order_by(RunStop.window_start)).all()
    out = []
    for o in orders:
        pin = str((o.delivery_address or {}).get("postal_code", "")).strip().upper()
        for rs, run, stop, zone, store in visits:
            if store.base_location_id == o.location_id and (pin == stop.postal_code or pin in zone.postal_codes):
                out.append({"order_id": o.id, "order_reference": o.reference, "postal_code": pin, "run_id": run.id, "run_stop_id": rs.id,
                            "store_code": store.code, "stop_name": stop.name, "window_start": rs.window_start})
                break
    return out


def demand(db: Session, user: User, days: int = 90) -> dict:
    """Per stop: visits, reservations and van sales per visit; and postal codes with delivered online orders but no active
    stop. Counts only; no forecast is made."""
    allowed = accessible_location_ids(db, user)
    since = utcnow() - timedelta(days=days)
    zones = [z for z in db.scalars(select(ServiceZone).where(ServiceZone.org_id == user.org_id)) if allowed is None or z.base_location_id in allowed]
    stops = list(db.scalars(select(ServiceStop).where(ServiceStop.zone_id.in_([z.id for z in zones]))))
    per = []
    for st in stops:
        visits = list(db.scalars(select(RunStop).where(RunStop.stop_id == st.id, RunStop.status == V.DEPARTED, RunStop.departed_at >= since)))
        missed = db.scalar(select(func.count()).select_from(RunStop).where(RunStop.stop_id == st.id, RunStop.status == V.MISSED, RunStop.window_start >= since))
        res = db.scalar(select(func.count()).select_from(MobileReservation).where(MobileReservation.run_stop_id.in_([v.id for v in visits]),
                                                                                  MobileReservation.status.in_([R.COLLECTED, R.EXPIRED]))) if visits else 0
        sales_total, sales_n = Decimal("0.00"), 0
        for v in visits:
            run = db.get(MobileRun, v.run_id)
            store = db.get(MobileStore, run.store_id)
            for s in db.scalars(select(PosSale).where(PosSale.location_id == store.location_id, PosSale.sold_at >= v.arrived_at, PosSale.sold_at <= v.departed_at)):
                sales_total += Decimal(s.grand_total)
                sales_n += 1
        per.append({"stop_id": st.id, "stop_name": st.name, "postal_code": st.postal_code, "visits": len(visits), "missed": missed,
                    "reservations_per_visit": round(res / len(visits), 2) if visits else None, "sales_per_visit": round(sales_n / len(visits), 2) if visits else None,
                    "sales_total": str(sales_total)})
    covered = {st.postal_code for st in stops if st.is_active}
    stmt = select(Order.delivery_address).where(Order.org_id == user.org_id, Order.status == OrderStatus.DELIVERED, Order.fulfillment_type == FulfillmentType.DELIVERY,
                                                Order.created_at >= since)
    if allowed is not None:
        stmt = stmt.where(Order.location_id.in_(allowed))
    counts: dict[str, int] = defaultdict(int)
    for addr in db.scalars(stmt):
        pin = str((addr or {}).get("postal_code", "")).strip().upper()
        if pin and pin not in covered:
            counts[pin] += 1
    return {"days": days, "stops": sorted(per, key=lambda x: -(x["sales_per_visit"] or 0)),
            "uncovered_postal_codes": [{"postal_code": p, "delivered_orders": n} for p, n in sorted(counts.items(), key=lambda x: -x[1])[:20]],
            "note": "Recorded visits, reservations, van sales and delivered home-delivery orders only"}


def store_classes() -> list[str]:
    return [c.value for c in MobileStoreClass]
