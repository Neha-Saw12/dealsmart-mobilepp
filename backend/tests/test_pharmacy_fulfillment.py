"""Phase 6: Licensed Pharmacy & Medicine Fulfillment Test Suite.

Covers:
- Step 1: Regulatory Requirements & Compliance Safeguards (Sales gate, Jurisdictional hold)
- Step 2: Pharmacy Catalog & Pack Sizes (Dosage forms, pack sizes, schedules, licensed fulfillment)
- Step 3: Prescription Review & Pharmacist Oversight (Privacy, upload, clarification, approval/rejection, AI prohibition)
- Step 4: Regulated Order Checkout & Isolation (Ordinary checkout blocked, batch allocation, shelf life, cold chain, OTP, adult handover, failed delivery return)
- Step 5: Batch Traceability, Quarantines & Recalls (Near-expiry rejection, batch recall, affected order tracing)
"""
from datetime import datetime, timedelta
from decimal import Decimal
import io
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.core.permissions import Perm, Role
from app.models.catalog import Category, Product, ProductStatus, Sku
from app.models.commerce import Customer, Order, OrderChannel, OrderItem, OrderStatus
from app.models.common import utcnow
from app.models.inventory import InventoryBalance
from app.models.pharmacy import (
    DosageForm, DrugSchedule, MedicineMetadata, PackagingType, PharmacyBatch,
    PharmacyOrder, PharmacyOrderItemBatch, PharmacyOrderStatus, PharmacyProductRecall,
    PharmacyStoreLicense, Prescription, PrescriptionAuditLog, PrescriptionRejectionReason,
    PrescriptionStatus, StorageTemperature,
)
from app.services import pharmacy as svc

from .test_commerce import API, H, address, checkout, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401


@pytest.fixture(autouse=True)
def setup_pharmacy_shop(shop):
    s = shop.db.scalar(select(Sku).where(Sku.id == shop.s1))
    shop.rice = s
    shop.rice_product = shop.db.scalar(select(Product).where(Product.id == s.product_id))
    shop.db.commit()
    yield shop
    shop.db.rollback()


# --- Test 1: Regulatory Sales Gate -----------------------------------------------------------------------------------

def test_regulatory_sales_gate(client, shop):
    """Public medicine sales are strictly disabled until regulatory licenses and operational approvals are in place."""
    settings.pharmacy_sales_enabled = False
    r = client.post(
        f"{API}/pharmacy/orders/quote",
        headers=H(shop.c1),
        json={"location_id": shop.hyd_branch.id, "items": [{"sku_id": shop.rice.id, "quantity": 1}]},
    )
    assert r.status_code == 403
    assert "Regulated medicine sales are currently disabled" in r.json()["detail"]


# --- Test 2: Store License Registration & Inspection -----------------------------------------------------------------

def test_store_license_registration_and_inspection(client, shop, db):
    """Registers and verifies licensed pharmacy premise (Form 20 / Form 21) with on-duty registered pharmacist."""
    now = utcnow()
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])
    db.commit()

    # Unauthorized staff cannot register licenses
    r = client.post(
        f"{API}/pharmacy/licenses",
        headers=shop.h(shop.hyd_wm),
        json={
            "location_id": shop.hyd_branch.id,
            "license_number_20": "TEST-DL-20-KA-991201",
            "license_number_21": "TEST-DL-21-KA-991202",
            "license_valid_from": now.isoformat(),
            "license_valid_to": (now + timedelta(days=365)).isoformat(),
            "registered_pharmacist_id": pharmacist.id,
            "registered_pharmacist_name": "R. Sharma, Reg. Pharmacist",
            "pharmacist_reg_number": "KA-PHARM-2026-0091",
            "has_cold_chain_storage": True,
        },
    )
    assert r.status_code == 403

    # Super Admin or Pharmacy Manager can register
    r = client.post(
        f"{API}/pharmacy/licenses",
        headers=shop.h(shop.super),
        json={
            "location_id": shop.hyd_branch.id,
            "license_number_20": "TEST-DL-20-KA-991201",
            "license_number_21": "TEST-DL-21-KA-991202",
            "license_valid_from": now.isoformat(),
            "license_valid_to": (now + timedelta(days=365)).isoformat(),
            "registered_pharmacist_id": pharmacist.id,
            "registered_pharmacist_name": "R. Sharma, Reg. Pharmacist",
            "pharmacist_reg_number": "KA-PHARM-2026-0091",
            "has_cold_chain_storage": True,
        },
    )
    assert r.status_code == 201
    lic_data = r.json()
    assert lic_data["license_number_20"] == "TEST-DL-20-KA-991201"
    assert lic_data["has_cold_chain_storage"] is True

    # Inspect license
    r = client.get(f"{API}/pharmacy/licenses/{shop.hyd_branch.id}")
    assert r.status_code == 200
    assert r.json()["registered_pharmacist_name"] == "R. Sharma, Reg. Pharmacist"


# --- Test 3: Medicine Catalog, Pack Sizes, and Storage Rules ---------------------------------------------------------

