"""Stock transfer lifecycle. Every stock change goes through inventory.apply_movement.

Lock order (deadlock avoidance): stock_transfers row -> destination locations row (approval only)
-> inventory_balances sorted by (location_id, sku_id).
"""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, Role, has_permission
from app.models import (
    CapacityStatus, GoodsReceipt, GoodsReceiptLine, InventoryMovement, Location, LocationType, MovementType,
    ReceiptStatus, Region, Shipment, ShipmentStatus, Sku, StockTransfer, StockTransferItem, TransferStatus, User,
)
from app.models.common import utcnow
from app.services import audit, capacity, outbox
from app.services.inventory import InventoryError, MovementRequest, apply_movement, lock_balances

S = TransferStatus
ALLOWED_TRANSITIONS: dict[TransferStatus, frozenset[TransferStatus]] = {
    S.DRAFT: frozenset({S.REQUESTED, S.CANCELLED}),
    S.REQUESTED: frozenset({S.APPROVED, S.REJECTED, S.CANCELLED}),
    S.APPROVED: frozenset({S.READY_FOR_DISPATCH, S.CANCELLED}),
    S.READY_FOR_DISPATCH: frozenset({S.DISPATCHED, S.CANCELLED}),
    S.DISPATCHED: frozenset({S.IN_TRANSIT, S.PARTIALLY_RECEIVED, S.RECEIVED}),
    S.IN_TRANSIT: frozenset({S.PARTIALLY_RECEIVED, S.RECEIVED}),
    S.PARTIALLY_RECEIVED: frozenset({S.PARTIALLY_RECEIVED, S.RECEIVED, S.RECONCILED}),
    S.RECEIVED: frozenset({S.RECONCILED}),
    S.REJECTED: frozenset(),
    S.RECONCILED: frozenset(),
    S.CANCELLED: frozenset(),
}
SHIPMENT_TRANSITIONS = {
    ShipmentStatus.DISPATCHED: {ShipmentStatus.IN_TRANSIT},
    ShipmentStatus.IN_TRANSIT: {ShipmentStatus.DELIVERED},
}
REF = "stock_transfer"


class TransferError(Exception):
    def __init__(self, status_code: int, detail: object):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


def _transition(t: StockTransfer, new: TransferStatus) -> None:
    if new not in ALLOWED_TRANSITIONS[t.status]:
        raise TransferError(409, f"Invalid transition {t.status.value} -> {new.value}")
    t.status = new


def _in_scope(db: Session, user: User, location_id: int) -> bool:
    allowed = accessible_location_ids(db, user)
    return allowed is None or location_id in allowed


def _require(user: User, perm: Perm) -> None:
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")


