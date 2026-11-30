"""All stock changes go through `apply_movement`: row-locked, validated, idempotent, ledgered."""
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import InventoryBalance, InventoryMovement, MovementType, Sku, User
from app.services import audit, outbox


class InventoryError(Exception):
    pass


class IdempotencyConflict(InventoryError):
    pass


@dataclass(frozen=True)
class MovementRequest:
    location_id: int
    sku_id: int
    type: MovementType
    on_hand_delta: int = 0
    reserved_delta: int = 0
    in_transit_delta: int = 0
    reference_type: str | None = None
    reference_id: str | None = None
    reason: str | None = None


def _same_request(m: InventoryMovement, req: MovementRequest) -> bool:
    return (m.location_id, m.sku_id, m.type, m.on_hand_delta, m.reserved_delta, m.in_transit_delta) == (
        req.location_id, req.sku_id, req.type, req.on_hand_delta, req.reserved_delta, req.in_transit_delta
    )


def _existing(db: Session, org_id: int, key: str) -> InventoryMovement | None:
    return db.scalar(select(InventoryMovement).where(
        InventoryMovement.org_id == org_id, InventoryMovement.idempotency_key == key
    ))


def _replay(db: Session, org_id: int, key: str, req: MovementRequest) -> InventoryMovement | None:
    prior = _existing(db, org_id, key)
    if prior is None:
        return None
    if not _same_request(prior, req):
        raise IdempotencyConflict("Idempotency-Key was already used for a different request")
    return prior


def lock_balances(db: Session, org_id: int, pairs: set[tuple[int, int]]) -> None:
    """Locks (location_id, sku_id) balances in a fixed global order to avoid deadlocks."""
    for location_id, sku_id in sorted(pairs):
        _lock_balance(db, org_id, location_id, sku_id)


def _lock_balance(db: Session, org_id: int, location_id: int, sku_id: int) -> InventoryBalance:
    stmt = select(InventoryBalance).where(
        InventoryBalance.location_id == location_id, InventoryBalance.sku_id == sku_id
    ).with_for_update()
    bal = db.scalar(stmt)
    if bal is not None:
        return bal
    try:
        with db.begin_nested():
            db.add(InventoryBalance(org_id=org_id, location_id=location_id, sku_id=sku_id,
                                    on_hand=0, reserved=0, in_transit=0, version=0))
    except IntegrityError:
        pass  # created concurrently; lock the winner's row below
    return db.scalar(stmt)


def apply_movement(db: Session, actor: User, req: MovementRequest, idempotency_key: str) -> InventoryMovement:
    """Applies one movement inside the caller's transaction. Caller commits."""
    org_id = actor.org_id
    if (prior := _replay(db, org_id, idempotency_key, req)) is not None:
        return prior

    sku = db.get(Sku, req.sku_id)
    if sku is None or sku.org_id != org_id:
        raise InventoryError("SKU not found")

    bal = _lock_balance(db, org_id, req.location_id, req.sku_id)
    new_on_hand = bal.on_hand + req.on_hand_delta
    new_reserved = bal.reserved + req.reserved_delta
    new_in_transit = bal.in_transit + req.in_transit_delta
    if new_on_hand < 0:
        raise InventoryError(f"Insufficient stock: on hand {bal.on_hand}, change {req.on_hand_delta}")
    if new_reserved < 0:
        raise InventoryError(f"Cannot release more than reserved ({bal.reserved})")
    if new_reserved > new_on_hand:
        raise InventoryError(f"Insufficient available stock: available {bal.available}")
    if new_in_transit < 0:
        raise InventoryError(f"In-transit quantity would go negative (currently {bal.in_transit})")

    movement = InventoryMovement(
        org_id=org_id, location_id=req.location_id, sku_id=req.sku_id, type=req.type,
        on_hand_delta=req.on_hand_delta, reserved_delta=req.reserved_delta,
        on_hand_after=new_on_hand, reserved_after=new_reserved,
        in_transit_delta=req.in_transit_delta, in_transit_after=new_in_transit,
        reference_type=req.reference_type, reference_id=req.reference_id, reason=req.reason,
        idempotency_key=idempotency_key, actor_id=actor.id,
    )
    try:
        with db.begin_nested():
            bal.on_hand, bal.reserved, bal.in_transit = new_on_hand, new_reserved, new_in_transit
            bal.version += 1
            db.add(movement)
    except IntegrityError:
        # Same key committed concurrently; the savepoint rollback undid our balance change.
        db.expire(bal)
        if (prior := _replay(db, org_id, idempotency_key, req)) is not None:
            return prior
        raise

    # Phase 4: re-evaluate this location's capacity after commit (transactional outbox)
    outbox.enqueue_capacity(db, org_id, req.location_id,
                            {"type": f"inventory.{req.type.value}", "movement_id": movement.id,
                             "reference_type": req.reference_type, "reference_id": req.reference_id})
    audit.record(db, actor, org_id, f"inventory.{req.type.value}", "inventory_movement", movement.id,
                 location_id=req.location_id,
                 data={"sku_id": req.sku_id, "on_hand_delta": req.on_hand_delta,
                       "reserved_delta": req.reserved_delta, "in_transit_delta": req.in_transit_delta,
                       "reference_type": req.reference_type, "reference_id": req.reference_id})
    return movement