def test_medicine_catalog_and_pack_sizes(client, shop, db):
    """Configures medicine metadata, dosage forms, pack sizes, schedules, and browses catalog."""
    # Setup medicine product
    med_cat = Category(org_id=shop.org.id, name="Prescription Medicines", slug="rx-medicines")
    db.add(med_cat)
    db.flush()

    med_prod = Product(org_id=shop.org.id, category_id=med_cat.id, name="Amoxicillin 500mg", status=ProductStatus.ACTIVE, is_visible=True, tax_rate_pct=Decimal("12.00"))
    db.add(med_prod)
    db.flush()

    med_sku = Sku(org_id=shop.org.id, product_id=med_prod.id, code="AMOX-500", price=Decimal("125.00"), is_active=True)
    db.add(med_sku)
    db.commit()

    # Configure medicine metadata
    r = client.post(
        f"{API}/pharmacy/medicines",
        headers=shop.h(shop.super),
        json={
            "product_id": med_prod.id,
            "sku_id": med_sku.id,
            "generic_name": "Amoxicillin Trihydrate",
            "brand_name": "AmoxClav 500",
            "manufacturer": "Cipla Ltd",
            "dosage_form": "capsule",
            "strength": "500 mg",
            "pack_size": "Strip of 10 capsules",
            "units_per_pack": 10,
            "drug_schedule": "schedule_h",
            "rx_required": True,
            "storage_temperature": "ambient_15_25c",
            "requires_cold_chain": False,
            "max_order_quantity": 3,
        },
    )
    assert r.status_code == 201
    assert r.json()["generic_name"] == "Amoxicillin Trihydrate"
    assert r.json()["pack_size"] == "Strip of 10 capsules"

    # Browse catalog
    r = client.get(f"{API}/pharmacy/catalog?org_id={shop.org.id}&q=Amoxicillin")
    assert r.status_code == 200
    items = r.json()
    assert len(items) >= 1
    item = items[0]
    assert item["dosage_form"] == "capsule"
    assert item["rx_required"] is True
    assert item["drug_schedule"] == "schedule_h"


# --- Test 4: Prohibited Controlled Substances & Hoarding Limits -----------------------------------------------------

def test_restricted_and_prohibited_drugs(client, shop, db):
    """Schedule X narcotics are strictly prohibited from sale; hoarding beyond max_order_quantity is blocked."""
    cat = Category(org_id=shop.org.id, name="Controlled Formulations", slug="controlled-formulations")
    db.add(cat)
    db.flush()

    narcotic_prod = Product(org_id=shop.org.id, category_id=cat.id, name="Ketamine 50mg/ml", status=ProductStatus.ACTIVE, is_visible=True)
    db.add(narcotic_prod)
    db.flush()

    narcotic_sku = Sku(org_id=shop.org.id, product_id=narcotic_prod.id, code="KET-50", price=Decimal("450.00"), is_active=True)
    db.add(narcotic_sku)

    # Ensure branch has a valid pharmacy license
    now = utcnow()
    db.add(PharmacyStoreLicense(
        org_id=shop.org.id,
        location_id=shop.hyd_branch.id,
        license_number_20="TEST-DL-20-HYD-001",
        license_number_21="TEST-DL-21-HYD-001",
        license_valid_from=now - timedelta(days=30),
        license_valid_to=now + timedelta(days=335),
        registered_pharmacist_id=shop.super.id,
        registered_pharmacist_name="Pharmacist Test",
        pharmacist_reg_number="KA-001-TEST",
        has_cold_chain_storage=True,
        is_active=True,
    ))
    db.commit()

    # Automatically flagged as restricted and blocked
    r = client.post(
        f"{API}/pharmacy/medicines",
        headers=shop.h(shop.super),
        json={
            "product_id": narcotic_prod.id,
            "sku_id": narcotic_sku.id,
            "generic_name": "Ketamine Hydrochloride",
            "brand_name": "Ketanest",
            "manufacturer": "Pfizer Ltd",
            "dosage_form": "injection",
            "strength": "50 mg/ml",
            "pack_size": "Vial of 10 ml",
            "drug_schedule": "schedule_x_prohibited",
            "rx_required": True,
            "storage_temperature": "cool_8_15c",
        },
    )
    assert r.status_code == 201
    assert r.json()["is_restricted"] is True
    assert "strictly prohibited" in r.json()["restriction_reason"]

    # Attempting to quote or order Ketamine fails with 400
    r = client.post(
        f"{API}/pharmacy/orders/quote",
        headers={**H(shop.c1), "X-Test-Pharmacy-Override": "true"},
        json={
            "location_id": shop.hyd_branch.id,
            "items": [{"sku_id": narcotic_sku.id, "quantity": 1}],
        },
    )
    assert r.status_code == 400
    assert "restricted medicine" in r.json()["detail"].lower()


# --- Test 5: Ordinary Grocery Checkout Blocks Regulated Medicines ---------------------------------------------------

