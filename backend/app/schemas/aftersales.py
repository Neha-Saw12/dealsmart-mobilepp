from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

REASONS = Literal["damaged", "defective", "wrong_item", "not_as_described", "expired", "other"]


class ReviewIn(BaseModel):
    product_id: int
    rating: int = Field(ge=1, le=5)
    title: str | None = Field(None, max_length=120)
    body: str | None = Field(None, max_length=2000)


class ReviewEditIn(BaseModel):
    rating: int | None = Field(None, ge=1, le=5)
    title: str | None = Field(None, max_length=120)
    body: str | None = Field(None, max_length=2000)


class ReviewReportIn(BaseModel):
    reason: Literal["spam", "offensive", "off_topic", "fake", "other"]
    note: str | None = Field(None, max_length=500)


class ModerateIn(BaseModel):
    action: Literal["approve", "reject"]
    note: str | None = Field(None, max_length=500)


class RespondIn(BaseModel):
    response: str = Field(min_length=2, max_length=2000)


class ReviewOut(BaseModel):
    id: int
    product_id: int
    product_name: str | None = None
    rating: int
    title: str | None
    body: str | None
    status: str
    author: str                      # first name only on public listings
    verified_purchase: bool = True
    edit_count: int
    edited_at: datetime | None
    report_count: int | None = None  # staff / author only
    moderation_note: str | None = None
    admin_response: str | None
    responded_at: datetime | None
    created_at: datetime


class ReviewSummaryOut(BaseModel):
    product_id: int
    rating_avg: float | None
    rating_count: int
    distribution: dict[str, int]
    reviews: list[ReviewOut]


class FeedbackIn(BaseModel):
    kind: Literal["feedback", "complaint"]
    category: Literal["delivery", "product_quality", "packaging", "staff", "billing", "other"]
    rating: int | None = Field(None, ge=1, le=5)
    comment: str = Field(min_length=3, max_length=2000)


class FeedbackHandleIn(BaseModel):
    status: Literal["in_progress", "resolved", "closed", "open"] | None = None
    response: str | None = Field(None, max_length=2000)


class FeedbackOut(BaseModel):
    id: int
    order_id: int
    order_number: str
    location_id: int
    customer_name: str | None = None
    kind: str
    category: str
    rating: int | None
    comment: str
    status: str
    admin_response: str | None
    responded_at: datetime | None
    resolved_at: datetime | None
    created_at: datetime


class PolicyIn(BaseModel):
    category_id: int | None = None
    returnable: bool = True
    window_days: int = Field(7, ge=0, le=365)
    requires_images: bool = False
    refund_shipping: Literal["never", "full_return_only"] = "full_return_only"


class PolicyOut(PolicyIn):
    id: int
    category_name: str | None = None
    updated_at: datetime


class EligibilityOut(BaseModel):
    order_item_id: int
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int
    returnable_quantity: int
    eligible: bool
    reason: str | None
    deadline: datetime | None
    requires_images: bool


class ReturnLineIn(BaseModel):
    order_item_id: int
    quantity: int = Field(ge=1)


class ReturnIn(BaseModel):
    items: list[ReturnLineIn] = Field(min_length=1, max_length=100)
    reason: REASONS
    comment: str | None = Field(None, max_length=2000)
    images_base64: list[str] = Field(default_factory=list, max_length=10)


class DecisionIn(BaseModel):
    approve: bool
    note: str = Field(min_length=3, max_length=1000)


class LogisticsIn(BaseModel):
    step: Literal["pickup_scheduled", "in_transit", "received"]
    carrier: str | None = Field(None, max_length=60)
    tracking_ref: str | None = Field(None, max_length=100)
    pickup_date: datetime | None = None


class InspectLineIn(BaseModel):
    return_item_id: int
    accepted_quantity: int = Field(ge=0)
    restock_quantity: int = Field(ge=0)
    condition: Literal["resellable", "damaged", "missing", "used"]
    note: str | None = Field(None, max_length=500)


class InspectIn(BaseModel):
    items: list[InspectLineIn] = Field(min_length=1)


class RefundIn(BaseModel):
    offline_reference: str | None = Field(None, max_length=100)


class ReturnItemOut(BaseModel):
    id: int
    order_item_id: int
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int
    unit_refund_minor: int
    accepted_quantity: int
    restocked_quantity: int
    condition: str | None
    inspection_note: str | None


class ReturnEventOut(BaseModel):
    id: int
    event: str
    from_status: str | None
    to_status: str | None
    actor: str | None
    details: dict
    created_at: datetime


class ReturnOut(BaseModel):
    id: int
    reference: str
    order_id: int
    order_number: str
    customer_id: int
    customer_name: str | None = None
    location_id: int
    status: str
    reason: str
    comment: str | None
    currency: str
    payment_method: str
    items_refund_minor: int
    shipping_refund_minor: int
    refund_method: str | None
    refund_request_id: int | None
    refund_status: str | None
    offline_refund_reference: str | None
    pickup_carrier: str | None
    pickup_tracking_ref: str | None
    pickup_date: datetime | None
    decision_note: str | None
    decided_at: datetime | None
    received_at: datetime | None
    inspected_at: datetime | None
    refunded_at: datetime | None
    created_at: datetime
    items: list[ReturnItemOut] = []
    image_ids: list[int] = []
    events: list[ReturnEventOut] = []


class FeedbackSummaryOut(BaseModel):
    days: int
    reviews: dict[str, int]
    rating_avg: float | None
    rating_distribution: dict[str, int]
    reported_pending: int
    feedback_count: int
    feedback_rating_avg: float | None
    complaints: dict[str, int]
    complaints_by_category: dict[str, int]
    returns: dict[str, int]
    returns_by_reason: dict[str, int]
    refunded: list[dict]
    restocked_units: int
    definitions: dict[str, str]