def visible_transfers_stmt(db: Session, user: User):
    stmt = select(StockTransfer).where(StockTransfer.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(StockTransfer.source_location_id.in_(allowed)
                          | StockTransfer.destination_location_id.in_(allowed))
    return stmt


def get_visible(db: Session, user: User, transfer_id: int, lock: bool = False) -> StockTransfer:
    stmt = visible_transfers_stmt(db, user).where(StockTransfer.id == transfer_id)
    if lock:
        stmt = stmt.with_for_update(of=StockTransfer).execution_options(populate_existing=True)
    t = db.scalar(stmt)
    if t is None:
        raise TransferError(404, "Transfer not found")
    return t


def _require_side(db: Session, user: User, t: StockTransfer, side: str) -> None:
    loc_id = t.source_location_id if side == "source" else t.destination_location_id
    if not _in_scope(db, user, loc_id):
        raise TransferError(403, f"Action requires access to the {side} location")


def _move(db: Session, user: User, t: StockTransfer, key: str, **kw) -> InventoryMovement:
    try:
        return apply_movement(db, user, MovementRequest(reference_type=REF, reference_id=str(t.id), **kw), key)
    except InventoryError as e:
        raise TransferError(409, str(e))


def _audit(db: Session, user: User, t: StockTransfer, action: str, location_id: int | None = None, **data):
    audit.record(db, user, t.org_id, f"transfer.{action}", "stock_transfer", t.id,
                 location_id=location_id or t.source_location_id,
                 data={"source_location_id": t.source_location_id,
                       "destination_location_id": t.destination_location_id, **data})


# --- create / submit ---------------------------------------------------------------------------

def create(db: Session, user: User, source_id: int, dest_id: int, items: list[tuple[int, int]],
           notes: str | None, submit: bool) -> StockTransfer:
    if source_id == dest_id:
        raise TransferError(422, "Source and destination must differ")
    locs = {loc.id: loc for loc in db.scalars(select(Location).where(
        Location.org_id == user.org_id, Location.id.in_([source_id, dest_id])))}
    if len(locs) != 2:
        raise TransferError(404, "Location not found")
    if not (_in_scope(db, user, source_id) or _in_scope(db, user, dest_id)):
        raise TransferError(404, "Location not found")
    if not all(loc.is_active for loc in locs.values()):
        raise TransferError(422, "Source and destination must be active")
    if any(loc.type == LocationType.VEHICLE for loc in locs.values()):
        raise TransferError(422, "Mobile stores are loaded and unloaded under Mobile retail, not by stock transfers")
    sku_ids = [s for s, _ in items]
    if not items or len(set(sku_ids)) != len(sku_ids):
        raise TransferError(422, "Items must be non-empty with unique SKUs")
    skus = db.scalars(select(Sku).where(Sku.org_id == user.org_id, Sku.id.in_(sku_ids), Sku.is_active)).all()
    if len(skus) != len(sku_ids):
        raise TransferError(422, "Unknown or inactive SKU")

    now = utcnow()
    t = StockTransfer(org_id=user.org_id, source_location_id=source_id, destination_location_id=dest_id,
                      requested_by=user.id, notes=notes,
                      status=S.REQUESTED if submit else S.DRAFT, requested_at=now if submit else None,
                      items=[StockTransferItem(sku_id=s, requested_quantity=q) for s, q in sorted(items)])
    db.add(t)
    db.flush()
    _audit(db, user, t, "create", status=t.status.value,
           items=[{"sku_id": s, "quantity": q} for s, q in sorted(items)])
    return t


def destinations(db: Session, user: User, source_id: int) -> list[dict]:
    """Permission-safe directory of locations a transfer from `source_id` may be sent to.

    Lists every other active location of the user's organization (the same set `create` accepts), with identity
    fields only: never stock, capacity or utilization. Discovering a destination grants no access to it.
    """
    _require(user, Perm.TRANSFERS_REQUEST)
    src = db.scalar(select(Location).where(Location.id == source_id, Location.org_id == user.org_id))
    if src is None or not _in_scope(db, user, source_id):
        raise TransferError(404, "Location not found")
    if not src.is_active:
        raise TransferError(422, "Source location is inactive")
    allowed = accessible_location_ids(db, user)
    rows = db.execute(select(Location, Region.name).join(Region, Region.id == Location.region_id).where(
        Location.org_id == user.org_id, Location.is_active, Location.id != source_id,
    ).order_by(Region.name, Location.code)).all()
    return [{"id": loc.id, "code": loc.code, "name": loc.name, "type": loc.type, "region_id": loc.region_id,
             "region_name": region, "transfer_eligible": True,
             "in_your_scope": allowed is None or loc.id in allowed} for loc, region in rows]


def submit(db: Session, user: User, transfer_id: int) -> StockTransfer:
    t = get_visible(db, user, transfer_id, lock=True)
    if t.requested_by != user.id:
        raise TransferError(403, "Only the creator can submit a draft")
    _transition(t, S.REQUESTED)
    t.requested_at = utcnow()
    _audit(db, user, t, "submit")
    return t


# --- approve / reject / cancel -------------------------------------------------------------------

def approve(db: Session, user: User, transfer_id: int, approved: dict[int, int] | None,
            override_reason: str | None) -> tuple[StockTransfer, capacity.CapacityCheck]:
    _require(user, Perm.TRANSFERS_APPROVE)
    t = get_visible(db, user, transfer_id, lock=True)
    _require_side(db, user, t, "source")
    if t.requested_by == user.id:
        raise TransferError(403, "Requester cannot approve their own transfer")
    _transition(t, S.APPROVED)

    approved = approved or {}
    if set(approved) - {i.sku_id for i in t.items}:
        raise TransferError(422, "Approved quantities reference SKUs not in the transfer")
    for item in t.items:
        qty = approved.get(item.sku_id, item.requested_quantity)
        if not 0 <= qty <= item.requested_quantity:
            raise TransferError(422, f"Approved quantity for SKU {item.sku_id} must be 0..{item.requested_quantity}")
        item.approved_quantity = qty
    if not any(i.approved_quantity for i in t.items):
        raise TransferError(422, "At least one item must have a positive approved quantity")

    # Serialize approvals into the same destination so capacity cannot be double-booked.
    dest = db.scalar(select(Location).where(Location.id == t.destination_location_id).with_for_update())
    skus = {s.id: s for s in db.scalars(select(Sku).where(Sku.id.in_([i.sku_id for i in t.items])))}
    check = capacity.evaluate(db, dest, [(skus[i.sku_id], i.approved_quantity) for i in t.items], t.id)
    if check.status == CapacityStatus.INSUFFICIENT:
        raise TransferError(409, {"message": "Destination capacity insufficient",
                                  "capacity": capacity_dict(check)})
    if check.status in (CapacityStatus.UNCONFIGURED, CapacityStatus.MISSING_SKU_DATA):
        if not (override_reason and has_permission(user.role, Perm.CAPACITY_OVERRIDE)):
            raise TransferError(409, {"message": "Capacity cannot be verified; an authorized reviewer must "
                                                 "approve with capacity_override_reason",
                                      "capacity": capacity_dict(check)})
        t.capacity_status, t.capacity_override_reason = CapacityStatus.REVIEWED, override_reason
        t.capacity_required = None
    else:
        t.capacity_status, t.capacity_required = CapacityStatus.OK, check.required
    t.capacity_unit = check.unit.value if check.unit else None

    lock_balances(db, t.org_id, {(t.source_location_id, i.sku_id) for i in t.items})
    for item in t.items:
        if item.approved_quantity:
            _move(db, user, t, f"transfer:{t.id}:reserve:{item.sku_id}", location_id=t.source_location_id,
                  sku_id=item.sku_id, type=MovementType.RESERVE, reserved_delta=item.approved_quantity)
    t.approved_by = t.decided_by = user.id
    t.approved_at = utcnow()
    outbox.enqueue_capacity(db, t.org_id, t.destination_location_id,
                            {"type": "transfer.approve", "transfer_id": t.id})
    _audit(db, user, t, "approve", capacity=capacity_dict(check), override_reason=override_reason,
           items=[{"sku_id": i.sku_id, "approved": i.approved_quantity} for i in t.items])
    return t, check


def reject(db: Session, user: User, transfer_id: int, reason: str) -> StockTransfer:
    _require(user, Perm.TRANSFERS_APPROVE)
    t = get_visible(db, user, transfer_id, lock=True)
    _require_side(db, user, t, "source")
    _transition(t, S.REJECTED)
    t.decided_by, t.decision_reason = user.id, reason
    _audit(db, user, t, "reject", reason=reason)
    return t


def _release_reservations(db: Session, user: User, t: StockTransfer, tag: str,
                          qty_by_sku: dict[int, int]) -> None:
    lock_balances(db, t.org_id, {(t.source_location_id, s) for s in qty_by_sku})
    for sku_id, qty in sorted(qty_by_sku.items()):
        if qty > 0:
            _move(db, user, t, f"transfer:{t.id}:{tag}:{sku_id}", location_id=t.source_location_id,
                  sku_id=sku_id, type=MovementType.RELEASE, reserved_delta=-qty)


def cancel(db: Session, user: User, transfer_id: int, reason: str) -> StockTransfer:
    t = get_visible(db, user, transfer_id, lock=True)
    reserved = t.status in (S.APPROVED, S.READY_FOR_DISPATCH)
    is_approver = has_permission(user.role, Perm.TRANSFERS_APPROVE) and _in_scope(db, user, t.source_location_id)
    if not (is_approver or (t.requested_by == user.id and not reserved)):
        raise TransferError(403, "Not allowed to cancel this transfer")
    _transition(t, S.CANCELLED)
    if reserved:
        _release_reservations(db, user, t, "cancel_release", {i.sku_id: i.approved_quantity for i in t.items})
        # the destination's inbound capacity hold ends with the cancellation
        outbox.enqueue_capacity(db, t.org_id, t.destination_location_id,
                                {"type": "transfer.cancel", "transfer_id": t.id})
    t.cancelled_by, t.cancelled_at, t.decision_reason = user.id, utcnow(), reason
    from app.services import fleet
    fleet.on_cancel(db, user, t)
    _audit(db, user, t, "cancel", reason=reason, released_reservation=reserved)
    return t


# --- dispatch / shipment -------------------------------------------------------------------------

def mark_ready(db: Session, user: User, transfer_id: int) -> StockTransfer:
    _require(user, Perm.TRANSFERS_DISPATCH)
    t = get_visible(db, user, transfer_id, lock=True)
    _require_side(db, user, t, "source")
    _transition(t, S.READY_FOR_DISPATCH)
    _audit(db, user, t, "ready_for_dispatch")
    return t


def dispatch(db: Session, user: User, transfer_id: int, key: str, quantities: dict[int, int] | None,
             driver_id: int | None) -> tuple[Shipment, bool]:
    """Returns (shipment, replayed)."""
    _require(user, Perm.TRANSFERS_DISPATCH)
    t = get_visible(db, user, transfer_id, lock=True)
    _require_side(db, user, t, "source")
    prior = db.scalar(select(Shipment).where(Shipment.org_id == t.org_id,
                                             Shipment.dispatch_idempotency_key == key))
    if prior is not None:
        if prior.transfer_id != t.id:
            raise TransferError(409, "Idempotency-Key was already used for a different transfer")
        return prior, True
    _transition(t, S.DISPATCHED)

    quantities = quantities or {}
    if set(quantities) - {i.sku_id for i in t.items}:
        raise TransferError(422, "Dispatch quantities reference SKUs not in the transfer")
    for item in t.items:
        qty = quantities.get(item.sku_id, item.approved_quantity)
        if not 0 <= qty <= item.approved_quantity:
            raise TransferError(422, f"Dispatch quantity for SKU {item.sku_id} must be 0..{item.approved_quantity}")
        item.dispatched_quantity = qty
    if not any(i.dispatched_quantity for i in t.items):
        raise TransferError(422, "Nothing to dispatch; cancel the transfer instead")
    from app.services import fleet  # local import: fleet depends on this module
    vehicle_id, driver_id, booking = fleet.before_dispatch(db, user, t, driver_id)
    if driver_id is not None:
        driver = db.get(User, driver_id)
        if driver is None or driver.org_id != t.org_id or driver.role != Role.DRIVER or not driver.is_active:
            raise TransferError(422, "assigned_driver_id must be an active driver in this organization")

    lock_balances(db, t.org_id, {(loc, i.sku_id) for i in t.items
                                 for loc in (t.source_location_id, t.destination_location_id)})
    for item in t.items:
        q = item.dispatched_quantity
        short = item.approved_quantity - q
        if short:
            _release_reservations(db, user, t, "short_release", {item.sku_id: short})
        if q:
            _move(db, user, t, f"transfer:{t.id}:out:{item.sku_id}", location_id=t.source_location_id,
                  sku_id=item.sku_id, type=MovementType.TRANSFER_OUT, on_hand_delta=-q, reserved_delta=-q)
            _move(db, user, t, f"transfer:{t.id}:in_transit:{item.sku_id}",
                  location_id=t.destination_location_id, sku_id=item.sku_id,
                  type=MovementType.TRANSFER_IN_TRANSIT, in_transit_delta=q)
    now = utcnow()
    t.dispatched_at = now
    shipment = Shipment(org_id=t.org_id, transfer_id=t.id, shipment_reference=f"SHP-{now:%Y%m%d}-{t.id:06d}",
                        status=ShipmentStatus.DISPATCHED, assigned_driver_id=driver_id, assigned_vehicle_id=vehicle_id,
                        dispatched_by=user.id, dispatch_idempotency_key=key, dispatched_at=now)
    db.add(shipment)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Idempotency-Key was already used for a different transfer")
    fleet.after_dispatch(db, user, t, shipment, booking)
    _audit(db, user, t, "dispatch", shipment_reference=shipment.shipment_reference, driver_id=driver_id,
           items=[{"sku_id": i.sku_id, "approved": i.approved_quantity, "dispatched": i.dispatched_quantity}
                  for i in t.items])
    return shipment, False


def visible_shipments_stmt(db: Session, user: User):
    return select(Shipment).join(StockTransfer, StockTransfer.id == Shipment.transfer_id).where(
        StockTransfer.id.in_(visible_transfers_stmt(db, user).with_only_columns(StockTransfer.id)))


def get_shipment(db: Session, user: User, shipment_id: int) -> Shipment:
    s = db.scalar(visible_shipments_stmt(db, user).where(Shipment.id == shipment_id))
    if s is None:
        raise TransferError(404, "Shipment not found")
    return s


def update_shipment_status(db: Session, user: User, shipment_id: int, new: ShipmentStatus) -> Shipment:
    _require(user, Perm.SHIPMENTS_UPDATE)
    s = get_shipment(db, user, shipment_id)
    t = get_visible(db, user, s.transfer_id, lock=True)
    db.refresh(s, with_for_update=True)
    if new not in SHIPMENT_TRANSITIONS.get(s.status, set()):
        raise TransferError(409, f"Invalid shipment transition {s.status.value} -> {new.value}")
    s.status = new
    if new == ShipmentStatus.IN_TRANSIT:
        s.in_transit_at = utcnow()
        if t.status == S.DISPATCHED:
            _transition(t, S.IN_TRANSIT)
        from app.services import tracking
        tracking.on_shipment_in_transit(db, user, s.id)
    elif new == ShipmentStatus.DELIVERED:
        s.delivered_at = utcnow()
        from app.services import fleet
        fleet.on_arrival(db, user, t, s, "delivered")
        from app.services import tracking
        tracking.on_shipment_delivered(db, user, s.id)
    _audit(db, user, t, "shipment_status", shipment_id=s.id, status=new.value)
    return s


# --- receipt / reconcile -------------------------------------------------------------------------

def _receipt_matches(r: GoodsReceipt, shipment_id: int, lines: list[dict]) -> bool:
    got = sorted((ln.sku_id, ln.received_quantity, ln.damaged_quantity, ln.missing_quantity) for ln in r.lines)
    want = sorted((ln["sku_id"], ln["received_quantity"], ln["damaged_quantity"], ln["missing_quantity"])
                  for ln in lines)
    return r.shipment_id == shipment_id and got == want


def receive(db: Session, user: User, shipment_id: int, key: str, lines: list[dict],
            notes: str | None) -> tuple[GoodsReceipt, bool]:
    _require(user, Perm.TRANSFERS_RECEIVE)
    s = get_shipment(db, user, shipment_id)
    t = get_visible(db, user, s.transfer_id, lock=True)
    _require_side(db, user, t, "destination")
    prior = db.scalar(select(GoodsReceipt).where(GoodsReceipt.org_id == t.org_id,
                                                 GoodsReceipt.idempotency_key == key))
    if prior is not None:
        if not _receipt_matches(prior, s.id, lines):
            raise TransferError(409, "Idempotency-Key was already used for a different receipt")
        return prior, True
    if t.status not in (S.DISPATCHED, S.IN_TRANSIT, S.PARTIALLY_RECEIVED):
        raise TransferError(409, f"Cannot receive a transfer in status {t.status.value}")

    items = {i.sku_id: i for i in t.items}
    sku_ids = [ln["sku_id"] for ln in lines]
    if not lines or len(set(sku_ids)) != len(sku_ids):
        raise TransferError(422, "Receipt lines must be non-empty with unique SKUs")
    for ln in lines:
        item = items.get(ln["sku_id"])
        total = ln["received_quantity"] + ln["damaged_quantity"] + ln["missing_quantity"]
        if item is None or item.dispatched_quantity == 0:
            raise TransferError(422, f"SKU {ln['sku_id']} was not dispatched on this shipment")
        if total <= 0 or total > item.outstanding_quantity:
            raise TransferError(422, f"SKU {ln['sku_id']}: quantities must total 1..{item.outstanding_quantity}")

    receipt = GoodsReceipt(org_id=t.org_id, shipment_id=s.id, received_by=user.id, idempotency_key=key,
                           notes=notes, status=ReceiptStatus.PARTIAL,
                           lines=[GoodsReceiptLine(**ln) for ln in lines])
    db.add(receipt)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Idempotency-Key was already used for a different receipt")

    dest = t.destination_location_id
    lock_balances(db, t.org_id, {(dest, sid) for sid in sku_ids})
    for ln in sorted(lines, key=lambda x: x["sku_id"]):
        sku_id, item = ln["sku_id"], items[ln["sku_id"]]
        for qty, mtype, tag in ((ln["received_quantity"], MovementType.TRANSFER_IN, "in"),
                                (ln["damaged_quantity"], MovementType.TRANSFER_DAMAGED, "damaged"),
                                (ln["missing_quantity"], MovementType.TRANSFER_MISSING, "missing")):
            if qty:
                _move(db, user, t, f"receipt:{receipt.id}:{tag}:{sku_id}", location_id=dest, sku_id=sku_id,
                      type=mtype, in_transit_delta=-qty,
                      on_hand_delta=qty if mtype == MovementType.TRANSFER_IN else 0,
                      reason=ln.get("notes"))
        item.received_quantity += ln["received_quantity"]
        item.damaged_quantity += ln["damaged_quantity"]
        item.missing_quantity += ln["missing_quantity"]

    complete = all(i.outstanding_quantity == 0 for i in t.items)
    _transition(t, S.RECEIVED if complete else S.PARTIALLY_RECEIVED)
    s.status = ShipmentStatus.RECEIVED if complete else ShipmentStatus.PARTIALLY_RECEIVED
    s.delivered_at = s.delivered_at or utcnow()
    receipt.status = ReceiptStatus.COMPLETE if complete else ReceiptStatus.PARTIAL
    if complete:
        t.received_at = utcnow()
    from app.services import fleet
    fleet.on_arrival(db, user, t, s, "goods_receipt")  # the vehicle has arrived once goods are being received
    from app.services import tracking
    tracking.on_receipt(db, user, s.id, complete)
    _audit(db, user, t, "receipt", location_id=dest, receipt_id=receipt.id, shipment_id=s.id,
           complete=complete, lines=lines)
    damaged = [ln for ln in lines if ln["damaged_quantity"]]
    missing = [ln for ln in lines if ln["missing_quantity"]]
    if damaged:
        _audit(db, user, t, "damage", location_id=dest, receipt_id=receipt.id,
               lines=[{"sku_id": ln["sku_id"], "damaged": ln["damaged_quantity"]} for ln in damaged])
    if missing:
        _audit(db, user, t, "shortage", location_id=dest, receipt_id=receipt.id,
               lines=[{"sku_id": ln["sku_id"], "missing": ln["missing_quantity"]} for ln in missing])
    return receipt, False


def ledger_summary(db: Session, t: StockTransfer) -> dict[int, dict[str, int]]:
    """Net ledger effect of this transfer per SKU, derived only from immutable movements."""
    out: dict[int, dict[str, int]] = {i.sku_id: {"source_on_hand": 0, "source_reserved": 0,
                                                  "dest_on_hand": 0, "dest_in_transit": 0} for i in t.items}
    moves = db.scalars(select(InventoryMovement).where(
        InventoryMovement.org_id == t.org_id, InventoryMovement.reference_type == REF,
        InventoryMovement.reference_id == str(t.id)))
    for m in moves:
        row = out[m.sku_id]
        side = "source" if m.location_id == t.source_location_id else "dest"
        row[f"{side}_on_hand"] += m.on_hand_delta
        if side == "source":
            row["source_reserved"] += m.reserved_delta
        else:
            row["dest_in_transit"] += m.in_transit_delta
    return out


def check_ledger_consistency(db: Session, t: StockTransfer) -> list[str]:
    problems = []
    summary = ledger_summary(db, t)
    for i in t.items:
        row = summary[i.sku_id]
        expected = {"source_on_hand": -i.dispatched_quantity, "source_reserved": 0,
                    "dest_on_hand": i.received_quantity, "dest_in_transit": i.outstanding_quantity}
        for k, v in expected.items():
            if row[k] != v:
                problems.append(f"SKU {i.sku_id}: {k} ledger {row[k]} != expected {v}")
    return problems


def reconcile(db: Session, user: User, transfer_id: int, reason: str | None) -> StockTransfer:
    _require(user, Perm.TRANSFERS_RECONCILE)
    t = get_visible(db, user, transfer_id, lock=True)
    _require_side(db, user, t, "destination")
    if t.status == S.PARTIALLY_RECEIVED and not reason:
        raise TransferError(422, "reason is required to close a partially received transfer")
    _transition(t, S.RECONCILED)

    written_off = []
    dest = t.destination_location_id
    lock_balances(db, t.org_id, {(dest, i.sku_id) for i in t.items})
    for i in t.items:
        if (q := i.outstanding_quantity) > 0:
            _move(db, user, t, f"transfer:{t.id}:reconcile_missing:{i.sku_id}", location_id=dest,
                  sku_id=i.sku_id, type=MovementType.TRANSFER_MISSING, in_transit_delta=-q, reason=reason)
            i.missing_quantity += q
            written_off.append({"sku_id": i.sku_id, "missing": q})
    db.flush()
    if problems := check_ledger_consistency(db, t):
        raise TransferError(500, {"message": "Ledger inconsistency; transfer not reconciled", "problems": problems})
    t.reconciled_by, t.reconciled_at = user.id, utcnow()
    _audit(db, user, t, "reconcile", location_id=dest, reason=reason, written_off_as_missing=written_off,
           totals=[{"sku_id": i.sku_id, "dispatched": i.dispatched_quantity, "received": i.received_quantity,
                    "damaged": i.damaged_quantity, "missing": i.missing_quantity} for i in t.items])
    return t


def capacity_dict(c: capacity.CapacityCheck) -> dict:
    f = lambda v: None if v is None else str(v)  # noqa: E731
    return {"status": c.status.value, "unit": c.unit.value if c.unit else None, "total": f(c.total),
            "occupied": f(c.occupied), "reserved_inbound": f(c.reserved_inbound), "required": f(c.required),
            "utilization_after_pct": f(c.utilization_after_pct), "missing_sku_ids": list(c.missing_sku_ids)}