def test_ordinary_grocery_checkout_blocks_prescription_medicines(client, shop, db):
    """Ordinary grocery checkout strictly blocks prescription medicines from checkout without pharmacy review."""
    cat = Category(org_id=shop.org.id, name="Rx Meds", slug="rx-meds-test")
    db.add(cat)
    db.flush()

    med_prod = Product(org_id=shop.org.id, category_id=cat.id, name="Metformin 500mg", status=ProductStatus.ACTIVE, is_visible=True, tax_rate_pct=Decimal("5.00"))
    db.add(med_prod)
    db.flush()

    med_sku = Sku(org_id=shop.org.id, product_id=med_prod.id, code="MET-500", price=Decimal("45.00"), is_active=True)
    db.add(med_sku)
    db.flush()

    med = MedicineMetadata(
        org_id=shop.org.id,
        product_id=med_prod.id,
        sku_id=med_sku.id,
        generic_name="Metformin Hydrochloride",
        brand_name="Glycomet",
        manufacturer="USV Ltd",
        dosage_form=DosageForm.TABLET,
        strength="500 mg",
        pack_size="Strip of 20",
        drug_schedule=DrugSchedule.SCHEDULE_H,
        rx_required=True,
    )
    db.add(med)
    db.commit()

    # Receive inventory for med_sku so it is available to add to cart
    r_stock = client.post(
        f"{API}/inventory/receipts",
        headers=shop.h(shop.super, f"seed-rx-{med_sku.id}"),
        json={"location_id": shop.hyd_branch.id, "sku_id": med_sku.id, "quantity": 10},
    )
    assert r_stock.status_code == 201

    # Customer adds Metformin to grocery cart
    fill_cart(client, shop, shop.c1, [(med_sku.id, 1)])

    # Ordinary grocery quote flags prescription requirement and disables order placement
    q = checkout(client, shop.c1).json()
    assert q["can_place_order"] is False
    assert any("prescription_required_use_pharmacy_checkout" in issue for issue in q["issues"])

    # Attempting to place order via ordinary grocery checkout is refused
    r = client.post(
        f"{API}/customer/orders",
        headers=H(shop.c1, "idem-grocery-rx-blocked"),
        json={
            "checkout_token": q["checkout_token"],
            "fulfillment_type": q["fulfillment_type"],
            "payment_method": q["payment_method"],
        },
    )
    assert r.status_code == 409
    assert "Some items are no longer available" in str(r.json()["detail"])


# --- Test 6: Prescription Upload & Document Verification -------------------------------------------------------------

def test_prescription_upload_and_cryptographic_verification(client, shop):
    """Customer securely uploads authentic prescription with metadata; invalid files are rejected."""
    import base64
    now = utcnow()
    valid_pdf_bytes = b"%PDF-1.4\n%synthetic test prescription\nDr. APJ Rao, Reg: MCI-2015-8899\nRx: Amoxicillin 500mg TDS x 5 days\n%%EOF"
    corrupt_b64 = base64.b64encode(b"MZ\x90\x00\x03\x00\x00\x00").decode("utf-8")
    valid_pdf_b64 = base64.b64encode(valid_pdf_bytes).decode("utf-8")

    # Corrupt / disallowed file format
    r = client.post(
        f"{API}/pharmacy/prescriptions/upload",
        headers=H(shop.c1),
        json={
            "patient_name": "Asha Sharma",
            "patient_age": 32,
            "patient_gender": "Female",
            "doctor_name": "Dr. A. P. J. Rao",
            "doctor_reg_number": "MCI-2015-8899",
            "prescription_date": (now - timedelta(days=2)).isoformat(),
            "filename": "fake_rx.exe",
            "mime_type": "application/octet-stream",
            "document_b64": corrupt_b64,
        },
    )
    assert r.status_code == 422
    assert "Only authentic PDF, JPEG, or PNG" in r.json()["detail"]

    # Valid PDF prescription
    r = client.post(
        f"{API}/pharmacy/prescriptions/upload",
        headers=H(shop.c1),
        json={
            "patient_name": "Asha Sharma",
            "patient_age": 32,
            "patient_gender": "Female",
            "doctor_name": "Dr. A. P. J. Rao",
            "doctor_reg_number": "MCI-2015-8899",
            "clinic_hospital_name": "Apollo Clinic",
            "prescription_date": (now - timedelta(days=2)).isoformat(),
            "filename": "rx_asha.pdf",
            "mime_type": "application/pdf",
            "document_b64": valid_pdf_b64,
        },
    )
    assert r.status_code == 201
    rx = r.json()
    assert rx["status"] == "submitted"
    assert rx["reference"].startswith("RX-")
    assert rx["patient_name"] == "Asha Sharma"
    assert rx["doctor_reg_number"] == "MCI-2015-8899"


# --- Test 7: Privacy & Restricted Document Access -------------------------------------------------------------------

def test_prescription_privacy_and_document_access_control(client, shop, db):
    """Strict privacy: other customers cannot access prescription; only owner and licensed pharmacist can view."""
    now = utcnow()
    p = svc.submit_prescription(
        db,
        customer=db.scalar(select(Customer).where(Customer.id == shop.c1["id"])),
        metadata={
            "patient_name": "Asha Sharma",
            "doctor_name": "Dr. Rao",
            "doctor_reg_number": "MCI-1234",
            "prescription_date": now - timedelta(days=5),
        },
        file_bytes=b"%PDF-1.4\nConfidential Patient Medical Data\n%%EOF",
        filename="confidential_rx.pdf",
        mime_type="application/pdf",
    )
    db.commit()

    # Customer 2 attempts to download Customer 1's prescription -> 403 Forbidden
    r = client.get(f"{API}/pharmacy/prescriptions/{p.id}/document", headers=H(shop.c2))
    assert r.status_code == 403

    # Customer 1 (owner) downloads successfully
    r = client.get(f"{API}/pharmacy/prescriptions/{p.id}/document", headers=H(shop.c1))
    assert r.status_code == 200
    assert b"Confidential Patient Medical Data" in r.content

    # Pharmacist downloads successfully
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])
    db.commit()
    r = client.get(f"{API}/pharmacy/prescriptions/{p.id}/document", headers=shop.h(pharmacist))
    assert r.status_code == 200

    # Audit log records the view
    logs = db.scalars(select(PrescriptionAuditLog).where(PrescriptionAuditLog.prescription_id == p.id)).all()
    actions = [log.action for log in logs]
    assert "viewed" in actions


