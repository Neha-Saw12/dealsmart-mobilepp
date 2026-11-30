"""Phase 6: Licensed pharmacy marketplace, medicine catalog, prescription review and cold-chain fulfillment.

All medicines are strictly regulated:
- Prescription medicines (Schedule H, Schedule H1) require licensed human pharmacist verification.
- Controlled substances (Schedule X / NDPS) and banned formulations are strictly prohibited and blocked.
- Dispensing requires batch-level traceability (manufacturing date, expiry date >= 90 days).
- Cold-chain products (2°C - 8°C) require validated thermal packing and temperature logging.
- Delivery requires authorized handover (OTP and recipient age >= 18).
- Dispensed medicines cannot be restocked; failed deliveries or returns are routed to quarantine / destruction.
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class DrugSchedule(StrEnum):
    OTC = "otc"                                           # Over-the-counter health & wellness
    SCHEDULE_H = "schedule_h"                             # Prescription-only under D&C Rules
    SCHEDULE_H1 = "schedule_h1"                           # Strict register monitoring (antibiotics, psychotropics)
    SCHEDULE_X_PROHIBITED = "schedule_x_prohibited"       # Narcotics / psychotropics (strictly blocked from sale)
    CONTROLLED_SUBSTANCE_PROHIBITED = "controlled_substance_prohibited"  # NDPS / restricted (strictly blocked)
    RESTRICTED = "restricted"                             # Banned formulations or special restriction


class StorageTemperature(StrEnum):
    AMBIENT_15_25C = "ambient_15_25c"
    COOL_8_15C = "cool_8_15c"
    COLD_CHAIN_2_8C = "cold_chain_2_8c"
    DEEP_FREEZE_MINUS_20C = "deep_freeze_minus_20c"


class DosageForm(StrEnum):
    TABLET = "tablet"
    CAPSULE = "capsule"
    SYRUP = "syrup"
    INJECTION = "injection"
    OINTMENT = "ointment"
    DROPS = "drops"
    INHALER = "inhaler"
    POWDER = "powder"
    OTHER = "other"


class PrescriptionStatus(StrEnum):
    SUBMITTED = "submitted"                               # Customer uploaded, in review queue
    UNDER_REVIEW = "under_review"                         # Locked by a licensed pharmacist for review
    CLARIFICATION_REQUESTED = "clarification_requested"   # Pharmacist requested customer clarification
    APPROVED = "approved"                                 # Verified & approved by registered pharmacist
    REJECTED = "rejected"                                 # Rejected with regulatory reason
    EXPIRED = "expired"                                   # Past validity window (> 90 days from prescription date)
    CANCELLED = "cancelled"                               # Withdrawn or superseded


class PrescriptionRejectionReason(StrEnum):
    EXPIRED_PRESCRIPTION = "expired_prescription"
    ILLEGIBLE_DETAILS = "illegible_details"
    MISSING_DOCTOR_REG_NUMBER = "missing_doctor_reg_number"
    MISSING_DOCTOR_SIGNATURE = "missing_doctor_signature"
    SCHEDULE_X_NARCOTIC_FORBIDDEN = "schedule_x_narcotic_forbidden"
    TAMPERING_SUSPECTED = "tampering_suspected"
    PATIENT_NAME_MISMATCH = "patient_name_mismatch"
    QUANTITY_EXCEEDS_REGULATORY_LIMIT = "quantity_exceeds_regulatory_limit"
    DOCTOR_SPECIALIZATION_MISMATCH = "doctor_specialization_mismatch"
    OTHER = "other"


class PackagingType(StrEnum):
    STANDARD_TAMPER_EVIDENT = "standard_tamper_evident"
    INSULATED_COLD_BOX = "insulated_cold_box"
    LIGHT_RESISTANT_AMBER = "light_resistant_amber"


class PharmacyOrderStatus(StrEnum):
    PENDING_PRESCRIPTION_APPROVAL = "pending_prescription_approval"
    APPROVED_FOR_DISPENSING = "approved_for_dispensing"
    DISPENSED_AND_PACKED = "dispensed_and_packed"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    DELIVERY_FAILED_RETURNED_TO_PHARMACY = "delivery_failed_returned_to_pharmacy"
    QUARANTINED_OR_CANCELLED = "quarantined_or_cancelled"


def _enum(e, length=50):
    return Enum(e, native_enum=False, length=length)


# --- 1. Medicine Metadata & Catalog Controls -------------------------------------------------------------------------

class MedicineMetadata(TimestampMixin, Base):
    """Pharmacy-specific product metadata, regulatory classifications, and pack sizes."""
    __tablename__ = "medicine_metadata"
    __table_args__ = (
        UniqueConstraint("product_id", name="uq_medicine_product"),
        Index("ix_medicine_schedule", "drug_schedule"),
        Index("ix_medicine_storage", "storage_temperature"),
        CheckConstraint("units_per_pack > 0", name="ck_medicine_units_pack_pos"),
        CheckConstraint("max_order_quantity > 0", name="ck_medicine_max_order_pos"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), unique=True, index=True)
    sku_id: Mapped[int | None] = mapped_column(ForeignKey("skus.id"), index=True)
    drug_code: Mapped[str | None] = mapped_column(String(50), index=True)
    generic_name: Mapped[str] = mapped_column(String(300), index=True)
    brand_name: Mapped[str] = mapped_column(String(300), index=True)
    manufacturer: Mapped[str] = mapped_column(String(200))
    dosage_form: Mapped[DosageForm] = mapped_column(_enum(DosageForm, 50))
    strength: Mapped[str] = mapped_column(String(100))
    pack_size: Mapped[str] = mapped_column(String(100))
    units_per_pack: Mapped[int] = mapped_column(Integer, default=1)
    drug_schedule: Mapped[DrugSchedule] = mapped_column(_enum(DrugSchedule, 50), default=DrugSchedule.SCHEDULE_H)
    rx_required: Mapped[bool] = mapped_column(Boolean, default=True)
    storage_temperature: Mapped[StorageTemperature] = mapped_column(_enum(StorageTemperature, 50), default=StorageTemperature.AMBIENT_15_25C)
    requires_cold_chain: Mapped[bool] = mapped_column(Boolean, default=False)
    is_restricted: Mapped[bool] = mapped_column(Boolean, default=False)
    restriction_reason: Mapped[str | None] = mapped_column(String(500))
    max_order_quantity: Mapped[int] = mapped_column(Integer, default=5)
    is_recalled: Mapped[bool] = mapped_column(Boolean, default=False)
    recall_reason: Mapped[str | None] = mapped_column(String(500))
    recall_initiated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- 2. Licensed Pharmacy Store / Dark Store Facility ----------------------------------------------------------------

class PharmacyStoreLicense(TimestampMixin, Base):
    """Licensed pharmacy premise verification (Form 20 / Form 21) and on-premise registered pharmacist."""
    __tablename__ = "pharmacy_store_licenses"
    __table_args__ = (
        UniqueConstraint("location_id", name="uq_pharmacy_license_location"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), unique=True, index=True)
    license_number_20: Mapped[str] = mapped_column(String(100))        # Form 20 retail drug license
    license_number_21: Mapped[str] = mapped_column(String(100))        # Form 21 retail drug license
    license_valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    license_valid_to: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    registered_pharmacist_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    registered_pharmacist_name: Mapped[str] = mapped_column(String(200))
    pharmacist_reg_number: Mapped[str] = mapped_column(String(100))    # State Pharmacy Council registration number
    has_cold_chain_storage: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


# --- 3. Pharmacy Batch Inventory & Expiry Traceability ---------------------------------------------------------------

class PharmacyBatch(TimestampMixin, Base):
    """Batch-level medicine inventory with expiry dates, MRP caps, and quarantine flags."""
    __tablename__ = "pharmacy_batches"
    __table_args__ = (
        UniqueConstraint("location_id", "sku_id", "batch_number", name="uq_pharmacy_batch_location_sku"),
        Index("ix_pharmacy_batch_expiry", "expiry_date"),
        CheckConstraint("available_quantity >= 0", name="ck_batch_avail_nonneg"),
        CheckConstraint("reserved_quantity >= 0", name="ck_batch_reserved_nonneg"),
        CheckConstraint("dispensed_quantity >= 0", name="ck_batch_dispensed_nonneg"),
        CheckConstraint("mrp >= 0", name="ck_batch_mrp_nonneg"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    batch_number: Mapped[str] = mapped_column(String(100), index=True)
    manufacturing_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expiry_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    mrp: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    received_quantity: Mapped[int] = mapped_column(Integer, default=0)
    available_quantity: Mapped[int] = mapped_column(Integer, default=0)
    reserved_quantity: Mapped[int] = mapped_column(Integer, default=0)
    dispensed_quantity: Mapped[int] = mapped_column(Integer, default=0)
    is_quarantined: Mapped[bool] = mapped_column(Boolean, default=False)
    quarantine_reason: Mapped[str | None] = mapped_column(String(500))


# --- 4. Prescription Review & Pharmacist Oversight ------------------------------------------------------------------

class Prescription(TimestampMixin, Base):
    """Customer prescription upload, validity tracking, and licensed pharmacist review records."""
    __tablename__ = "prescriptions"
    __table_args__ = (
        UniqueConstraint("reference", name="uq_prescription_reference"),
        Index("ix_prescriptions_customer", "customer_id"),
        Index("ix_prescriptions_status", "status"),
        Index("ix_prescriptions_valid_until", "valid_until"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    reference: Mapped[str] = mapped_column(String(40), unique=True)
    patient_name: Mapped[str] = mapped_column(String(200))
    patient_age: Mapped[int | None] = mapped_column(Integer)
    patient_gender: Mapped[str | None] = mapped_column(String(20))
    doctor_name: Mapped[str] = mapped_column(String(200))
    doctor_reg_number: Mapped[str] = mapped_column(String(100))
    clinic_hospital_name: Mapped[str | None] = mapped_column(String(300))
    prescription_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    document_storage_key: Mapped[str] = mapped_column(String(255))
    document_filename: Mapped[str] = mapped_column(String(255))
    document_hash: Mapped[str] = mapped_column(String(64))
    document_mime_type: Mapped[str] = mapped_column(String(100))
    status: Mapped[PrescriptionStatus] = mapped_column(_enum(PrescriptionStatus, 40), default=PrescriptionStatus.SUBMITTED)
    rejection_reason: Mapped[PrescriptionRejectionReason | None] = mapped_column(_enum(PrescriptionRejectionReason, 50))
    rejection_notes: Mapped[str | None] = mapped_column(Text)
    clarification_requested_notes: Mapped[str | None] = mapped_column(Text)
    customer_clarification_response: Mapped[str | None] = mapped_column(Text)
    reviewed_by_pharmacist_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pharmacist_notes: Mapped[str | None] = mapped_column(Text)
    ai_extracted_text: Mapped[str | None] = mapped_column(Text)                  # Advisory OCR extraction only
    ai_confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))    # AI is NEVER the final approval authority
    data_retention_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_anonymized: Mapped[bool] = mapped_column(Boolean, default=False)

    audit_logs: Mapped[list["PrescriptionAuditLog"]] = relationship(
        back_populates="prescription", cascade="all, delete-orphan", order_by="PrescriptionAuditLog.id"
    )


class PrescriptionAuditLog(Base):
    """Append-only audit trail of prescription views, reviews, status transitions, and data privacy actions."""
    __tablename__ = "prescription_audit_logs"
    __table_args__ = (
        Index("ix_prescription_audit_logs_presc", "prescription_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    prescription_id: Mapped[int] = mapped_column(ForeignKey("prescriptions.id", ondelete="CASCADE"))
    actor_type: Mapped[str] = mapped_column(String(30))       # customer | pharmacist | system
    actor_id: Mapped[int | None] = mapped_column(Integer)
    actor_name: Mapped[str | None] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(50))           # uploaded | viewed | locked_for_review | approved | rejected ...
    from_status: Mapped[str | None] = mapped_column(String(40))
    to_status: Mapped[str | None] = mapped_column(String(40))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    prescription: Mapped["Prescription"] = relationship(back_populates="audit_logs")


# --- 5. Regulated Pharmacy Order Fulfillment & Delivery -------------------------------------------------------------

class PharmacyOrder(TimestampMixin, Base):
    """Regulated pharmacy fulfillment record linked 1-to-1 with DealsMart commerce Order."""
    __tablename__ = "pharmacy_orders"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_pharmacy_order_order_id"),
        Index("ix_pharmacy_orders_status", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), unique=True, index=True)
    prescription_id: Mapped[int | None] = mapped_column(ForeignKey("prescriptions.id"), index=True)
    dispensing_pharmacist_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    dispensed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tamper_seal_number: Mapped[str | None] = mapped_column(String(100))
    packaging_type: Mapped[PackagingType] = mapped_column(_enum(PackagingType, 40), default=PackagingType.STANDARD_TAMPER_EVIDENT)
    requires_cold_chain: Mapped[bool] = mapped_column(Boolean, default=False)
    cold_chain_pack_temp_c: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    cold_chain_logger_id: Mapped[str | None] = mapped_column(String(100))
    requires_adult_handover: Mapped[bool] = mapped_column(Boolean, default=True)
    handover_otp: Mapped[str | None] = mapped_column(String(10))
    handover_recipient_name: Mapped[str | None] = mapped_column(String(200))
    handover_recipient_age: Mapped[int | None] = mapped_column(Integer)
    handover_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handover_verified_by_driver_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    failed_delivery_reason: Mapped[str | None] = mapped_column(String(500))
    returned_to_pharmacy_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[PharmacyOrderStatus] = mapped_column(_enum(PharmacyOrderStatus, 50), default=PharmacyOrderStatus.PENDING_PRESCRIPTION_APPROVAL)

    item_batches: Mapped[list["PharmacyOrderItemBatch"]] = relationship(
        back_populates="pharmacy_order", cascade="all, delete-orphan", order_by="PharmacyOrderItemBatch.id"
    )


class PharmacyOrderItemBatch(Base):
    """Specific batch allocations for dispensed order lines (traceability register)."""
    __tablename__ = "pharmacy_order_item_batches"
    __table_args__ = (
        Index("ix_pharmacy_order_item_batches_order", "pharmacy_order_id"),
        CheckConstraint("quantity > 0", name="ck_dispense_batch_qty_pos"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    pharmacy_order_id: Mapped[int] = mapped_column(ForeignKey("pharmacy_orders.id", ondelete="CASCADE"))
    order_item_id: Mapped[int] = mapped_column(ForeignKey("order_items.id"), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("pharmacy_batches.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    batch_number: Mapped[str] = mapped_column(String(100))
    manufacturing_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expiry_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    quantity: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    pharmacy_order: Mapped["PharmacyOrder"] = relationship(back_populates="item_batches")


# --- 6. Drug Recalls & Incident Reporting ----------------------------------------------------------------------------

class PharmacyProductRecall(TimestampMixin, Base):
    """Regulatory and manufacturer drug batch recalls, quarantine enforcement, and patient tracing."""
    __tablename__ = "pharmacy_product_recalls"
    __table_args__ = (
        UniqueConstraint("recall_reference", name="uq_pharmacy_recall_ref"),
        Index("ix_pharmacy_recalls_batch", "batch_id"),
        Index("ix_pharmacy_recalls_sku", "sku_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    recall_reference: Mapped[str] = mapped_column(String(50), unique=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("pharmacy_batches.id"))
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    initiated_by: Mapped[str] = mapped_column(String(200))      # e.g., "CDSCO", "State Drug Controller", "Manufacturer"
    reason: Mapped[str] = mapped_column(Text)
    action_type: Mapped[str] = mapped_column(String(50))        # quarantine_and_stop_sale | customer_notification_and_retrieval | destruction
    affected_orders_count: Mapped[int] = mapped_column(Integer, default=0)
    quarantined_units: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(40), default="initiated") # initiated | stock_quarantined | notifications_sent | completed
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
