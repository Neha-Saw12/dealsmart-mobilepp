"""Phase 6: Licensed pharmacy marketplace, medicine catalog, prescription review and cold-chain fulfillment endpoints."""

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.commerce import _tx, current_customer
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import accessible_location_ids, get_current_user, get_scoped_location, mfa_required, require_permission, session_has_mfa
from app.core.permissions import Perm, Role, has_permission
from app.core.security import decode_access_token
from app.models.commerce import Customer, CustomerStatus, Order
from app.models.org import User
from app.models.pharmacy import (
    PharmacyBatch, PharmacyOrder, PharmacyProductRecall, PharmacyStoreLicense,
    Prescription,
)
from app.schemas.pharmacy import (
    MedicineCatalogItemOut, MedicineMetadataCreate, MedicineMetadataOut, PharmacyBatchCreate, PharmacyBatchOut, PharmacyDeliveryFailedIn, PharmacyDeliveryHandoverIn,
    PharmacyOrderCreateIn, PharmacyOrderDispenseIn, PharmacyOrderOut, PharmacyOrderQuoteIn,
    PharmacyProductRecallCreate, PharmacyProductRecallOut, PharmacyStoreLicenseCreate,
    PharmacyStoreLicenseOut, PrescriptionClarificationIn,
    PrescriptionOut, PrescriptionReviewIn, PrescriptionUploadIn,
)
from app.services import pharmacy as svc
from app.services.pharmacy import PharmacyError

router = APIRouter(prefix="/pharmacy", tags=["pharmacy"])
bearer = HTTPBearer(auto_error=False)


def get_current_actor(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> tuple[Customer | None, User | None]:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    try:
        payload = decode_access_token(creds.credentials)
    except Exception:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")

    if payload.get("kind") == "customer":
        c = db.get(Customer, int(payload["sub"]))
        if c is None or c.org_id != payload.get("org") or c.status != CustomerStatus.ACTIVE:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
        if payload.get("ver", 0) != (c.token_version or 0):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
        return c, None
    elif payload.get("kind") is None:
        user = db.get(User, int(payload["sub"]))
        if user is None or not user.is_active or user.org_id != payload.get("org"):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
        if payload.get("ver", 0) != user.token_version:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
        request.state.amr = payload.get("amr") or ["pwd"]
        if mfa_required(user) and not session_has_mfa(request):
            if user.mfa_enabled_at is None:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Two-factor authentication enrollment required",
                                    headers={"X-MFA-Required": "enroll"})
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
        return None, user
    else:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")


def _test_override(header: str | None) -> bool:
    """The X-Test-Pharmacy-Override header bypasses the closed sales gate; honoured only in development / test."""
    return header == "true" and settings.environment in ("development", "test")


def _scoped_pharmacy_order(db: Session, user: User, id: int) -> tuple[PharmacyOrder, Order]:
    """A pharmacy order of the staff member's organization at a location they may access (404 otherwise)."""
    row = db.execute(select(PharmacyOrder, Order).join(Order, Order.id == PharmacyOrder.order_id).where(
        PharmacyOrder.id == id, PharmacyOrder.org_id == user.org_id)).first()
    allowed = accessible_location_ids(db, user)
    if row is None or (allowed is not None and row[1].location_id not in allowed):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pharmacy order not found")
    return row[0], row[1]


def _handle_err(e: Exception):
    if isinstance(e, PharmacyError):
        raise HTTPException(e.status_code, e.detail)
    raise e


# --- 1. Medicine Catalog ---------------------------------------------------------------------------------------------