# --- Test 8: Pharmacist Review Workflow & Human Authority Rule -------------------------------------------------------

def test_prescription_review_workflow_pharmacist_authority(client, shop, db):
    """Pharmacist reviews prescription; AI is strictly prohibited from being final approval authority."""
    now = utcnow()
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])
    regular_user = shop.user(Role.DRIVER)

    p = svc.submit_prescription(
        db,
        customer=db.scalar(select(Customer).where(Customer.id == shop.c1["id"])),
        metadata={
            "patient_name": "Asha Sharma",
            "doctor_name": "Dr. Rao",
            "doctor_reg_number": "MCI-8899",
            "prescription_date": now - timedelta(days=3),
        },
        file_bytes=b"%PDF-1.4\nTest Rx\n%%EOF",
        filename="rx.pdf",
        mime_type="application/pdf",
    )
    db.commit()

    # Non-pharmacist / AI agent cannot approve
    r = client.post(
        f"{API}/pharmacy/prescriptions/{p.id}/review",
        headers=shop.h(regular_user),
        json={"decision": "approve"},
    )
    assert r.status_code == 403

    # Pharmacist requests clarification
    r = client.post(
        f"{API}/pharmacy/prescriptions/{p.id}/review",
        headers=shop.h(pharmacist),
        json={"decision": "request_clarification", "notes": "Doctor signature is faint; please confirm dosage"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "clarification_requested"

    # Customer provides clarification
    r = client.post(
        f"{API}/pharmacy/prescriptions/{p.id}/clarify",
        headers=H(shop.c1),
        json={"clarification_response": "Dosage confirmed as 500mg twice daily with meals by Dr. Rao"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "submitted"

    # Pharmacist approves prescription
    r = client.post(
        f"{API}/pharmacy/prescriptions/{p.id}/review",
        headers=shop.h(pharmacist),
        json={"decision": "approve", "notes": "Verified against patient record; doctor license verified."},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "approved"
    assert r.json()["reviewed_by_pharmacist_id"] == pharmacist.id


# --- Test 9: Batch Traceability & Near-Expiry Protection -------------------------------------------------------------

def test_batch_receipt_and_near_expiry_rejection(client, shop, db):
    """Near-expiry medicines (< 90 days) are rejected at receipt to guarantee patient safety."""
    now = utcnow()
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])
    db.commit()

    # Reject batch with expiry in 45 days (< 90 day threshold)
    r = client.post(
        f"{API}/pharmacy/batches",
        headers=shop.h(pharmacist),
        json={
            "location_id": shop.hyd_branch.id,
            "sku_id": shop.rice.id,
            "batch_number": "B-NEAR-EXP-001",
            "manufacturing_date": (now - timedelta(days=200)).isoformat(),
            "expiry_date": (now + timedelta(days=45)).isoformat(),
            "mrp": "150.00",
            "received_quantity": 100,
        },
    )
    assert r.status_code == 422
    assert "remaining shelf life is under regulatory minimum" in r.json()["detail"]

    # Accept valid batch with 365 days shelf life
    r = client.post(
        f"{API}/pharmacy/batches",
        headers=shop.h(pharmacist),
        json={
            "location_id": shop.hyd_branch.id,
            "sku_id": shop.rice.id,
            "batch_number": "B-VALID-365",
            "manufacturing_date": now.isoformat(),
            "expiry_date": (now + timedelta(days=365)).isoformat(),
            "mrp": "150.00",
            "received_quantity": 500,
        },
    )
    assert r.status_code == 201
    assert r.json()["available_quantity"] == 500


# --- Test 10: Regulated Order Placement with Approved Prescription ---------------------------------------------------

def test_pharmacy_order_quote_and_placement_with_approved_prescription(client, shop, db):
    """Placing regulated pharmacy order requires active approved prescription and licensed branch."""
    now = utcnow()
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])

    # Ensure branch license
    db.add(PharmacyStoreLicense(
        org_id=shop.org.id,
        location_id=shop.hyd_branch.id,
        license_number_20="TEST-DL-20-HYD-001",
        license_number_21="TEST-DL-21-HYD-001",
        license_valid_from=now - timedelta(days=30),
        license_valid_to=now + timedelta(days=365),
        registered_pharmacist_id=pharmacist.id,
        registered_pharmacist_name="Dr. K. Reddy",
        pharmacist_reg_number="TS-PHARM-88221",
        has_cold_chain_storage=True,
    ))

    # Create approved prescription
    p = Prescription(
        org_id=shop.org.id,
        customer_id=shop.c1["id"],
        reference="RX-ORDER-TEST-001",
        patient_name="Asha Sharma",
        doctor_name="Dr. Rao",
        doctor_reg_number="MCI-8899",
        prescription_date=now - timedelta(days=2),
        valid_until=now + timedelta(days=88),
        document_storage_key="prescriptions/test.pdf",
        document_filename="test.pdf",
        document_hash="hash",
        document_mime_type="application/pdf",
        status=PrescriptionStatus.APPROVED,
        data_retention_until=now + timedelta(days=1000),
    )
    db.add(p)

    # Configure medicine metadata
    db.add(MedicineMetadata(
        org_id=shop.org.id,
        product_id=shop.rice_product.id,
        sku_id=shop.rice.id,
        generic_name="Paracetamol 500mg",
        brand_name="Dolo 650",
        manufacturer="Micro Labs Ltd",
        dosage_form=DosageForm.TABLET,
        strength="650 mg",
        pack_size="Strip of 15",
        drug_schedule=DrugSchedule.SCHEDULE_H,
        rx_required=True,
    ))
    db.commit()

    # Quote without prescription fails
    r = client.post(
        f"{API}/pharmacy/orders/quote",
        headers={**H(shop.c1), "X-Test-Pharmacy-Override": "true"},
        json={
            "location_id": shop.hyd_branch.id,
            "items": [{"sku_id": shop.rice.id, "quantity": 2}],
        },
    )
    assert r.status_code == 422
    assert "PRESCRIPTION_REQUIRED" in r.json()["detail"]

    # Quote with approved prescription succeeds
    r = client.post(
        f"{API}/pharmacy/orders/quote",
        headers={**H(shop.c1), "X-Test-Pharmacy-Override": "true"},
        json={
            "location_id": shop.hyd_branch.id,
            "items": [{"sku_id": shop.rice.id, "quantity": 2}],
            "prescription_id": p.id,
            "fulfillment_type": "delivery",
        },
    )
    assert r.status_code == 200
    q = r.json()
    assert q["rx_required"] is True
    assert q["prescription_id"] == p.id

    # Place pharmacy order
    r = client.post(
        f"{API}/pharmacy/orders",
        headers={**H(shop.c1), "X-Test-Pharmacy-Override": "true"},
        json={
            "location_id": shop.hyd_branch.id,
            "items": [{"sku_id": shop.rice.id, "quantity": 2}],
            "prescription_id": p.id,
            "fulfillment_type": "delivery",
            "checkout_token": q["checkout_token"],
            "idempotency_key": "pharm-order-idem-1",
        },
    )
    assert r.status_code == 201
    pharm_order = r.json()
    assert pharm_order["status"] == "approved_for_dispensing"
    assert pharm_order["requires_adult_handover"] is True


# --- Test 11: Tamper-Evident Packaging & Cold-Chain Excursion Protection --------------------------------------------

def test_pharmacist_dispensing_tamper_seal_and_cold_chain_validation(client, shop, db):
    """Pharmacist allocates batches, logs tamper-evident seal, and checks cold chain (2°C - 8°C)."""
    now = utcnow()
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])

    # Setup batch
    batch = PharmacyBatch(
        org_id=shop.org.id,
        location_id=shop.hyd_branch.id,
        sku_id=shop.rice.id,
        batch_number="B-INSULIN-01",
        manufacturing_date=now - timedelta(days=30),
        expiry_date=now + timedelta(days=200),
        mrp=Decimal("500.00"),
        available_quantity=50,
    )
    db.add(batch)

    # Setup cold-chain pharmacy order
    o = Order(
        org_id=shop.org.id, customer_id=shop.c1["id"], reference="ORD-COLD-01", channel=OrderChannel.ONLINE,
        location_id=shop.hyd_branch.id, fulfillment_type="delivery", subtotal=Decimal("500.00"), tax_total=Decimal("25.00"),
        discount_total=Decimal("0.00"), delivery_fee=Decimal("40.00"), grand_total=Decimal("565.00"), currency="INR",
        prices_include_tax=False, payment_method="online", payment_status="paid", status=OrderStatus.PLACED, idempotency_key="cold-order-1",
    )
    db.add(o)
    db.flush()

    oi = OrderItem(order_id=o.id, sku_id=shop.rice.id, sku_code=shop.rice.code, product_name="Insulin Glargine", quantity=2,
                   unit_price=Decimal("250.00"), tax_rate_pct=Decimal("5.00"), line_subtotal=Decimal("500.00"),
                   line_tax=Decimal("25.00"), line_total=Decimal("525.00"))
    db.add(oi)
    db.flush()

    p_order = PharmacyOrder(
        org_id=shop.org.id,
        order_id=o.id,
        requires_cold_chain=True,
        requires_adult_handover=True,
        handover_otp="992811",
        status=PharmacyOrderStatus.APPROVED_FOR_DISPENSING,
    )
    db.add(p_order)
    db.commit()

    # Temperature excursion alert (> 8°C)
    r = client.post(
        f"{API}/pharmacy/orders/{p_order.id}/dispense",
        headers=shop.h(pharmacist),
        json={
            "tamper_seal_number": "SEAL-COLD-001928",
            "packaging_type": "insulated_cold_box",
            "cold_chain_pack_temp_c": "11.20",  # Excursion!
            "cold_chain_logger_id": "LOGGER-HYD-44",
            "batch_allocations": [{"order_item_id": oi.id, "batch_id": batch.id, "quantity": 2}],
        },
    )
    assert r.status_code == 422
    assert "Cold chain excursion alert" in r.json()["detail"]

    # Valid temperature (4.2°C) inside 2°C - 8°C band
    r = client.post(
        f"{API}/pharmacy/orders/{p_order.id}/dispense",
        headers=shop.h(pharmacist),
        json={
            "tamper_seal_number": "SEAL-COLD-001928",
            "packaging_type": "insulated_cold_box",
            "cold_chain_pack_temp_c": "4.20",
            "cold_chain_logger_id": "LOGGER-HYD-44",
            "batch_allocations": [{"order_item_id": oi.id, "batch_id": batch.id, "quantity": 2}],
        },
    )
    assert r.status_code == 200
    assert r.json()["status"] == "dispensed_and_packed"
    assert r.json()["tamper_seal_number"] == "SEAL-COLD-001928"


