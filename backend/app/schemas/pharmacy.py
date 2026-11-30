"""Phase 6: Pydantic schemas for licensed pharmacy marketplace, medicine catalog, and cold-chain fulfillment."""
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.pharmacy import (
    DosageForm, DrugSchedule, PackagingType, PharmacyOrderStatus, PrescriptionRejectionReason,
    PrescriptionStatus, StorageTemperature,
)


# --- 1. Medicine Catalog & Metadata ----------------------------------------------------------------------------------

class MedicineMetadataBase(BaseModel):
    drug_code: str | None = Field(None, max_length=50)
    generic_name: str = Field(..., min_length=2, max_length=300)
    brand_name: str = Field(..., min_length=2, max_length=300)
    manufacturer: str = Field(..., min_length=2, max_length=200)
    dosage_form: DosageForm
    strength: str = Field(..., min_length=1, max_length=100)
    pack_size: str = Field(..., min_length=1, max_length=100)
    units_per_pack: int = Field(1, gt=0)
    drug_schedule: DrugSchedule = DrugSchedule.SCHEDULE_H
    rx_required: bool = True
    storage_temperature: StorageTemperature = StorageTemperature.AMBIENT_15_25C
    requires_cold_chain: bool = False
    is_restricted: bool = False
    restriction_reason: str | None = Field(None, max_length=500)
    max_order_quantity: int = Field(5, gt=0)


class MedicineMetadataCreate(MedicineMetadataBase):
    product_id: int
    sku_id: int | None = None


class MedicineMetadataUpdate(BaseModel):
    generic_name: str | None = None
    brand_name: str | None = None
    manufacturer: str | None = None
    dosage_form: DosageForm | None = None
    strength: str | None = None
    pack_size: str | None = None
    units_per_pack: int | None = None
    drug_schedule: DrugSchedule | None = None
    rx_required: bool | None = None
    storage_temperature: StorageTemperature | None = None
    requires_cold_chain: bool | None = None
    is_restricted: bool | None = None
    restriction_reason: str | None = None
    max_order_quantity: int | None = None
    is_recalled: bool | None = None
    recall_reason: str | None = None


class MedicineMetadataOut(MedicineMetadataBase):
    id: int
    org_id: int
    product_id: int
    sku_id: int | None
    is_recalled: bool
    recall_reason: str | None
    recall_initiated_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MedicineCatalogItemOut(BaseModel):
    product_id: int
    sku_id: int
    product_name: str
    sku_code: str
    price: Decimal
    category_id: int
    category_name: str | None
    generic_name: str
    brand_name: str
    manufacturer: str
    dosage_form: str
    strength: str
    pack_size: str
    units_per_pack: int
    drug_schedule: str
    rx_required: bool
    storage_temperature: str
    requires_cold_chain: bool
    is_restricted: bool
    restriction_reason: str | None
    max_order_quantity: int
    is_recalled: bool
    available_stock: int
    fulfillment_licensed: bool

    model_config = ConfigDict(from_attributes=True)


# --- 2. Pharmacy Store Licenses --------------------------------------------------------------------------------------

class PharmacyStoreLicenseCreate(BaseModel):
    location_id: int
    license_number_20: str = Field(..., min_length=3, max_length=100)
    license_number_21: str = Field(..., min_length=3, max_length=100)
    license_valid_from: datetime
    license_valid_to: datetime
    registered_pharmacist_id: int | None = None
    registered_pharmacist_name: str = Field(..., min_length=2, max_length=200)
    pharmacist_reg_number: str = Field(..., min_length=2, max_length=100)
    has_cold_chain_storage: bool = False
    is_active: bool = True


class PharmacyStoreLicenseOut(BaseModel):
    id: int
    org_id: int
    location_id: int
    license_number_20: str
    license_number_21: str
    license_valid_from: datetime
    license_valid_to: datetime
    registered_pharmacist_id: int | None
    registered_pharmacist_name: str
    pharmacist_reg_number: str
    has_cold_chain_storage: bool
    is_active: bool
    verified_at: datetime | None
    verified_by: int | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# --- 3. Pharmacy Batches ---------------------------------------------------------------------------------------------

class PharmacyBatchCreate(BaseModel):
    location_id: int
    sku_id: int
    batch_number: str = Field(..., min_length=2, max_length=100)
    manufacturing_date: datetime
    expiry_date: datetime
    mrp: Decimal = Field(..., ge=0)
    received_quantity: int = Field(..., gt=0)


class PharmacyBatchOut(BaseModel):
    id: int
    org_id: int
    location_id: int
    sku_id: int
    batch_number: str
    manufacturing_date: datetime
    expiry_date: datetime
    mrp: Decimal
    received_quantity: int
    available_quantity: int
    reserved_quantity: int
    dispensed_quantity: int
    is_quarantined: bool
    quarantine_reason: str | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PrescriptionUploadIn(BaseModel):
    patient_name: str = Field(..., min_length=2, max_length=200)
    patient_age: int | None = Field(None, ge=0, le=130)
    patient_gender: str | None = Field(None, max_length=20)
    doctor_name: str = Field(..., min_length=2, max_length=200)
    doctor_reg_number: str = Field(..., min_length=2, max_length=100)
    clinic_hospital_name: str | None = Field(None, max_length=300)
    prescription_date: datetime
    filename: str = Field(..., min_length=3, max_length=255)
    mime_type: str = Field(..., min_length=3, max_length=100)
    document_b64: str = Field(..., min_length=10)


