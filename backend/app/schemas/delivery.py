"""Customer home delivery: staff, driver and customer views (services.customer_delivery)."""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas import GpsBatchIn  # noqa: F401  (driver location batches use the trip GPS schema)


class AssignIn(BaseModel):
    driver_user_id: int


class ReassignIn(AssignIn):
    reason: str = Field(min_length=3, max_length=200)


class ReleaseIn(BaseModel):
    reason: str = Field(min_length=3, max_length=200)


class SettleIn(BaseModel):
    reference: str = Field(min_length=2, max_length=100, description="Branch cash receipt / handover reference")


class FailIn(BaseModel):
    reason: Literal["customer_unavailable", "address_not_found", "refused", "payment_not_ready", "unsafe_access", "damaged_in_transit", "other"]
    note: str = Field(min_length=3, max_length=1000)


class DeliverIn(BaseModel):
    recipient_name: str = Field(min_length=2, max_length=120)
    recipient_relation: str | None = Field(None, max_length=60)
    lat: Decimal | None = Field(None, ge=-90, le=90, max_digits=9, decimal_places=6)
    lng: Decimal | None = Field(None, ge=-180, le=180, max_digits=9, decimal_places=6)
    notes: str | None = Field(None, max_length=1000)
    cod_collected_amount: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)
    photo_base64: str | None = Field(None, max_length=7_000_000)
    photo_content_type: Literal["image/jpeg", "image/png", "image/webp"] | None = None
    signature_base64: str | None = Field(None, max_length=7_000_000)
    signature_content_type: Literal["image/png", "image/jpeg", "image/webp"] | None = None


class EligibleDriverOut(BaseModel):
    user_id: int
    name: str
    driver_code: str
    availability: str
    live_deliveries: int


class DeliveryEventOut(BaseModel):
    action: str
    actor_user_id: int | None
    at: datetime
    details: dict


class StaffDeliveryOut(BaseModel):
    id: int
    order_id: int
    attempt: int
    status: str
    driver_user_id: int
    driver_name: str
    assigned_at: datetime
    picked_up_at: datetime | None
    out_for_delivery_at: datetime | None
    delivered_at: datetime | None
    failed_at: datetime | None
    failure_reason: str | None
    failure_note: str | None
    released_at: datetime | None
    release_reason: str | None
    recipient_name: str | None
    recipient_relation: str | None
    has_photo: bool
    has_signature: bool
    cod_status: str
    cod_amount: Decimal | None
    cod_collected_amount: Decimal | None
    cod_collected_at: datetime | None
    cod_settled_at: datetime | None
    cod_reference: str | None
    events: list[DeliveryEventOut]


class CodCustodyOut(BaseModel):
    delivery_id: int
    order_id: int
    order_reference: str
    driver_user_id: int
    driver_name: str
    location_id: int
    amount: Decimal
    collected_at: datetime


class BranchPlaceOut(BaseModel):
    id: int
    code: str
    name: str
    type: str
    city: str
    address: str | None
    lat: Decimal | None
    lng: Decimal | None


class DriverDeliveryOut(BaseModel):
    id: int
    order_id: int
    order_reference: str
    status: str
    order_status: str
    attempt: int
    branch: BranchPlaceOut
    area: str
    recipient_name: str | None
    recipient_phone: str | None
    address: dict | None
    customer_note: str | None
    payment_method: str
    cod_status: str
    cod_amount: Decimal | None
    cod_collected_amount: Decimal | None
    currency: str
    assigned_at: datetime
    picked_up_at: datetime | None
    out_for_delivery_at: datetime | None
    delivered_at: datetime | None
    failed_at: datetime | None
    failure_reason: str | None
    recipient_signed_by: str | None
    has_photo: bool
    has_signature: bool
    version: int
    updated_at: datetime
    item_count: int | None = None
    # after a failed attempt: None (no decision yet / not failed), awaiting_driver (bring the goods back), at_branch, ...
    return_status: str | None = None
    awaiting_decision: bool = False


class DeliveryItemOut(BaseModel):
    sku_code: str
    product_name: str
    quantity: int


class DriverDeliveryDetailOut(DriverDeliveryOut):
    items: list[DeliveryItemOut]


class LocationPointOut(BaseModel):
    lat: Decimal
    lng: Decimal
    accuracy_m: Decimal | None = None
    heading_deg: Decimal | None = None
    speed_kmh: Decimal | None = None
    recorded_at: datetime


class DeliveryMilestonesOut(BaseModel):
    assigned_at: datetime | None = None
    picked_up_at: datetime | None = None
    out_for_delivery_at: datetime | None = None
    delivered_at: datetime | None = None
    failed_at: datetime | None = None


class CustomerDeliveryOut(BaseModel):
    """Customer delivery tracking snapshot. location is present only while out for delivery and the driver's last fix is fresh."""
    order_id: int | None = None
    delivery_id: int | None = None
    status: str
    attempt: int
    driver_first_name: str | None = None
    picked_up_at: datetime | None = None
    out_for_delivery_at: datetime | None = None
    delivered_at: datetime | None = None
    failed_at: datetime | None = None
    failed: bool = False
    received_by: str | None = None
    cash_collected: Decimal | None = None
    location_status: Literal["live", "stale", "no_signal", "not_shared"]
    location: LocationPointOut | None = None
    return_status: str | None = None
    tracking_active: bool = False
    is_terminal: bool = False
    can_track: bool = False
    milestones: DeliveryMilestonesOut | None = None
    server_time: datetime | None = None


class LocationIngestOut(BaseModel):
    accepted: int
    duplicates: int
    rejected: list[dict]


# --- failed delivery: final return to the branch ------------------------------------------------------------------------

class DecisionIn(BaseModel):
    decision: Literal["redeliver", "return"]
    note: str = Field(min_length=3, max_length=500)


class InspectLineIn(BaseModel):
    order_item_id: int
    sellable_quantity: int = Field(ge=0)
    damaged_quantity: int = Field(ge=0)
    missing_quantity: int = Field(ge=0)


class InspectIn(BaseModel):
    lines: list[InspectLineIn] = Field(min_length=1, max_length=200)
    note: str | None = Field(None, max_length=1000)


class ReturnRefundIn(BaseModel):
    offline_reference: str | None = Field(None, max_length=100, description="Cash-book reference (cash payments only)")


class FailedReturnLineOut(BaseModel):
    order_item_id: int
    sku_code: str
    product_name: str
    expected_quantity: int
    sellable_quantity: int
    damaged_quantity: int
    missing_quantity: int
    restocked_quantity: int


class FailedReturnOut(BaseModel):
    id: int
    order_id: int
    order_reference: str
    delivery_id: int
    location_id: int
    driver_user_id: int
    driver_name: str
    status: Literal["awaiting_driver", "at_branch", "refund_pending", "refunded", "closed"]
    decision_note: str
    decided_at: datetime
    driver_returned_at: datetime | None
    inspected_at: datetime | None
    inspection_note: str | None
    refund_method: str | None
    refund_amount_minor: int | None
    refund_request_id: int | None
    offline_refund_reference: str | None
    refunded_at: datetime | None
    currency: str
    payment_method: str
    lines: list[FailedReturnLineOut]
