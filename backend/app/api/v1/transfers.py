from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_scoped_location, require_idempotency_key, require_permission
from app.core.permissions import Perm
from app.models import GoodsReceipt, Shipment, ShipmentStatus, Sku, StockTransfer, TransferStatus, User
from app.schemas import (
    DiscrepancyOut, DispatchIn, ManifestLine, ManifestOut, OptionalReasonIn, ReasonIn, ReceiptIn,
    ReceiptOut, ShipmentOut, ShipmentStatusIn, TransferApprove, TransferCreate, TransferDestinationOut, TransferOut,
)
from app.services import transfers as svc

router = APIRouter(tags=["transfers"])


@contextmanager
def _tx(db: Session):
    """Commit on success; roll back and map domain errors to HTTP on failure."""
    try:
        yield
        db.commit()
    except svc.TransferError as e:
        db.rollback()
        raise HTTPException(e.status_code, e.detail)
    except Exception:
        db.rollback()
        raise


@router.post("/transfers", response_model=TransferOut, status_code=201)
def create_transfer(body: TransferCreate, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.TRANSFERS_REQUEST))):
    with _tx(db):
        t = svc.create(db, user, body.source_location_id, body.destination_location_id,
                       [(i.sku_id, i.quantity) for i in body.items], body.notes, body.submit)
    return t


@router.get("/transfers", response_model=list[TransferOut])
def list_transfers(
    status: TransferStatus | None = None, location_id: int | None = None,
    limit: int = Query(50, le=200), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.TRANSFERS_READ)),
):
    stmt = svc.visible_transfers_stmt(db, user)
    if status is not None:
        stmt = stmt.where(StockTransfer.status == status)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where((StockTransfer.source_location_id == location_id)
                          | (StockTransfer.destination_location_id == location_id))
    return db.scalars(stmt.order_by(StockTransfer.id.desc()).limit(limit).offset(offset)).all()


@router.get("/transfers/destinations", response_model=list[TransferDestinationOut])
def transfer_destinations(source_location_id: int, db: Session = Depends(get_db),
                          user: User = Depends(require_permission(Perm.TRANSFERS_REQUEST))):
    """Where a transfer from `source_location_id` (which the caller must be able to access) can be sent."""
    with _tx(db):
        out = svc.destinations(db, user, source_location_id)
    return out


@router.get("/transfers/{transfer_id}", response_model=TransferOut)
def get_transfer(transfer_id: int, db: Session = Depends(get_db),
                 user: User = Depends(require_permission(Perm.TRANSFERS_READ))):
    with _tx(db):
        t = svc.get_visible(db, user, transfer_id)
    return t


@router.post("/transfers/{transfer_id}/submit", response_model=TransferOut)
def submit_transfer(transfer_id: int, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.TRANSFERS_REQUEST))):
    with _tx(db):
        t = svc.submit(db, user, transfer_id)
    return t


@router.post("/transfers/{transfer_id}/approve")
def approve_transfer(transfer_id: int, body: TransferApprove, db: Session = Depends(get_db),
                     user: User = Depends(require_permission(Perm.TRANSFERS_APPROVE))):
    approved = {i.sku_id: i.quantity for i in body.items} if body.items else None
    with _tx(db):
        t, check = svc.approve(db, user, transfer_id, approved, body.capacity_override_reason)
    return {"transfer": TransferOut.model_validate(t), "capacity": svc.capacity_dict(check)}


@router.post("/transfers/{transfer_id}/reject", response_model=TransferOut)
def reject_transfer(transfer_id: int, body: ReasonIn, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.TRANSFERS_APPROVE))):
    with _tx(db):
        t = svc.reject(db, user, transfer_id, body.reason)
    return t


@router.post("/transfers/{transfer_id}/cancel", response_model=TransferOut)
def cancel_transfer(transfer_id: int, body: ReasonIn, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.TRANSFERS_READ))):
    with _tx(db):
        t = svc.cancel(db, user, transfer_id, body.reason)
    return t


@router.post("/transfers/{transfer_id}/ready", response_model=TransferOut)
def mark_ready(transfer_id: int, db: Session = Depends(get_db),
               user: User = Depends(require_permission(Perm.TRANSFERS_DISPATCH))):
    with _tx(db):
        t = svc.mark_ready(db, user, transfer_id)
    return t