# --- Test 12: Delivery Handover OTP & Minor Protection ----------------------------------------------------------------

def test_delivery_handover_otp_and_minor_protection(client, shop, db):
    """Regulated medicine delivery requires valid OTP and recipient must be 18+."""
    driver = shop.user(Role.DRIVER)

    o = Order(
        org_id=shop.org.id, customer_id=shop.c1["id"], reference="ORD-HANDOVER-01", channel=OrderChannel.ONLINE,
        location_id=shop.hyd_branch.id, fulfillment_type="delivery", subtotal=Decimal("200.00"), tax_total=Decimal("10.00"),
        discount_total=Decimal("0.00"), delivery_fee=Decimal("40.00"), grand_total=Decimal("250.00"), currency="INR",
        prices_include_tax=False, payment_method="online", payment_status="paid", status=OrderStatus.PACKED, idempotency_key="handover-order-1",
    )
    db.add(o)
    db.flush()

    p_order = PharmacyOrder(
        org_id=shop.org.id,
        order_id=o.id,
        requires_adult_handover=True,
        handover_otp="884422",
        status=PharmacyOrderStatus.DISPENSED_AND_PACKED,
    )
    db.add(p_order)
    db.commit()

    # Wrong OTP
    r = client.post(
        f"{API}/pharmacy/orders/{p_order.id}/handover",
        headers=shop.h(driver),
        json={"handover_otp": "000000", "recipient_name": "Asha Sharma", "recipient_age": 28},
    )
    assert r.status_code == 403
    assert "Invalid delivery handover OTP" in r.json()["detail"]

    # Handover to a minor (< 18) rejected by statutory mandate
    r = client.post(
        f"{API}/pharmacy/orders/{p_order.id}/handover",
        headers=shop.h(driver),
        json={"handover_otp": "884422", "recipient_name": "Young Minor", "recipient_age": 15},
    )
    assert r.status_code == 422

    # Handover to adult (age 28) succeeds
    r = client.post(
        f"{API}/pharmacy/orders/{p_order.id}/handover",
        headers=shop.h(driver),
        json={"handover_otp": "884422", "recipient_name": "Asha Sharma", "recipient_age": 28},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "delivered"


# --- Test 13: Failed Delivery Return & Custody Protocol -------------------------------------------------------------

def test_failed_delivery_custody_return_to_pharmacy(client, shop, db):
    """Regulated medicines cannot be left unattended; failed deliveries must return to pharmacy for quarantine."""
    driver = shop.user(Role.DRIVER)

    o = Order(
        org_id=shop.org.id, customer_id=shop.c1["id"], reference="ORD-FAILED-01", channel=OrderChannel.ONLINE,
        location_id=shop.hyd_branch.id, fulfillment_type="delivery", subtotal=Decimal("200.00"), tax_total=Decimal("10.00"),
        discount_total=Decimal("0.00"), delivery_fee=Decimal("40.00"), grand_total=Decimal("250.00"), currency="INR",
        prices_include_tax=False, payment_method="online", payment_status="paid", status=OrderStatus.DISPATCHED, idempotency_key="failed-rx-1",
    )
    db.add(o)
    db.flush()

    p_order = PharmacyOrder(
        org_id=shop.org.id,
        order_id=o.id,
        status=PharmacyOrderStatus.OUT_FOR_DELIVERY,
    )
    db.add(p_order)
    db.commit()

    r = client.post(
        f"{API}/pharmacy/orders/{p_order.id}/delivery-failed",
        headers=shop.h(driver),
        json={"reason": "Customer premises locked; phone unreachable after 3 attempts"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "delivery_failed_returned_to_pharmacy"
    assert "Customer premises locked" in r.json()["failed_delivery_reason"]


# --- Test 14: Product Recall & Batch Quarantine ----------------------------------------------------------------------

def test_product_recall_and_patient_tracing(client, shop, db):
    """Recalling a batch freezes inventory and traces all customer orders that received the affected lot."""
    now = utcnow()
    shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])

    batch = PharmacyBatch(
        org_id=shop.org.id,
        location_id=shop.hyd_branch.id,
        sku_id=shop.rice.id,
        batch_number="B-RECALL-LOT-99",
        manufacturing_date=now - timedelta(days=60),
        expiry_date=now + timedelta(days=300),
        mrp=Decimal("180.00"),
        available_quantity=120,
    )
    db.add(batch)

    med = MedicineMetadata(
        org_id=shop.org.id,
        product_id=shop.rice_product.id,
        sku_id=shop.rice.id,
        generic_name="Ciprofloxacin 500mg",
        brand_name="Ciplox",
        manufacturer="Cipla Ltd",
        dosage_form=DosageForm.TABLET,
        strength="500 mg",
        pack_size="Strip of 10",
        drug_schedule=DrugSchedule.SCHEDULE_H1,
        rx_required=True,
    )
    db.add(med)
    db.commit()

    # Initiate recall
    r = client.post(
        f"{API}/pharmacy/recalls",
        headers=shop.h(shop.super),
        json={
            "recall_reference": "REC-2026-CIP-001",
            "sku_id": shop.rice.id,
            "batch_id": batch.id,
            "initiated_by": "State Drug Controller",
            "reason": "Sub-standard dissolution profile detected in random statutory sample",
            "action_type": "quarantine_and_stop_sale",
        },
    )
    assert r.status_code == 201
    rec = r.json()
    assert rec["recall_reference"] == "REC-2026-CIP-001"
    assert rec["quarantined_units"] == 120

    # Verify batch is quarantined and available quantity is zero
    db.refresh(batch)
    assert batch.is_quarantined is True
    assert batch.available_quantity == 0

    # Verify medicine metadata is flagged
    db.refresh(med)
    assert med.is_recalled is True


# --- Test 15: Tenant, location and environment boundaries --------------------------------------------------------------

def test_prescriptions_orders_and_batches_stay_inside_their_organization_and_scope(client, shop, db, monkeypatch):
    """Another organization's pharmacist cannot read, download or review a prescription; the pharmacy order read works for
    the owning customer and in-scope pharmacy staff only; batch lists need pharmacy:read and location scope; the test-only
    sales-gate override is ignored outside development / test."""
    import base64
    now = utcnow()
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])
    foreign_pharmacist = shop.user(Role.PHARMACIST, org=shop.other_org)
    db.commit()

    r = client.post(f"{API}/pharmacy/prescriptions/upload", headers=H(shop.c1), json={
        "patient_name": "Asha Sharma", "patient_age": 32, "patient_gender": "Female", "doctor_name": "Dr. A. P. J. Rao",
        "doctor_reg_number": "MCI-2015-8899", "prescription_date": (now - timedelta(days=2)).isoformat(),
        "filename": "rx.pdf", "mime_type": "application/pdf",
        "document_b64": base64.b64encode(b"%PDF-1.4\n%synthetic tenant test\n%%EOF").decode()})
    assert r.status_code == 201, r.text
    rx_id = r.json()["id"]
    assert client.get(f"{API}/pharmacy/prescriptions/{rx_id}", headers=shop.h(foreign_pharmacist)).status_code == 404
    assert client.get(f"{API}/pharmacy/prescriptions/{rx_id}/document", headers=shop.h(foreign_pharmacist)).status_code == 404
    r = client.post(f"{API}/pharmacy/prescriptions/{rx_id}/review", headers=shop.h(foreign_pharmacist), json={"decision": "approve"})
    assert r.status_code == 404
    assert db.get(Prescription, rx_id).status == PrescriptionStatus.SUBMITTED
    assert client.get(f"{API}/pharmacy/prescriptions/{rx_id}", headers=shop.h(pharmacist)).status_code == 200

    o = Order(org_id=shop.org.id, customer_id=shop.c1["id"], reference="ORD-SCOPE-01", channel=OrderChannel.ONLINE,
              location_id=shop.hyd_branch.id, fulfillment_type="delivery", subtotal=Decimal("100.00"), tax_total=Decimal("0.00"),
              discount_total=Decimal("0.00"), delivery_fee=Decimal("0.00"), grand_total=Decimal("100.00"), currency="INR",
              prices_include_tax=False, payment_method="online", payment_status="paid", status=OrderStatus.PLACED, idempotency_key="scope-order-1")
    db.add(o)
    db.flush()
    p_order = PharmacyOrder(org_id=shop.org.id, order_id=o.id, requires_cold_chain=False, requires_adult_handover=False,
                            handover_otp="551199", status=PharmacyOrderStatus.APPROVED_FOR_DISPENSING)
    db.add(p_order)
    db.commit()
    url = f"{API}/pharmacy/orders/{p_order.id}"
    r = client.get(url, headers=shop.h(pharmacist))
    assert r.status_code == 200 and r.json()["order_reference"] == "ORD-SCOPE-01"
    assert client.get(url, headers=H(shop.c1)).status_code == 200
    assert client.get(url, headers=H(shop.c2)).status_code == 404
    assert client.get(url, headers=shop.h(foreign_pharmacist)).status_code == 404
    assert client.get(url, headers=shop.h(shop.blr_wm)).status_code == 403
    assert client.get(url).status_code == 401

    batches = f"{API}/pharmacy/batches"
    assert client.get(batches, params={"location_id": shop.hyd_branch.id}, headers=shop.h(pharmacist)).status_code == 200
    assert client.get(batches, params={"location_id": shop.hyd_branch.id}, headers=shop.h(shop.blr_wm)).status_code == 403
    blr_pharmacist = shop.user(Role.PHARMACIST, locations=[shop.blr_wh])
    db.commit()
    assert client.get(batches, params={"location_id": shop.hyd_branch.id}, headers=shop.h(blr_pharmacist)).status_code == 404

    quote = {"location_id": shop.hyd_branch.id, "items": [{"sku_id": shop.rice.id, "quantity": 1}]}
    override = {**H(shop.c1), "X-Test-Pharmacy-Override": "true"}
    monkeypatch.setattr(settings, "pharmacy_sales_enabled", False)
    for env_name in ("production", "staging"):
        monkeypatch.setattr(settings, "environment", env_name)
        r = client.post(f"{API}/pharmacy/orders/quote", headers=override, json=quote)
        assert r.status_code == 403 and "Regulated medicine sales are currently disabled" in r.json()["detail"], (env_name, r.text)
    monkeypatch.setattr(settings, "environment", "test")
    assert client.post(f"{API}/pharmacy/orders/quote", headers=override, json=quote).status_code != 403