class PrescriptionUploadMetadata(BaseModel):
    patient_name: str = Field(..., min_length=2, max_length=200)
    patient_age: int | None = Field(None, ge=0, le=130)
    patient_gender: str | None = Field(None, max_length=20)
    doctor_name: str = Field(..., min_length=2, max_length=200)
    doctor_reg_number: str = Field(..., min_length=2, max_length=100)
    clinic_hospital_name: str | None = Field(None, max_length=300)
    prescription_date: datetime


class PrescriptionClarificationIn(BaseModel):
    clarification_response: str = Field(..., min_length=5, max_length=2000)


class PrescriptionReviewIn(BaseModel):
    decision: str = Field(..., pattern="^(approve|reject|request_clarification)$")
    rejection_reason: PrescriptionRejectionReason | None = None
    notes: str | None = Field(None, max_length=2000)
    validity_days: int = Field(90, ge=1, le=180)

    @field_validator("rejection_reason")
    @classmethod
    def require_reason_for_reject(cls, v, info):
        decision = info.data.get("decision")
        if decision == "reject" and not v:
            raise ValueError("Rejection reason is required when rejecting a prescription")
        return v


class PrescriptionAuditLogOut(BaseModel):
    id: int
    actor_type: str
    actor_id: int | None
    actor_name: str | None
    action: str
    from_status: str | None
    to_status: str | None
    notes: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PrescriptionOut(BaseModel):
    id: int
    org_id: int
    customer_id: int
    reference: str
    patient_name: str
    patient_age: int | None
    patient_gender: str | None
    doctor_name: str
    doctor_reg_number: str
    clinic_hospital_name: str | None
    prescription_date: datetime
    valid_until: datetime
    document_filename: str
    document_mime_type: str
    status: PrescriptionStatus
    rejection_reason: PrescriptionRejectionReason | None
    rejection_notes: str | None
    clarification_requested_notes: str | None
    customer_clarification_response: str | None
    reviewed_by_pharmacist_id: int | None
    reviewed_at: datetime | None
    pharmacist_notes: str | None
    ai_extracted_text: str | None
    ai_confidence_score: Decimal | None
    data_retention_until: datetime
    is_anonymized: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# --- 5. Pharmacy Order & Fulfillment ---------------------------------------------------------------------------------

class PharmacyCartItemIn(BaseModel):
    sku_id: int
    quantity: int = Field(..., gt=0, le=50)


class PharmacyOrderQuoteIn(BaseModel):
    location_id: int
    items: list[PharmacyCartItemIn]
    prescription_id: int | None = None
    fulfillment_type: str = "delivery"          # delivery | pickup
    address_id: int | None = None
    payment_method: str = "online"              # online | cash_on_delivery | pay_at_pickup


class PharmacyOrderCreateIn(PharmacyOrderQuoteIn):
    checkout_token: str
    idempotency_key: str = Field(..., min_length=8, max_length=100)
    customer_note: str | None = None


class BatchAllocationItem(BaseModel):
    order_item_id: int
    batch_id: int
    quantity: int = Field(..., gt=0)


class PharmacyOrderDispenseIn(BaseModel):
    tamper_seal_number: str = Field(..., min_length=4, max_length=100)
    packaging_type: PackagingType = PackagingType.STANDARD_TAMPER_EVIDENT
    batch_allocations: list[BatchAllocationItem]
    cold_chain_pack_temp_c: Decimal | None = None
    cold_chain_logger_id: str | None = Field(None, max_length=100)


class PharmacyDeliveryHandoverIn(BaseModel):
    handover_otp: str = Field(..., min_length=4, max_length=10)
    recipient_name: str = Field(..., min_length=2, max_length=200)
    recipient_age: int = Field(..., ge=18, le=130)  # Regulatory mandate: adult handover for Rx medicines


class PharmacyDeliveryFailedIn(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


class PharmacyOrderItemBatchOut(BaseModel):
    id: int
    order_item_id: int
    batch_id: int
    sku_id: int
    batch_number: str
    manufacturing_date: datetime
    expiry_date: datetime
    quantity: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PharmacyOrderOut(BaseModel):
    id: int
    org_id: int
    order_id: int
    order_reference: str | None = None
    prescription_id: int | None
    dispensing_pharmacist_id: int | None
    dispensed_at: datetime | None
    tamper_seal_number: str | None
    packaging_type: PackagingType
    requires_cold_chain: bool
    cold_chain_pack_temp_c: Decimal | None
    cold_chain_logger_id: str | None
    requires_adult_handover: bool
    handover_recipient_name: str | None
    handover_recipient_age: int | None
    handover_verified_at: datetime | None
    failed_delivery_reason: str | None
    returned_to_pharmacy_at: datetime | None
    status: PharmacyOrderStatus
    created_at: datetime
    updated_at: datetime
    item_batches: list[PharmacyOrderItemBatchOut] = []

    model_config = ConfigDict(from_attributes=True)


# --- 6. Product Recalls ----------------------------------------------------------------------------------------------

class PharmacyProductRecallCreate(BaseModel):
    recall_reference: str = Field(..., min_length=4, max_length=50)
    sku_id: int
    batch_id: int | None = None
    initiated_by: str = Field(..., min_length=2, max_length=200)
    reason: str = Field(..., min_length=5)
    action_type: str = "quarantine_and_stop_sale"


class PharmacyProductRecallOut(BaseModel):
    id: int
    org_id: int
    recall_reference: str
    batch_id: int | None
    sku_id: int
    product_id: int
    initiated_by: str
    reason: str
    action_type: str
    affected_orders_count: int
    quarantined_units: int
    status: str
    created_by_user_id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
