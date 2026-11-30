"""Phase 6: Licensed pharmacy marketplace, medicine catalog, prescription review and cold-chain fulfillment service."""
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import secrets
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import Perm, Role, has_permission
from app.models.catalog import Category, Product, Sku
from app.models.commerce import (
    Customer, FulfillmentType, Order, OrderChannel, OrderItem,
    OrderStatus, PaymentMethod, PaymentStatus,
)
from app.models.common import utcnow
from app.models.inventory import InventoryBalance
from app.models.location import Location
from app.models.org import User
from app.models.pharmacy import (
    DrugSchedule, MedicineMetadata, PackagingType, PharmacyBatch,
    PharmacyOrder, PharmacyOrderItemBatch, PharmacyOrderStatus, PharmacyProductRecall,
    PharmacyStoreLicense, Prescription, PrescriptionAuditLog, PrescriptionRejectionReason,
    PrescriptionStatus,
)
from app.services import audit


class PharmacyError(Exception):
    def __init__(self, status_code: int, detail: Any):
        self.status_code = status_code
        self.detail = detail
        super().__init__(str(detail))


# --- Regulatory Sales Gate -------------------------------------------------------------------------------------------

def check_sales_enabled(allow_test_override: bool = False) -> None:
    """Blocks medicine sales until regulatory licenses and operational sign-offs are in place."""
    if not settings.pharmacy_sales_enabled and not allow_test_override:
        raise PharmacyError(
            403,
            "Regulated medicine sales are currently disabled pending state drug authority licensing and operational sign-off."
        )


# --- 1. Medicine Catalog & Metadata ----------------------------------------------------------------------------------

def create_or_update_medicine(db: Session, org_id: int, user: User, data: dict) -> MedicineMetadata:
    """Configures medicine metadata, drug schedule, pack size, and storage requirements."""
    if not has_permission(user.role, Perm.CATALOG_WRITE) and not has_permission(user.role, Perm.PHARMACY_MANAGE):
        raise PharmacyError(403, "Insufficient permissions to manage pharmacy catalog")

    product = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == data["product_id"]))
    if not product:
        raise PharmacyError(404, "Product not found")

    schedule = data.get("drug_schedule", DrugSchedule.SCHEDULE_H)
    if schedule in (DrugSchedule.SCHEDULE_X_PROHIBITED, DrugSchedule.CONTROLLED_SUBSTANCE_PROHIBITED):
        # Statutory block: Schedule X and NDPS narcotics cannot be sold online
        data["is_restricted"] = True
        data["restriction_reason"] = "Schedule X / NDPS controlled substances are strictly prohibited from online sale."

    med = db.scalar(select(MedicineMetadata).where(MedicineMetadata.org_id == org_id, MedicineMetadata.product_id == product.id))
    if not med:
        med = MedicineMetadata(org_id=org_id, **data)
        db.add(med)
    else:
        for k, v in data.items():
            if k not in ("id", "org_id", "product_id"):
                setattr(med, k, v)

    db.flush()
    audit.record(db, user, org_id, "pharmacy.medicine.saved", "medicine_metadata", med.id, data={"product_id": product.id, "generic_name": med.generic_name})
    return med


