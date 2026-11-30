from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import (
    accessible_location_ids, get_scoped_location, require_idempotency_key, require_permission,
)
from app.core.permissions import Perm
from app.models import (
    AdjustmentStatus, InventoryAdjustment, InventoryBalance, InventoryMovement, LocationType, MovementType, User,
)
from app.models.common import utcnow
from app.schemas import AdjustmentCreate, AdjustmentOut, BalanceOut, MovementOut, StockQtyIn
from app.services import audit
from app.services.inventory import (
    IdempotencyConflict, InventoryError, MovementRequest, apply_movement,
)

router = APIRouter(prefix="/inventory", tags=["inventory"])


def _scope(stmt, model, db: Session, user: User, location_id: int | None):
    stmt = stmt.where(model.org_id == user.org_id)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        return stmt.where(model.location_id == location_id)
    loc_ids = accessible_location_ids(db, user)
    return stmt if loc_ids is None else stmt.where(model.location_id.in_(loc_ids))


def _apply(db: Session, user: User, req: MovementRequest, key: str) -> InventoryMovement:
    loc = get_scoped_location(db, user, req.location_id)
    if loc.type == LocationType.VEHICLE:   # van stock moves only through mobile-store loads, counts, reservations and the van's POS
        raise HTTPException(422, "Mobile store stock is loaded, unloaded and counted under Mobile retail")
    try:
        movement = apply_movement(db, user, req, key)
        db.commit()
    except IdempotencyConflict as e:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))
    except InventoryError as e:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))
    return movement


def _req(body: StockQtyIn, type_: MovementType, on_hand: int = 0, reserved: int = 0) -> MovementRequest:
    return MovementRequest(location_id=body.location_id, sku_id=body.sku_id, type=type_,
                           on_hand_delta=on_hand, reserved_delta=reserved,
                           reference_type=body.reference_type, reference_id=body.reference_id,
                           reason=body.reason)


@router.get("/balances", response_model=list[BalanceOut])
def list_balances(
    location_id: int | None = None, sku_id: int | None = None,
    limit: int = Query(100, le=500), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVENTORY_READ)),
):
    stmt = _scope(select(InventoryBalance), InventoryBalance, db, user, location_id)
    if sku_id is not None:
        stmt = stmt.where(InventoryBalance.sku_id == sku_id)
    return db.scalars(stmt.order_by(InventoryBalance.id).limit(limit).offset(offset)).all()


@router.get("/movements", response_model=list[MovementOut])
def list_movements(
    location_id: int | None = None, sku_id: int | None = None,
    limit: int = Query(100, le=500), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVENTORY_READ)),
):
    stmt = _scope(select(InventoryMovement), InventoryMovement, db, user, location_id)
    if sku_id is not None:
        stmt = stmt.where(InventoryMovement.sku_id == sku_id)
    return db.scalars(stmt.order_by(InventoryMovement.id.desc()).limit(limit).offset(offset)).all()


@router.post("/receipts", response_model=MovementOut, status_code=201)
def receive_stock(body: StockQtyIn, db: Session = Depends(get_db),
                  key: str = Depends(require_idempotency_key),
                  user: User = Depends(require_permission(Perm.INVENTORY_RECEIVE))):
    return _apply(db, user, _req(body, MovementType.RECEIPT, on_hand=body.quantity), key)


@router.post("/reservations", response_model=MovementOut, status_code=201)
def reserve_stock(body: StockQtyIn, db: Session = Depends(get_db),
                  key: str = Depends(require_idempotency_key),
                  user: User = Depends(require_permission(Perm.INVENTORY_RECEIVE))):
    return _apply(db, user, _req(body, MovementType.RESERVE, reserved=body.quantity), key)


@router.post("/releases", response_model=MovementOut, status_code=201)
def release_stock(body: StockQtyIn, db: Session = Depends(get_db),
                  key: str = Depends(require_idempotency_key),
                  user: User = Depends(require_permission(Perm.INVENTORY_RECEIVE))):
    return _apply(db, user, _req(body, MovementType.RELEASE, reserved=-body.quantity), key)


@router.get("/adjustments", response_model=list[AdjustmentOut])
def list_adjustments(
    location_id: int | None = None, status_: AdjustmentStatus | None = Query(None, alias="status"),
    limit: int = Query(100, le=500), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVENTORY_READ)),
):
    stmt = _scope(select(InventoryAdjustment), InventoryAdjustment, db, user, location_id)
    if status_ is not None:
        stmt = stmt.where(InventoryAdjustment.status == status_)
    return db.scalars(stmt.order_by(InventoryAdjustment.id.desc()).limit(limit).offset(offset)).all()


@router.post("/adjustments", response_model=AdjustmentOut, status_code=201)
def request_adjustment(body: AdjustmentCreate, db: Session = Depends(get_db),
                       user: User = Depends(require_permission(Perm.INVENTORY_ADJUST_REQUEST))):
    if body.quantity_delta == 0:
        raise HTTPException(422, "quantity_delta must be non-zero")
    get_scoped_location(db, user, body.location_id)
    adj = InventoryAdjustment(org_id=user.org_id, requested_by=user.id, **body.model_dump())
    db.add(adj)
    db.flush()
    audit.record(db, user, user.org_id, "inventory.adjustment_request", "inventory_adjustment", adj.id,
                 location_id=adj.location_id, data=body.model_dump())
    db.commit()
    return adj


def _pending_adjustment(db: Session, user: User, adjustment_id: int) -> InventoryAdjustment:
    adj = db.scalar(select(InventoryAdjustment).where(
        InventoryAdjustment.id == adjustment_id, InventoryAdjustment.org_id == user.org_id
    ).with_for_update())
    if adj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Adjustment not found")
    get_scoped_location(db, user, adj.location_id)
    if adj.status != AdjustmentStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Adjustment already {adj.status.value}")
    if adj.requested_by == user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Requester cannot decide their own adjustment")
    return adj


@router.post("/adjustments/{adjustment_id}/approve", response_model=AdjustmentOut)
def approve_adjustment(adjustment_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_permission(Perm.INVENTORY_ADJUST_APPROVE))):
    adj = _pending_adjustment(db, user, adjustment_id)
    req = MovementRequest(location_id=adj.location_id, sku_id=adj.sku_id, type=MovementType.ADJUSTMENT,
                          on_hand_delta=adj.quantity_delta, reference_type="inventory_adjustment",
                          reference_id=str(adj.id), reason=adj.reason)
    try:
        movement = apply_movement(db, user, req, f"adjustment:{adj.id}")
    except InventoryError as e:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(e))
    adj.status, adj.decided_by, adj.decided_at = AdjustmentStatus.APPROVED, user.id, utcnow()
    adj.movement_id = movement.id
    audit.record(db, user, user.org_id, "inventory.adjustment_approve", "inventory_adjustment", adj.id,
                 location_id=adj.location_id)
    db.commit()
    return adj


@router.post("/adjustments/{adjustment_id}/reject", response_model=AdjustmentOut)
def reject_adjustment(adjustment_id: int, db: Session = Depends(get_db),
                      user: User = Depends(require_permission(Perm.INVENTORY_ADJUST_APPROVE))):
    adj = _pending_adjustment(db, user, adjustment_id)
    adj.status, adj.decided_by, adj.decided_at = AdjustmentStatus.REJECTED, user.id, utcnow()
    audit.record(db, user, user.org_id, "inventory.adjustment_reject", "inventory_adjustment", adj.id,
                 location_id=adj.location_id)
    db.commit()
    return adj