@router.post("/transfers/{transfer_id}/dispatch", response_model=ShipmentOut, status_code=201)
def dispatch_transfer(transfer_id: int, body: DispatchIn, response: Response, db: Session = Depends(get_db),
                      key: str = Depends(require_idempotency_key),
                      user: User = Depends(require_permission(Perm.TRANSFERS_DISPATCH))):
    quantities = {i.sku_id: i.quantity for i in body.items} if body.items else None
    with _tx(db):
        shipment, replayed = svc.dispatch(db, user, transfer_id, key, quantities, body.assigned_driver_id)
    if replayed:
        response.status_code = 200
    return shipment


@router.get("/transfers/{transfer_id}/discrepancies", response_model=DiscrepancyOut)
def transfer_discrepancies(transfer_id: int, db: Session = Depends(get_db),
                           user: User = Depends(require_permission(Perm.TRANSFERS_READ))):
    with _tx(db):
        t = svc.get_visible(db, user, transfer_id)
        out = DiscrepancyOut(transfer_id=t.id, status=t.status, items=t.items,
                             ledger=svc.ledger_summary(db, t), ledger_problems=svc.check_ledger_consistency(db, t))
    return out


@router.post("/transfers/{transfer_id}/reconcile", response_model=TransferOut)
def reconcile_transfer(transfer_id: int, body: OptionalReasonIn, db: Session = Depends(get_db),
                       user: User = Depends(require_permission(Perm.TRANSFERS_RECONCILE))):
    with _tx(db):
        t = svc.reconcile(db, user, transfer_id, body.reason)
    return t


@router.get("/shipments", response_model=list[ShipmentOut])
def list_shipments(
    status: ShipmentStatus | None = None, transfer_id: int | None = None,
    limit: int = Query(50, le=200), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.TRANSFERS_READ)),
):
    stmt = svc.visible_shipments_stmt(db, user)
    if status is not None:
        stmt = stmt.where(Shipment.status == status)
    if transfer_id is not None:
        stmt = stmt.where(Shipment.transfer_id == transfer_id)
    return db.scalars(stmt.order_by(Shipment.id.desc()).limit(limit).offset(offset)).all()


@router.get("/shipments/{shipment_id}", response_model=ManifestOut)
def shipment_manifest(shipment_id: int, db: Session = Depends(get_db),
                      user: User = Depends(require_permission(Perm.TRANSFERS_READ))):
    with _tx(db):
        s = svc.get_shipment(db, user, shipment_id)
        t = svc.get_visible(db, user, s.transfer_id)
        skus = {k.id: k for k in db.scalars(select(Sku).where(Sku.id.in_([i.sku_id for i in t.items])))}
        out = ManifestOut(
            shipment=ShipmentOut.model_validate(s), transfer_id=t.id, transfer_status=t.status,
            source_location_id=t.source_location_id, destination_location_id=t.destination_location_id,
            lines=[ManifestLine(sku_id=i.sku_id, sku_code=skus[i.sku_id].code, barcode=skus[i.sku_id].barcode,
                                dispatched_quantity=i.dispatched_quantity, received_quantity=i.received_quantity,
                                damaged_quantity=i.damaged_quantity, missing_quantity=i.missing_quantity,
                                outstanding_quantity=i.outstanding_quantity)
                   for i in t.items if i.dispatched_quantity])
    return out


@router.patch("/shipments/{shipment_id}/status", response_model=ShipmentOut)
def update_shipment_status(shipment_id: int, body: ShipmentStatusIn, db: Session = Depends(get_db),
                           user: User = Depends(require_permission(Perm.SHIPMENTS_UPDATE))):
    with _tx(db):
        s = svc.update_shipment_status(db, user, shipment_id, body.status)
    return s


@router.post("/shipments/{shipment_id}/receipts", response_model=ReceiptOut, status_code=201)
def receive_shipment(shipment_id: int, body: ReceiptIn, response: Response, db: Session = Depends(get_db),
                     key: str = Depends(require_idempotency_key),
                     user: User = Depends(require_permission(Perm.TRANSFERS_RECEIVE))):
    lines = [ln.model_dump() for ln in body.lines]
    with _tx(db):
        receipt, replayed = svc.receive(db, user, shipment_id, key, lines, body.notes)
    if replayed:
        response.status_code = 200
    return receipt


@router.get("/shipments/{shipment_id}/receipts", response_model=list[ReceiptOut])
def list_receipts(shipment_id: int, db: Session = Depends(get_db),
                  user: User = Depends(require_permission(Perm.TRANSFERS_READ))):
    with _tx(db):
        s = svc.get_shipment(db, user, shipment_id)
        receipts = db.scalars(select(GoodsReceipt).where(GoodsReceipt.shipment_id == s.id)
                              .order_by(GoodsReceipt.id)).all()
    return receipts