def get_medicine_catalog_items(
    db: Session,
    org_id: int,
    location_id: int | None = None,
    query: str | None = None,
    category_id: int | None = None,
    schedule: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """Browses active pharmacy products with real-time stock and location license verification."""
    stmt = (
        select(MedicineMetadata, Product, Sku, Category)
        .join(Product, MedicineMetadata.product_id == Product.id)
        .join(Sku, Sku.product_id == Product.id)
        .join(Category, Product.category_id == Category.id)
        .where(
            MedicineMetadata.org_id == org_id,
            func.lower(Product.status) == "active",
            Product.is_visible.is_(True),
            Sku.is_active.is_(True),
        )
    )
    if query:
        q = f"%{query.strip().lower()}%"
        stmt = stmt.where(
            func.lower(MedicineMetadata.generic_name).like(q)
            | func.lower(MedicineMetadata.brand_name).like(q)
            | func.lower(Product.name).like(q)
        )
    if category_id:
        stmt = stmt.where(Product.category_id == category_id)
    if schedule:
        stmt = stmt.where(MedicineMetadata.drug_schedule == schedule)

    stmt = stmt.order_by(Product.name).limit(limit)
    rows = db.execute(stmt).all()

    # Check licensed fulfillment if location provided
    license_ok = False
    has_cold_storage = False
    if location_id:
        store_lic = db.scalar(
            select(PharmacyStoreLicense).where(
                PharmacyStoreLicense.org_id == org_id,
                PharmacyStoreLicense.location_id == location_id,
                PharmacyStoreLicense.is_active.is_(True),
            )
        )
        if store_lic and store_lic.license_valid_to >= utcnow():
            license_ok = True
            has_cold_storage = store_lic.has_cold_chain_storage

    items = []
    for med, prod, sku, cat in rows:
        avail_stock = 0
        if location_id:
            bal = db.scalar(
                select(InventoryBalance).where(
                    InventoryBalance.org_id == org_id,
                    InventoryBalance.location_id == location_id,
                    InventoryBalance.sku_id == sku.id,
                )
            )
            if bal:
                avail_stock = bal.available

        items.append({
            "product_id": prod.id,
            "sku_id": sku.id,
            "product_name": prod.name,
            "sku_code": sku.code,
            "price": Decimal(str(sku.price)),
            "category_id": cat.id,
            "category_name": cat.name,
            "generic_name": med.generic_name,
            "brand_name": med.brand_name,
            "manufacturer": med.manufacturer,
            "dosage_form": med.dosage_form.value,
            "strength": med.strength,
            "pack_size": med.pack_size,
            "units_per_pack": med.units_per_pack,
            "drug_schedule": med.drug_schedule.value,
            "rx_required": med.rx_required,
            "storage_temperature": med.storage_temperature.value,
            "requires_cold_chain": med.requires_cold_chain,
            "is_restricted": med.is_restricted,
            "restriction_reason": med.restriction_reason,
            "max_order_quantity": med.max_order_quantity,
            "is_recalled": med.is_recalled,
            "available_stock": avail_stock,
            "fulfillment_licensed": license_ok and (not med.requires_cold_chain or has_cold_storage),
        })
    return items


# --- 2. Pharmacy Store Licenses --------------------------------------------------------------------------------------

def register_store_license(db: Session, org_id: int, user: User, data: dict) -> PharmacyStoreLicense:
    """Enrolls and validates a licensed pharmacy location (Form 20 / Form 21)."""
    if not has_permission(user.role, Perm.PHARMACY_MANAGE) and user.role != Role.SUPER_ADMIN:
        raise PharmacyError(403, "Insufficient permissions to register pharmacy store license")

    loc = db.scalar(select(Location).where(Location.org_id == org_id, Location.id == data["location_id"]))
    if not loc:
        raise PharmacyError(404, "Fulfillment location not found")

    lic = db.scalar(select(PharmacyStoreLicense).where(PharmacyStoreLicense.org_id == org_id, PharmacyStoreLicense.location_id == loc.id))
    if not lic:
        lic = PharmacyStoreLicense(
            org_id=org_id,
            verified_at=utcnow(),
            verified_by=user.id,
            **data,
        )
        db.add(lic)
    else:
        for k, v in data.items():
            if k not in ("id", "org_id", "location_id"):
                setattr(lic, k, v)
        lic.verified_at = utcnow()
        lic.verified_by = user.id

    db.flush()
    audit.record(db, user, org_id, "pharmacy.license.registered", "pharmacy_store_license", lic.id,
                 data={"location_id": loc.id, "license_20": lic.license_number_20, "pharmacist": lic.registered_pharmacist_name})
    return lic


# --- 3. Pharmacy Batches & Traceability -------------------------------------------------------------------------------

def receive_batch(db: Session, org_id: int, user: User, data: dict) -> PharmacyBatch:
    """Receives and validates a medicine batch with expiry and shelf-life protections."""
    if not has_permission(user.role, Perm.INVENTORY_RECEIVE) and not has_permission(user.role, Perm.PHARMACY_DISPENSE):
        raise PharmacyError(403, "Insufficient permissions to receive medicine batch")

    sku = db.scalar(select(Sku).where(Sku.org_id == org_id, Sku.id == data["sku_id"]))
    if not sku:
        raise PharmacyError(404, "SKU not found")

    exp = data["expiry_date"]
    min_shelf_days = settings.pharmacy_min_shelf_life_days
    if exp < utcnow() + timedelta(days=min_shelf_days):
        raise PharmacyError(422, f"Batch rejected: remaining shelf life is under regulatory minimum of {min_shelf_days} days.")

    batch = db.scalar(select(PharmacyBatch).where(
        PharmacyBatch.org_id == org_id,
        PharmacyBatch.location_id == data["location_id"],
        PharmacyBatch.sku_id == sku.id,
        PharmacyBatch.batch_number == data["batch_number"],
    ))
    if batch:
        batch.received_quantity += data["received_quantity"]
        batch.available_quantity += data["received_quantity"]
        batch.mrp = data["mrp"]
    else:
        batch = PharmacyBatch(
            org_id=org_id,
            available_quantity=data["received_quantity"],
            reserved_quantity=0,
            dispensed_quantity=0,
            **data,
        )
        db.add(batch)

    db.flush()
    audit.record(db, user, org_id, "pharmacy.batch.received", "pharmacy_batch", batch.id,
                 data={"sku_id": sku.id, "batch_number": batch.batch_number, "qty": data["received_quantity"], "expiry": str(exp)})
    return batch


# --- 4. Prescription Review & Pharmacist Oversight ------------------------------------------------------------------

ALLOWED_PRESCRIPTION_MIMES = {
    "application/pdf": b"%PDF",
    "image/jpeg": b"\xff\xd8\xff",
    "image/png": b"\x89PNG\r\n\x1a\n",
}


def submit_prescription(
    db: Session,
    customer: Customer,
    metadata: dict,
    file_bytes: bytes,
    filename: str,
    mime_type: str,
) -> Prescription:
    """Securely uploads and records a customer prescription with cryptographic integrity validation."""
    if not file_bytes or len(file_bytes) > 10_000_000:
        raise PharmacyError(422, "Prescription document must be between 1 byte and 10 MB")

    sniff_mime = None
    for m, magic in ALLOWED_PRESCRIPTION_MIMES.items():
        if file_bytes.startswith(magic):
            sniff_mime = m
            break
    if not sniff_mime:
        raise PharmacyError(422, "Only authentic PDF, JPEG, or PNG prescription documents are accepted")

    doc_hash = hashlib.sha256(file_bytes).hexdigest()
    random_key = f"prescriptions/{utcnow():%Y%m}/{secrets.token_hex(16)}_{Path(filename).stem[:30]}.dat"

    # Store file in restricted media directory
    local_path = Path("var") / random_key
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_bytes(file_bytes)

    now = utcnow()
    rx_date = metadata["prescription_date"]
    if rx_date > now + timedelta(days=1):
        raise PharmacyError(422, "Prescription date cannot be in the future")

    # Regulatory validity: prescriptions expire after 90 days unless shorter
    valid_until = rx_date + timedelta(days=settings.pharmacy_prescription_validity_days)
    if valid_until < now:
        raise PharmacyError(422, "Prescription has already expired (> 90 days old). Please upload a current prescription.")

    retention_until = now + timedelta(days=settings.pharmacy_records_retention_years * 365)
    ref = f"RX-{now:%Y%m%d}-{secrets.randbelow(1_000_000):06d}"

    prescription = Prescription(
        org_id=customer.org_id,
        customer_id=customer.id,
        reference=ref,
        patient_name=metadata["patient_name"].strip(),
        patient_age=metadata.get("patient_age"),
        patient_gender=metadata.get("patient_gender"),
        doctor_name=metadata["doctor_name"].strip(),
        doctor_reg_number=metadata["doctor_reg_number"].strip(),
        clinic_hospital_name=metadata.get("clinic_hospital_name"),
        prescription_date=rx_date,
        valid_until=valid_until,
        document_storage_key=random_key,
        document_filename=filename,
        document_hash=doc_hash,
        document_mime_type=sniff_mime,
        status=PrescriptionStatus.SUBMITTED,
        data_retention_until=retention_until,
    )
    db.add(prescription)
    db.flush()

    # Append audit trail
    log = PrescriptionAuditLog(
        prescription_id=prescription.id,
        actor_type="customer",
        actor_id=customer.id,
        actor_name=customer.full_name,
        action="uploaded",
        from_status=None,
        to_status=PrescriptionStatus.SUBMITTED.value,
        notes="Customer uploaded prescription document",
    )
    db.add(log)
    db.flush()
    return prescription


def get_prescription_document_bytes(
    db: Session,
    prescription_id: int,
    customer: Customer | None = None,
    user: User | None = None,
) -> tuple[bytes, str, str]:
    """Retrieves prescription document with strict privacy access checks and audit logging."""
    p = db.scalar(select(Prescription).where(Prescription.id == prescription_id))
    if not p or (user and p.org_id != user.org_id):
        raise PharmacyError(404, "Prescription not found")

    # Privacy check: Only the owning customer or authorized pharmacy staff of the same organization can access
    is_owner = customer and customer.id == p.customer_id
    is_staff = user and (has_permission(user.role, Perm.PHARMACY_REVIEW) or user.role == Role.SUPER_ADMIN)
    if not is_owner and not is_staff:
        raise PharmacyError(403, "Access to this prescription document is restricted by law")

    path = Path("var") / p.document_storage_key
    if not path.is_file():
        raise PharmacyError(404, "Prescription document file not found in secure storage")

    # Record view audit log
    actor_type = "customer" if is_owner else "pharmacist"
    actor_id = customer.id if is_owner else user.id
    actor_name = customer.full_name if is_owner else user.full_name
    db.add(PrescriptionAuditLog(
        prescription_id=p.id,
        actor_type=actor_type,
        actor_id=actor_id,
        actor_name=actor_name,
        action="viewed",
        from_status=p.status.value,
        to_status=p.status.value,
        notes="Prescription document viewed",
    ))
    db.flush()
    return path.read_bytes(), p.document_filename, p.document_mime_type


def review_prescription(
    db: Session,
    pharmacist_user: User,
    prescription_id: int,
    decision: str,
    rejection_reason: PrescriptionRejectionReason | None = None,
    notes: str | None = None,
    validity_days: int = 90,
) -> Prescription:
    """Licensed pharmacist review workflow. AI is NEVER the final prescription approval authority."""
    if not has_permission(pharmacist_user.role, Perm.PHARMACY_REVIEW) and pharmacist_user.role != Role.SUPER_ADMIN:
        raise PharmacyError(403, "Only a verified licensed pharmacist can review and approve prescriptions")

    p = db.scalar(select(Prescription).where(
        Prescription.id == prescription_id, Prescription.org_id == pharmacist_user.org_id).with_for_update())
    if not p:
        raise PharmacyError(404, "Prescription not found")

    if p.status in (PrescriptionStatus.EXPIRED, PrescriptionStatus.CANCELLED):
        raise PharmacyError(409, f"Cannot review prescription in {p.status.value} status")

    from_st = p.status.value
    now = utcnow()
    if decision == "approve":
        p.status = PrescriptionStatus.APPROVED
        p.reviewed_by_pharmacist_id = pharmacist_user.id
        p.reviewed_at = now
        p.pharmacist_notes = notes
        p.rejection_reason = None
        p.rejection_notes = None
        p.valid_until = now + timedelta(days=validity_days)
        action_name = "approved"
    elif decision == "reject":
        if not rejection_reason:
            raise PharmacyError(422, "A statutory rejection reason must be specified")
        p.status = PrescriptionStatus.REJECTED
        p.reviewed_by_pharmacist_id = pharmacist_user.id
        p.reviewed_at = now
        p.rejection_reason = rejection_reason
        p.rejection_notes = notes
        p.pharmacist_notes = notes
        action_name = "rejected"
    elif decision == "request_clarification":
        if not notes or len(notes.strip()) < 5:
            raise PharmacyError(422, "Clarification details must be explained to the customer")
        p.status = PrescriptionStatus.CLARIFICATION_REQUESTED
        p.clarification_requested_notes = notes
        p.reviewed_by_pharmacist_id = pharmacist_user.id
        p.reviewed_at = now
        action_name = "clarification_requested"
    else:
        raise PharmacyError(422, f"Unknown decision: {decision}")

    db.add(PrescriptionAuditLog(
        prescription_id=p.id,
        actor_type="pharmacist",
        actor_id=pharmacist_user.id,
        actor_name=pharmacist_user.full_name,
        action=action_name,
        from_status=from_st,
        to_status=p.status.value,
        notes=notes,
    ))
    db.flush()
    return p


def provide_customer_clarification(
    db: Session,
    customer: Customer,
    prescription_id: int,
    response_text: str,
) -> Prescription:
    """Allows customer to provide clarification requested by pharmacist and resubmits for review."""
    p = db.scalar(select(Prescription).where(Prescription.id == prescription_id, Prescription.customer_id == customer.id).with_for_update())
    if not p:
        raise PharmacyError(404, "Prescription not found")

    if p.status != PrescriptionStatus.CLARIFICATION_REQUESTED:
        raise PharmacyError(409, "Prescription is not awaiting customer clarification")

    from_st = p.status.value
    p.customer_clarification_response = response_text.strip()
    p.status = PrescriptionStatus.SUBMITTED

    db.add(PrescriptionAuditLog(
        prescription_id=p.id,
        actor_type="customer",
        actor_id=customer.id,
        actor_name=customer.full_name,
        action="clarification_provided",
        from_status=from_st,
        to_status=PrescriptionStatus.SUBMITTED.value,
        notes=response_text.strip(),
    ))
    db.flush()
    return p


# --- 5. Regulated Pharmacy Order Checkout & Gating -------------------------------------------------------------------

def quote_pharmacy_order(
    db: Session,
    customer: Customer,
    data: dict,
    allow_test_override: bool = False,
) -> dict:
    """Server-authoritative checkout quote with prescription validation and cold-chain compliance checks."""
    check_sales_enabled(allow_test_override=allow_test_override)

    loc = db.scalar(select(Location).where(Location.org_id == customer.org_id, Location.id == data["location_id"]))
    if not loc:
        raise PharmacyError(404, "Fulfillment store not found")

    # Licensed facility check
    store_lic = db.scalar(
        select(PharmacyStoreLicense).where(
            PharmacyStoreLicense.org_id == customer.org_id,
            PharmacyStoreLicense.location_id == loc.id,
            PharmacyStoreLicense.is_active.is_(True),
        )
    )
    if not store_lic or store_lic.license_valid_to < utcnow():
        raise PharmacyError(422, "The selected store is not a licensed pharmacy fulfillment location")

    items = data["items"]
    if not items:
        raise PharmacyError(422, "Cart is empty")

    sku_ids = [i["sku_id"] for i in items]
    skus = {s.id: s for s in db.scalars(select(Sku).where(Sku.org_id == customer.org_id, Sku.id.in_(sku_ids))).all()}
    prods = {p.id: p for p in db.scalars(select(Product).where(Product.org_id == customer.org_id, Product.id.in_([s.product_id for s in skus.values()]))).all()}
    meds = {m.product_id: m for m in db.scalars(select(MedicineMetadata).where(MedicineMetadata.org_id == customer.org_id, MedicineMetadata.product_id.in_(prods.keys()))).all()}

    lines = []
    subtotal = Decimal("0.00")
    tax_total = Decimal("0.00")
    rx_required_found = False
    cold_chain_required = False

    for item in items:
        sku = skus.get(item["sku_id"])
        if not sku or not sku.is_active:
            raise PharmacyError(422, f"SKU {item['sku_id']} is unavailable")
        prod = prods.get(sku.product_id)
        med = meds.get(sku.product_id)

        # Restricted product / Schedule X check
        if med and med.is_restricted:
            raise PharmacyError(400, f"Cannot order restricted medicine {prod.name}: {med.restriction_reason}")
        if med and med.is_recalled:
            raise PharmacyError(400, f"Cannot order medicine {prod.name}: Product has an active regulatory recall.")

        # Hoarding / Max order quantity check
        max_qty = med.max_order_quantity if med else 5
        if item["quantity"] > max_qty:
            raise PharmacyError(400, f"Order quantity for {prod.name} exceeds regulatory maximum limit of {max_qty} packs.")

        if med and med.rx_required:
            rx_required_found = True
        if med and med.requires_cold_chain:
            cold_chain_required = True

        gross = Decimal(str(sku.price)) * item["quantity"]
        rate = Decimal(str(prod.tax_rate_pct)) / Decimal("100")
        tax = gross * rate
        tot = gross + tax
        subtotal += gross
        tax_total += tax

        lines.append({
            "sku_id": sku.id,
            "sku_code": sku.code,
            "product_name": prod.name,
            "quantity": item["quantity"],
            "unit_price": Decimal(str(sku.price)),
            "tax_rate_pct": Decimal(str(prod.tax_rate_pct)),
            "line_subtotal": gross,
            "line_tax": tax,
            "line_total": tot,
            "rx_required": med.rx_required if med else False,
            "requires_cold_chain": med.requires_cold_chain if med else False,
        })

    # Validate cold-chain fulfillment ability
    if cold_chain_required and not store_lic.has_cold_chain_storage:
        raise PharmacyError(422, "This pharmacy store does not have certified cold-chain refrigeration facilities for biologics.")

    # Validate prescription if required
    presc = None
    if rx_required_found:
        presc_id = data.get("prescription_id")
        if not presc_id:
            raise PharmacyError(422, "PRESCRIPTION_REQUIRED: Regulated medicines require a linked pharmacist-approved prescription")
        presc = db.scalar(
            select(Prescription).where(
                Prescription.id == presc_id,
                Prescription.customer_id == customer.id,
            )
        )
        if not presc:
            raise PharmacyError(404, "Linked prescription not found")
        if presc.status != PrescriptionStatus.APPROVED:
            raise PharmacyError(422, f"Prescription cannot be used: Current status is {presc.status.value}. An approved prescription is required.")
        if presc.valid_until < utcnow():
            raise PharmacyError(422, "Linked prescription has expired. Please upload a fresh prescription.")

    fee = Decimal("40.00") if data.get("fulfillment_type") == "delivery" else Decimal("0.00")
    grand_total = subtotal + tax_total + fee

    exp = int(time.time()) + 1800
    quote_payload = {
        "loc": loc.id,
        "f": data.get("fulfillment_type", "delivery"),
        "m": data.get("payment_method", "online"),
        "rx": presc.id if presc else None,
        "tot": str(grand_total),
        "exp": exp,
    }
    sig = hashlib.sha256(f"{customer.id}:{json.dumps(quote_payload, sort_keys=True)}:{settings.jwt_secret}".encode()).hexdigest()
    token = f"{exp}.{sig}"

    return {
        "location_id": loc.id,
        "store_name": loc.name,
        "pharmacist_on_record": store_lic.registered_pharmacist_name,
        "drug_license_20": store_lic.license_number_20,
        "lines": lines,
        "subtotal": subtotal,
        "tax_total": tax_total,
        "delivery_fee": fee,
        "grand_total": grand_total,
        "rx_required": rx_required_found,
        "prescription_id": presc.id if presc else None,
        "requires_cold_chain": cold_chain_required,
        "checkout_token": token,
        "expires_at": exp,
    }


def place_pharmacy_order(
    db: Session,
    customer: Customer,
    data: dict,
    allow_test_override: bool = False,
) -> tuple[Order, PharmacyOrder]:
    """Places a gated pharmacy order with linked prescription and delivery handover controls."""
    q = quote_pharmacy_order(db, customer, data, allow_test_override=allow_test_override)
    key = data["idempotency_key"]

    prior_order = db.scalar(select(Order).where(Order.org_id == customer.org_id, Order.idempotency_key == key))
    if prior_order:
        pharm_order = db.scalar(select(PharmacyOrder).where(PharmacyOrder.order_id == prior_order.id))
        return prior_order, pharm_order

    now = utcnow()
    ref = f"PHARM-{now:%Y%m%d}-{secrets.randbelow(1_000_000):06d}"
    handover_otp = f"{secrets.randbelow(900_000) + 100_000}"

    order = Order(
        org_id=customer.org_id,
        customer_id=customer.id,
        reference=ref,
        channel=OrderChannel.ONLINE,
        location_id=q["location_id"],
        fulfillment_type=FulfillmentType(q["lines"][0] and data.get("fulfillment_type", "delivery")),
        delivery_address={"address_id": data.get("address_id")} if data.get("address_id") else None,
        subtotal=q["subtotal"],
        tax_total=q["tax_total"],
        discount_total=Decimal("0.00"),
        delivery_fee=q["delivery_fee"],
        grand_total=q["grand_total"],
        currency="INR",
        prices_include_tax=False,
        payment_method=PaymentMethod(data.get("payment_method", "online")),
        payment_status=PaymentStatus.PAID if data.get("payment_method") == "online" else PaymentStatus.PENDING,
        status=OrderStatus.PLACED,
        idempotency_key=key,
        customer_note=data.get("customer_note"),
        items=[
            OrderItem(
                sku_id=ln["sku_id"],
                sku_code=ln["sku_code"],
                product_name=ln["product_name"],
                quantity=ln["quantity"],
                unit_price=ln["unit_price"],
                tax_rate_pct=ln["tax_rate_pct"],
                line_subtotal=ln["line_subtotal"],
                line_tax=ln["line_tax"],
                line_total=ln["line_total"],
            )
            for ln in q["lines"]
        ],
    )
    db.add(order)
    db.flush()

    pharm_order = PharmacyOrder(
        org_id=customer.org_id,
        order_id=order.id,
        prescription_id=q["prescription_id"],
        requires_cold_chain=q["requires_cold_chain"],
        requires_adult_handover=True,
        handover_otp=handover_otp,
        status=PharmacyOrderStatus.APPROVED_FOR_DISPENSING if q["prescription_id"] else PharmacyOrderStatus.PENDING_PRESCRIPTION_APPROVAL,
    )
    db.add(pharm_order)
    db.flush()
    return order, pharm_order


# --- 6. Dispensing, Packaging, and Delivery Handover -----------------------------------------------------------------

def dispense_order(
    db: Session,
    pharmacist_user: User,
    pharmacy_order_id: int,
    data: dict,
) -> PharmacyOrder:
    """Pharmacist dispensing verification: records batch allocation, tamper-seal, and temperature logger."""
    if not has_permission(pharmacist_user.role, Perm.PHARMACY_DISPENSE) and pharmacist_user.role != Role.SUPER_ADMIN:
        raise PharmacyError(403, "Only an authorized licensed pharmacist can dispense and sign off medicine orders")

    p_order = db.scalar(select(PharmacyOrder).where(
        PharmacyOrder.id == pharmacy_order_id, PharmacyOrder.org_id == pharmacist_user.org_id).with_for_update())
    if not p_order:
        raise PharmacyError(404, "Pharmacy order not found")
    # the row lock above serializes concurrent attempts; only an order approved for dispensing can be dispensed (once)
    if p_order.status != PharmacyOrderStatus.APPROVED_FOR_DISPENSING:
        raise PharmacyError(409, f"Pharmacy order is {p_order.status.value}; only an order approved for dispensing can be dispensed")

    order = db.scalar(select(Order).where(Order.id == p_order.order_id))
    items = {i.id: i for i in db.scalars(select(OrderItem).where(OrderItem.order_id == order.id))}
    allocated: dict[int, int] = {}
    for alloc in data["batch_allocations"]:
        if alloc["order_item_id"] not in items:
            raise PharmacyError(422, f"Order item {alloc['order_item_id']} does not belong to this order")
        allocated[alloc["order_item_id"]] = allocated.get(alloc["order_item_id"], 0) + alloc["quantity"]
    short = [i for i in items.values() if allocated.get(i.id, 0) != i.quantity]
    if short:
        raise PharmacyError(422, "Every order line must be allocated to batches for exactly its ordered quantity")

    # Cold chain packaging validation
    if p_order.requires_cold_chain:
        temp = data.get("cold_chain_pack_temp_c")
        if temp is None:
            raise PharmacyError(422, "Cold chain packing temperature must be logged before dispatch")
        if temp < Decimal(str(settings.pharmacy_cold_chain_min_c)) or temp > Decimal(str(settings.pharmacy_cold_chain_max_c)):
            raise PharmacyError(
                422,
                f"Cold chain excursion alert: pack temperature ({temp}°C) is outside the mandatory 2°C - 8°C range."
            )
        p_order.cold_chain_pack_temp_c = temp
        p_order.cold_chain_logger_id = data.get("cold_chain_logger_id")

    # Allocate batches & check expiry
    min_shelf_days = settings.pharmacy_min_shelf_life_days
    cutoff = utcnow() + timedelta(days=min_shelf_days)

    for alloc in data["batch_allocations"]:
        batch = db.scalar(select(PharmacyBatch).where(PharmacyBatch.id == alloc["batch_id"]).with_for_update())
        if not batch or batch.org_id != p_order.org_id:
            raise PharmacyError(404, f"Batch {alloc['batch_id']} not found")
        if batch.location_id != order.location_id or batch.sku_id != items[alloc["order_item_id"]].sku_id:
            raise PharmacyError(422, f"Batch {batch.batch_number} is not stock of this order line's product at the dispensing store")
        if batch.is_quarantined:
            raise PharmacyError(400, f"Cannot dispense quarantined batch {batch.batch_number}: {batch.quarantine_reason}")
        if batch.expiry_date < cutoff:
            raise PharmacyError(400, f"Cannot dispense batch {batch.batch_number}: Expiry date is within the {min_shelf_days}-day limit.")
        if batch.available_quantity < alloc["quantity"]:
            raise PharmacyError(400, f"Insufficient stock in batch {batch.batch_number} (requested {alloc['quantity']}, available {batch.available_quantity})")

        batch.available_quantity -= alloc["quantity"]
        batch.dispensed_quantity += alloc["quantity"]

        item_batch = PharmacyOrderItemBatch(
            pharmacy_order_id=p_order.id,
            order_item_id=alloc["order_item_id"],
            batch_id=batch.id,
            sku_id=batch.sku_id,
            batch_number=batch.batch_number,
            manufacturing_date=batch.manufacturing_date,
            expiry_date=batch.expiry_date,
            quantity=alloc["quantity"],
        )
        db.add(item_batch)

    p_order.dispensing_pharmacist_id = pharmacist_user.id
    p_order.dispensed_at = utcnow()
    p_order.tamper_seal_number = data["tamper_seal_number"]
    p_order.packaging_type = PackagingType(data.get("packaging_type", PackagingType.STANDARD_TAMPER_EVIDENT))
    p_order.status = PharmacyOrderStatus.DISPENSED_AND_PACKED

    order.status = OrderStatus.PACKED
    db.flush()
    audit.record(db, pharmacist_user, p_order.org_id, "pharmacy.order.dispensed", "pharmacy_order", p_order.id,
                 data={"seal": p_order.tamper_seal_number, "order_id": order.id, "cold_chain": p_order.requires_cold_chain})
    return p_order


def verify_delivery_handover(
    db: Session,
    driver_user: User,
    pharmacy_order_id: int,
    data: dict,
) -> PharmacyOrder:
    """Verifies authorized recipient identity (adult 18+) and OTP handover at customer doorstep."""
    p_order = db.scalar(select(PharmacyOrder).where(PharmacyOrder.id == pharmacy_order_id).with_for_update())
    if not p_order:
        raise PharmacyError(404, "Pharmacy order not found")

    if p_order.status != PharmacyOrderStatus.DISPENSED_AND_PACKED and p_order.status != PharmacyOrderStatus.OUT_FOR_DELIVERY:
        raise PharmacyError(409, f"Order is not out for delivery (status: {p_order.status.value})")

    # OTP verification
    if data["handover_otp"].strip() != p_order.handover_otp:
        raise PharmacyError(403, "Invalid delivery handover OTP")

    # Adult verification mandate
    if data["recipient_age"] < 18:
        raise PharmacyError(422, "Regulated medicines cannot be handed over to a minor (< 18 years)")

    p_order.handover_recipient_name = data["recipient_name"].strip()
    p_order.handover_recipient_age = data["recipient_age"]
    p_order.handover_verified_at = utcnow()
    p_order.handover_verified_by_driver_id = driver_user.id
    p_order.status = PharmacyOrderStatus.DELIVERED

    order = db.scalar(select(Order).where(Order.id == p_order.order_id))
    order.status = OrderStatus.DELIVERED
    db.flush()
    audit.record(db, driver_user, p_order.org_id, "pharmacy.delivery.handover", "pharmacy_order", p_order.id,
                 data={"recipient": p_order.handover_recipient_name, "age": p_order.handover_recipient_age})
    return p_order


def record_failed_delivery(
    db: Session,
    driver_user: User,
    pharmacy_order_id: int,
    reason: str,
) -> PharmacyOrder:
    """Failed delivery custody return: medicines are returned to pharmacy and quarantined (never left with neighbor)."""
    p_order = db.scalar(select(PharmacyOrder).where(PharmacyOrder.id == pharmacy_order_id).with_for_update())
    if not p_order:
        raise PharmacyError(404, "Pharmacy order not found")

    p_order.failed_delivery_reason = reason.strip()
    p_order.returned_to_pharmacy_at = utcnow()
    p_order.status = PharmacyOrderStatus.DELIVERY_FAILED_RETURNED_TO_PHARMACY

    order = db.scalar(select(Order).where(Order.id == p_order.order_id))
    order.status = OrderStatus.EXCEPTION

    db.flush()
    audit.record(db, driver_user, p_order.org_id, "pharmacy.delivery.failed", "pharmacy_order", p_order.id,
                 data={"reason": reason.strip(), "order_id": order.id})
    return p_order


# --- 7. Product Recalls & Batch Tracing -------------------------------------------------------------------------------

def initiate_batch_recall(
    db: Session,
    user: User,
    data: dict,
) -> PharmacyProductRecall:
    """Freezes recalled medicine batch inventory and identifies all customer orders that received it."""
    if not has_permission(user.role, Perm.PHARMACY_MANAGE) and user.role != Role.SUPER_ADMIN:
        raise PharmacyError(403, "Insufficient permissions to initiate product recall")

    sku = db.scalar(select(Sku).where(Sku.org_id == user.org_id, Sku.id == data["sku_id"]))
    if not sku:
        raise PharmacyError(404, "SKU not found")

    batch_id = data.get("batch_id")
    quarantined_units = 0

    if batch_id:
        batch = db.scalar(select(PharmacyBatch).where(PharmacyBatch.org_id == user.org_id, PharmacyBatch.id == batch_id).with_for_update())
        if batch:
            quarantined_units = batch.available_quantity
            batch.is_quarantined = True
            batch.quarantine_reason = f"Recall {data['recall_reference']}: {data['reason']}"
            batch.available_quantity = 0

    # Flag medicine metadata as recalled
    med = db.scalar(select(MedicineMetadata).where(MedicineMetadata.org_id == user.org_id, MedicineMetadata.product_id == sku.product_id))
    if med:
        med.is_recalled = True
        med.recall_reason = data["reason"]
        med.recall_initiated_at = utcnow()

    # Trace affected orders
    affected_orders = set()
    if batch_id:
        item_batches = db.scalars(select(PharmacyOrderItemBatch).where(PharmacyOrderItemBatch.batch_id == batch_id)).all()
        for ib in item_batches:
            pharm_order = db.scalar(select(PharmacyOrder).where(PharmacyOrder.id == ib.pharmacy_order_id))
            if pharm_order:
                affected_orders.add(pharm_order.order_id)

    recall = PharmacyProductRecall(
        org_id=user.org_id,
        recall_reference=data["recall_reference"].strip(),
        batch_id=batch_id,
        sku_id=sku.id,
        product_id=sku.product_id,
        initiated_by=data["initiated_by"].strip(),
        reason=data["reason"].strip(),
        action_type=data.get("action_type", "quarantine_and_stop_sale"),
        affected_orders_count=len(affected_orders),
        quarantined_units=quarantined_units,
        status="stock_quarantined",
        created_by_user_id=user.id,
    )
    db.add(recall)
    db.flush()
    audit.record(db, user, user.org_id, "pharmacy.recall.initiated", "pharmacy_product_recall", recall.id,
                 data={"ref": recall.recall_reference, "affected_orders": len(affected_orders), "quarantined": quarantined_units})
    return recall