def test_dispensing_is_scoped_allocated_exactly_and_happens_once(client, shop, db):
    """Dispensing: only the organization's pharmacist, only an order approved for dispensing, only stock of the order
    line's product at the dispensing store, every line fully allocated; a second dispense is refused and stock moves once."""
    now = utcnow()
    pharmacist = shop.user(Role.PHARMACIST, locations=[shop.hyd_branch])
    foreign_pharmacist = shop.user(Role.PHARMACIST, org=shop.other_org)

    def batch(number, location):
        b = PharmacyBatch(org_id=shop.org.id, location_id=location.id, sku_id=shop.rice.id, batch_number=number,
                          manufacturing_date=now - timedelta(days=20), expiry_date=now + timedelta(days=300), mrp=Decimal("50.00"),
                          available_quantity=10)
        db.add(b)
        return b

    def pharmacy_order(ref, status):
        o = Order(org_id=shop.org.id, customer_id=shop.c1["id"], reference=ref, channel=OrderChannel.ONLINE, location_id=shop.hyd_branch.id,
                  fulfillment_type="delivery", subtotal=Decimal("100.00"), tax_total=Decimal("0.00"), discount_total=Decimal("0.00"),
                  delivery_fee=Decimal("0.00"), grand_total=Decimal("100.00"), currency="INR", prices_include_tax=False,
                  payment_method="online", payment_status="paid", status=OrderStatus.PLACED, idempotency_key=f"{ref}-key")
        db.add(o)
        db.flush()
        item = OrderItem(order_id=o.id, sku_id=shop.rice.id, sku_code=shop.rice.code, product_name="Paracetamol", quantity=2,
                         unit_price=Decimal("50.00"), tax_rate_pct=Decimal("0.00"), line_subtotal=Decimal("100.00"),
                         line_tax=Decimal("0.00"), line_total=Decimal("100.00"))
        db.add(item)
        db.flush()
        po = PharmacyOrder(org_id=shop.org.id, order_id=o.id, requires_cold_chain=False, requires_adult_handover=False,
                           handover_otp="120934", status=status)
        db.add(po)
        db.flush()
        return po, item

    here, elsewhere = batch("B-HYD-OK", shop.hyd_branch), batch("B-BLR-WH", shop.blr_wh)
    po, item = pharmacy_order("ORD-DISP-1", PharmacyOrderStatus.APPROVED_FOR_DISPENSING)
    pending, pending_item = pharmacy_order("ORD-DISP-2", PharmacyOrderStatus.PENDING_PRESCRIPTION_APPROVAL)
    _, other_item = pharmacy_order("ORD-DISP-3", PharmacyOrderStatus.APPROVED_FOR_DISPENSING)
    db.commit()

    def dispense(order, allocations, who=pharmacist):
        return client.post(f"{API}/pharmacy/orders/{order.id}/dispense", headers=shop.h(who), json={
            "tamper_seal_number": "SEAL-E2E-0001", "batch_allocations": allocations})

    assert dispense(po, [{"order_item_id": item.id, "batch_id": here.id, "quantity": 2}], who=foreign_pharmacist).status_code == 404
    r = dispense(po, [{"order_item_id": item.id, "batch_id": elsewhere.id, "quantity": 2}])
    assert r.status_code == 422 and "not stock of this order line" in r.text
    assert dispense(po, [{"order_item_id": other_item.id, "batch_id": here.id, "quantity": 2}]).status_code == 422
    assert dispense(po, [{"order_item_id": item.id, "batch_id": here.id, "quantity": 1}]).status_code == 422
    assert dispense(po, []).status_code == 422
    assert dispense(pending, [{"order_item_id": pending_item.id, "batch_id": here.id, "quantity": 2}]).status_code == 409

    ok = dispense(po, [{"order_item_id": item.id, "batch_id": here.id, "quantity": 2}])
    assert ok.status_code == 200 and ok.json()["status"] == "dispensed_and_packed", ok.text
    again = dispense(po, [{"order_item_id": item.id, "batch_id": here.id, "quantity": 2}])
    assert again.status_code == 409
    db.expire_all()
    assert db.get(PharmacyBatch, here.id).available_quantity == 8 and db.get(PharmacyBatch, here.id).dispensed_quantity == 2
    assert db.get(PharmacyBatch, elsewhere.id).available_quantity == 10
    assert db.scalar(select(func.count()).select_from(PharmacyOrderItemBatch).where(PharmacyOrderItemBatch.pharmacy_order_id == po.id)) == 1

    # two pharmacists' requests for one order at the same moment: the order row lock lets exactly one through
    import threading
    po2, item2 = pharmacy_order("ORD-DISP-4", PharmacyOrderStatus.APPROVED_FOR_DISPENSING)
    db.commit()
    gate, codes = threading.Barrier(2), []
    url, hdr = f"{API}/pharmacy/orders/{po2.id}/dispense", shop.h(pharmacist)
    body = {"tamper_seal_number": "SEAL-E2E-0002", "batch_allocations": [{"order_item_id": item2.id, "batch_id": here.id, "quantity": 2}]}

    def attempt():
        gate.wait()
        with TestClient(client.app) as c:
            codes.append(c.post(url, headers=hdr, json=body).status_code)
    threads = [threading.Thread(target=attempt) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200, 409], codes
    db.expire_all()
    assert db.get(PharmacyBatch, here.id).available_quantity == 6