@router.get("/catalog", response_model=list[MedicineCatalogItemOut])
def browse_catalog(
    org_id: int = Query(1),
    location_id: int | None = Query(None),
    q: str | None = Query(None),
    category_id: int | None = Query(None),
    schedule: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """Browses active pharmacy medicines with live pricing, pack size, schedule and licensed fulfillment checks."""
    try:
        return svc.get_medicine_catalog_items(
            db, org_id=org_id, location_id=location_id, query=q, category_id=category_id, schedule=schedule
        )
    except Exception as e:
        _handle_err(e)


@router.post("/medicines", response_model=MedicineMetadataOut, status_code=status.HTTP_201_CREATED)
def configure_medicine(
    body: MedicineMetadataCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Configures medicine metadata, drug schedule, pack size and storage temperature."""
    try:
        with _tx(db):
            med = svc.create_or_update_medicine(db, user.org_id, user, body.model_dump())
        return med
    except Exception as e:
        _handle_err(e)


# --- 2. Store Licenses ----------------------------------------------------------------------------------------------

@router.post("/licenses", response_model=PharmacyStoreLicenseOut, status_code=status.HTTP_201_CREATED)
def register_license(
    body: PharmacyStoreLicenseCreate,
    user: User = Depends(require_permission(Perm.PHARMACY_MANAGE)),
    db: Session = Depends(get_db),
):
    """Registers and verifies licensed pharmacy fulfillment location (Form 20 / Form 21)."""
    try:
        with _tx(db):
            lic = svc.register_store_license(db, user.org_id, user, body.model_dump())
        return lic
    except Exception as e:
        _handle_err(e)


@router.get("/licenses/{location_id}", response_model=PharmacyStoreLicenseOut)
def get_license(
    location_id: int,
    db: Session = Depends(get_db),
):
    """Inspects verified pharmacy license and registered pharmacist on record for a location."""
    lic = db.scalar(select(PharmacyStoreLicense).where(PharmacyStoreLicense.location_id == location_id))
    if not lic:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No pharmacy license found for this location")
    return lic


# --- 3. Batches & Traceability ---------------------------------------------------------------------------------------

@router.post("/batches", response_model=PharmacyBatchOut, status_code=status.HTTP_201_CREATED)
def receive_medicine_batch(
    body: PharmacyBatchCreate,
    user: User = Depends(require_permission(Perm.INVENTORY_RECEIVE)),
    db: Session = Depends(get_db),
):
    """Receives and validates a medicine batch with expiry and shelf-life protections."""
    try:
        with _tx(db):
            batch = svc.receive_batch(db, user.org_id, user, body.model_dump())
        return batch
    except Exception as e:
        _handle_err(e)


@router.get("/batches", response_model=list[PharmacyBatchOut])
def list_batches(
    location_id: int = Query(...),
    sku_id: int | None = Query(None),
    user: User = Depends(require_permission(Perm.PHARMACY_READ)),
    db: Session = Depends(get_db),
):
    """Lists batches with available quantities and expiry dates for traceability."""
    get_scoped_location(db, user, location_id)
    stmt = select(PharmacyBatch).where(PharmacyBatch.org_id == user.org_id, PharmacyBatch.location_id == location_id)
    if sku_id:
        stmt = stmt.where(PharmacyBatch.sku_id == sku_id)
    stmt = stmt.order_by(PharmacyBatch.expiry_date.asc())
    return db.scalars(stmt).all()


# --- 4. Prescriptions ------------------------------------------------------------------------------------------------

@router.post("/prescriptions/upload", response_model=PrescriptionOut, status_code=status.HTTP_201_CREATED)
def upload_prescription(
    body: PrescriptionUploadIn,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    """Uploads customer prescription with doctor/patient metadata and cryptographic verification."""
    try:
        import base64
        try:
            file_bytes = base64.b64decode(body.document_b64, validate=True)
        except Exception:
            raise HTTPException(422, "Invalid base64 encoding for prescription document")

        meta = body.model_dump(exclude={"document_b64", "filename", "mime_type"})
        with _tx(db):
            p = svc.submit_prescription(
                db, customer, meta, file_bytes, body.filename, body.mime_type
            )
        return p
    except Exception as e:
        _handle_err(e)


@router.get("/prescriptions", response_model=list[PrescriptionOut])
def list_prescriptions(
    status_filter: str | None = Query(None),
    actor: tuple[Customer | None, User | None] = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    """Lists prescriptions: customers see their own; pharmacists see the review queue."""
    customer, user = actor
    if customer:
        stmt = select(Prescription).where(Prescription.customer_id == customer.id)
        if status_filter:
            stmt = stmt.where(Prescription.status == status_filter)
        return db.scalars(stmt.order_by(Prescription.created_at.desc())).all()
    elif user and (has_permission(user.role, Perm.PHARMACY_REVIEW) or user.role == Role.SUPER_ADMIN):
        stmt = select(Prescription).where(Prescription.org_id == user.org_id)
        if status_filter:
            stmt = stmt.where(Prescription.status == status_filter)
        return db.scalars(stmt.order_by(Prescription.created_at.asc())).all()
    else:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions to inspect prescriptions")


@router.get("/prescriptions/{id}", response_model=PrescriptionOut)
def get_prescription(
    id: int,
    actor: tuple[Customer | None, User | None] = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    """Gets prescription details with privacy safeguards."""
    customer, user = actor
    p = db.scalar(select(Prescription).where(Prescription.id == id))
    if not p or (user and p.org_id != user.org_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Prescription not found")
    if customer and p.customer_id != customer.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Access to this prescription is forbidden")
    if user and not has_permission(user.role, Perm.PHARMACY_REVIEW) and user.role != Role.SUPER_ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions to inspect prescription")
    return p


@router.get("/prescriptions/{id}/document")
def download_prescription_document(
    id: int,
    actor: tuple[Customer | None, User | None] = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    """Securely downloads the prescription document with access-control and audit logging."""
    customer, user = actor
    try:
        data, filename, mime_type = svc.get_prescription_document_bytes(
            db, prescription_id=id, customer=customer, user=user
        )
        db.commit()
        return Response(content=data, media_type=mime_type, headers={"Content-Disposition": f'inline; filename="{filename}"'})
    except Exception as e:
        _handle_err(e)


@router.post("/prescriptions/{id}/review", response_model=PrescriptionOut)
def review_prescription_endpoint(
    id: int,
    body: PrescriptionReviewIn,
    user: User = Depends(require_permission(Perm.PHARMACY_REVIEW)),
    db: Session = Depends(get_db),
):
    """Licensed pharmacist reviews prescription: approves, rejects with statutory reason, or requests clarification."""
    try:
        with _tx(db):
            p = svc.review_prescription(
                db,
                pharmacist_user=user,
                prescription_id=id,
                decision=body.decision,
                rejection_reason=body.rejection_reason,
                notes=body.notes,
                validity_days=body.validity_days,
            )
        return p
    except Exception as e:
        _handle_err(e)


@router.post("/prescriptions/{id}/clarify", response_model=PrescriptionOut)
def provide_clarification(
    id: int,
    body: PrescriptionClarificationIn,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    """Allows customer to provide clarification requested by pharmacist."""
    try:
        with _tx(db):
            p = svc.provide_customer_clarification(db, customer, id, body.clarification_response)
        return p
    except Exception as e:
        _handle_err(e)


# --- 5. Gated Pharmacy Orders ----------------------------------------------------------------------------------------

@router.post("/orders/quote")
def quote_order(
    body: PharmacyOrderQuoteIn,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
    x_test_pharmacy_override: str | None = Header(None),
):
    """Server-authoritative pharmacy order quote with license, cold-chain, and prescription checks."""
    try:
        allow_override = _test_override(x_test_pharmacy_override)
        q = svc.quote_pharmacy_order(db, customer, body.model_dump(), allow_test_override=allow_override)
        return q
    except Exception as e:
        _handle_err(e)


@router.post("/orders", response_model=PharmacyOrderOut, status_code=status.HTTP_201_CREATED)
def place_order(
    body: PharmacyOrderCreateIn,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
    x_test_pharmacy_override: str | None = Header(None),
):
    """Places an approved pharmacy order with linked prescription and delivery handover OTP."""
    try:
        allow_override = _test_override(x_test_pharmacy_override)
        with _tx(db):
            order, p_order = svc.place_pharmacy_order(db, customer, body.model_dump(), allow_test_override=allow_override)
        p_order.order_reference = order.reference
        return p_order
    except Exception as e:
        _handle_err(e)


@router.get("/orders/{id}", response_model=PharmacyOrderOut)
def get_order_status(
    id: int,
    actor: tuple[Customer | None, User | None] = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    """Inspects pharmacy fulfillment status, cold-chain log, tamper-seal, and delivery state."""
    customer, user = actor
    if user:
        if not has_permission(user.role, Perm.PHARMACY_READ):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions")
        p_order, order = _scoped_pharmacy_order(db, user, id)
    else:
        row = db.execute(select(PharmacyOrder, Order).join(Order, Order.id == PharmacyOrder.order_id).where(PharmacyOrder.id == id)).first()
        if row is None or row[1].customer_id != customer.id or row[0].org_id != customer.org_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Pharmacy order not found")
        p_order, order = row
    p_order.order_reference = order.reference
    return p_order


@router.post("/orders/{id}/dispense", response_model=PharmacyOrderOut)
def dispense_pharmacy_order(
    id: int,
    body: PharmacyOrderDispenseIn,
    user: User = Depends(require_permission(Perm.PHARMACY_DISPENSE)),
    db: Session = Depends(get_db),
):
    """Pharmacist allocates batches (> 90 days expiry), records tamper-seal, and verifies cold-box temperature."""
    _scoped_pharmacy_order(db, user, id)
    try:
        with _tx(db):
            p_order = svc.dispense_order(db, user, id, body.model_dump())
        return p_order
    except Exception as e:
        _handle_err(e)


@router.post("/orders/{id}/handover", response_model=PharmacyOrderOut)
def handover_delivery(
    id: int,
    body: PharmacyDeliveryHandoverIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Driver verifies delivery OTP and confirms adult recipient (>= 18) handover."""
    try:
        with _tx(db):
            p_order = svc.verify_delivery_handover(db, user, id, body.model_dump())
        return p_order
    except Exception as e:
        _handle_err(e)


@router.post("/orders/{id}/delivery-failed", response_model=PharmacyOrderOut)
def record_failed_delivery_endpoint(
    id: int,
    body: PharmacyDeliveryFailedIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Records failed delivery attempt; triggers custody return to pharmacy and inventory quarantine."""
    try:
        with _tx(db):
            p_order = svc.record_failed_delivery(db, user, id, body.reason)
        return p_order
    except Exception as e:
        _handle_err(e)


# --- 6. Product Recalls ----------------------------------------------------------------------------------------------

@router.post("/recalls", response_model=PharmacyProductRecallOut, status_code=status.HTTP_201_CREATED)
def initiate_recall(
    body: PharmacyProductRecallCreate,
    user: User = Depends(require_permission(Perm.PHARMACY_MANAGE)),
    db: Session = Depends(get_db),
):
    """Initiates product recall: quarantines remaining batch inventory and traces all affected customer orders."""
    try:
        with _tx(db):
            recall = svc.initiate_batch_recall(db, user, body.model_dump())
        return recall
    except Exception as e:
        _handle_err(e)


@router.get("/recalls", response_model=list[PharmacyProductRecallOut])
def list_recalls(
    user: User = Depends(require_permission(Perm.PHARMACY_READ)),
    db: Session = Depends(get_db),
):
    """Lists drug recalls and incident reports for regulatory audits."""
    return db.scalars(select(PharmacyProductRecall).where(PharmacyProductRecall.org_id == user.org_id).order_by(PharmacyProductRecall.created_at.desc())).all()
