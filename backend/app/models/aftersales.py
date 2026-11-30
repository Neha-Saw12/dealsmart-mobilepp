"""Feedback & returns: verified-purchase product reviews, order feedback / complaints, return policies and return requests.

Returns are a separate record from orders (orders keep their fulfilment history untouched). Money is in integer minor
units like Phase 7B; refunds for online payments reuse Phase 7B `refund_requests` (provider-confirmed), cash refunds are
recorded by authorized staff with a cash-book reference. Accepted returned stock goes back through the inventory ledger.
"""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


# --- feedback -----------------------------------------------------------------------------------------------------------

class ReviewStatus(StrEnum):
    PUBLISHED = "published"
    PENDING = "pending"        # awaiting moderation (pre-moderation, or hidden after reports)
    REJECTED = "rejected"
    REMOVED = "removed"        # removed by the customer


class ProductReview(TimestampMixin, Base):
    __tablename__ = "product_reviews"
    __table_args__ = (
        UniqueConstraint("customer_id", "product_id", name="uq_review_customer_product"),   # one review per product per customer
        CheckConstraint("rating BETWEEN 1 AND 5", name="ck_review_rating"),
        Index("ix_reviews_product_status", "product_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))          # the delivered order proving the purchase
    rating: Mapped[int] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(120))
    body: Mapped[str | None] = mapped_column(Text)
    status: Mapped[ReviewStatus] = mapped_column(_enum(ReviewStatus, 20))
    edit_count: Mapped[int] = mapped_column(Integer, default=0)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_count: Mapped[int] = mapped_column(Integer, default=0)
    moderation_note: Mapped[str | None] = mapped_column(String(500))
    moderated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    moderated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    admin_response: Mapped[str | None] = mapped_column(String(2000))
    responded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReviewReport(Base):
    __tablename__ = "review_reports"
    __table_args__ = (UniqueConstraint("review_id", "reporter_customer_id", name="uq_review_report_once"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("product_reviews.id", ondelete="CASCADE"), index=True)
    reporter_customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    reason: Mapped[str] = mapped_column(String(30))       # spam | offensive | off_topic | fake | other
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FeedbackKind(StrEnum):
    FEEDBACK = "feedback"      # rating + comment about an order (one per order)
    COMPLAINT = "complaint"    # a problem that needs handling (one open complaint per order)


class FeedbackStatus(StrEnum):
    RECEIVED = "received"      # plain feedback
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


class OrderFeedback(TimestampMixin, Base):
    __tablename__ = "order_feedback"
    __table_args__ = (
        Index("uq_order_feedback_once", "order_id", unique=True, postgresql_where=text("kind = 'FEEDBACK'")),
        Index("uq_order_complaint_open", "order_id", unique=True, postgresql_where=text("kind = 'COMPLAINT' AND status IN ('OPEN', 'IN_PROGRESS')")),
        CheckConstraint("rating IS NULL OR rating BETWEEN 1 AND 5", name="ck_feedback_rating"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    kind: Mapped[FeedbackKind] = mapped_column(_enum(FeedbackKind, 20))
    category: Mapped[str] = mapped_column(String(30))     # delivery | product_quality | packaging | staff | billing | other
    rating: Mapped[int | None] = mapped_column(Integer)
    comment: Mapped[str] = mapped_column(String(2000))
    status: Mapped[FeedbackStatus] = mapped_column(_enum(FeedbackStatus, 20))
    admin_response: Mapped[str | None] = mapped_column(String(2000))
    responded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- returns ------------------------------------------------------------------------------------------------------------

class ReturnPolicy(TimestampMixin, Base):
    """Org default (category_id NULL) or a category-specific override (most specific category wins)."""
    __tablename__ = "return_policies"
    __table_args__ = (
        Index("uq_return_policy_scope", "org_id", text("coalesce(category_id, 0)"), unique=True),
        CheckConstraint("window_days >= 0 AND window_days <= 365", name="ck_return_window"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    returnable: Mapped[bool] = mapped_column(Boolean, default=True)
    window_days: Mapped[int] = mapped_column(Integer, default=7)
    requires_images: Mapped[bool] = mapped_column(Boolean, default=False)
    refund_shipping: Mapped[str] = mapped_column(String(20), default="full_return_only")   # never | full_return_only
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class ReturnStatus(StrEnum):
    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    PICKUP_SCHEDULED = "pickup_scheduled"
    IN_TRANSIT = "in_transit"
    RECEIVED = "received"
    INSPECTED = "inspected"
    REFUND_PENDING = "refund_pending"
    REFUNDED = "refunded"
    CLOSED = "closed"          # inspected with nothing refundable, or refund settled offline
    CANCELLED = "cancelled"    # withdrawn by the customer before approval


RETURN_TRANSITIONS: dict[ReturnStatus, set[ReturnStatus]] = {
    ReturnStatus.REQUESTED: {ReturnStatus.APPROVED, ReturnStatus.REJECTED, ReturnStatus.CANCELLED},
    ReturnStatus.APPROVED: {ReturnStatus.PICKUP_SCHEDULED, ReturnStatus.IN_TRANSIT, ReturnStatus.RECEIVED, ReturnStatus.CANCELLED},
    ReturnStatus.PICKUP_SCHEDULED: {ReturnStatus.IN_TRANSIT, ReturnStatus.RECEIVED},
    ReturnStatus.IN_TRANSIT: {ReturnStatus.RECEIVED},
    ReturnStatus.RECEIVED: {ReturnStatus.INSPECTED},
    ReturnStatus.INSPECTED: {ReturnStatus.REFUND_PENDING, ReturnStatus.REFUNDED, ReturnStatus.CLOSED},
    ReturnStatus.REFUND_PENDING: {ReturnStatus.REFUNDED},
    ReturnStatus.REFUNDED: set(), ReturnStatus.CLOSED: set(), ReturnStatus.REJECTED: set(), ReturnStatus.CANCELLED: set(),
}
OPEN_RETURN = (ReturnStatus.REQUESTED, ReturnStatus.APPROVED, ReturnStatus.PICKUP_SCHEDULED, ReturnStatus.IN_TRANSIT,
               ReturnStatus.RECEIVED, ReturnStatus.INSPECTED, ReturnStatus.REFUND_PENDING)


class ReturnRequest(TimestampMixin, Base):
    __tablename__ = "return_requests"
    __table_args__ = (
        UniqueConstraint("org_id", "reference", name="uq_return_reference"),
        UniqueConstraint("customer_id", "idempotency_key", name="uq_return_idempotency"),
        Index("ix_returns_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    reference: Mapped[str] = mapped_column(String(30))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    status: Mapped[ReturnStatus] = mapped_column(_enum(ReturnStatus, 20))
    reason: Mapped[str] = mapped_column(String(30))       # damaged | defective | wrong_item | not_as_described | expired | other
    comment: Mapped[str | None] = mapped_column(String(2000))
    currency: Mapped[str] = mapped_column(String(3))
    items_refund_minor: Mapped[int] = mapped_column(BigInteger, default=0)     # computed after inspection (accepted units)
    shipping_refund_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    refund_method: Mapped[str | None] = mapped_column(String(20))              # online_provider | cash_offline
    refund_request_id: Mapped[int | None] = mapped_column(ForeignKey("refund_requests.id"))   # Phase 7B refund (online)
    offline_refund_reference: Mapped[str | None] = mapped_column(String(100))
    pickup_carrier: Mapped[str | None] = mapped_column(String(60))
    pickup_tracking_ref: Mapped[str | None] = mapped_column(String(100))
    pickup_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(1000))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inspected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=0)


class ReturnItem(Base):
    __tablename__ = "return_items"
    __table_args__ = (
        UniqueConstraint("return_id", "order_item_id", name="uq_return_item_line"),
        CheckConstraint("quantity > 0 AND accepted_quantity >= 0 AND accepted_quantity <= quantity AND restocked_quantity >= 0 "
                        "AND restocked_quantity <= accepted_quantity", name="ck_return_item_qty"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    return_id: Mapped[int] = mapped_column(ForeignKey("return_requests.id", ondelete="CASCADE"), index=True)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("order_items.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    sku_code: Mapped[str] = mapped_column(String(100))
    product_name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_refund_minor: Mapped[int] = mapped_column(BigInteger)        # line_total / quantity snapshot (incl. tax)
    accepted_quantity: Mapped[int] = mapped_column(Integer, default=0)  # refundable after inspection
    restocked_quantity: Mapped[int] = mapped_column(Integer, default=0)  # back to sellable stock (subset of accepted)
    condition: Mapped[str | None] = mapped_column(String(20))           # resellable | damaged | missing
    inspection_note: Mapped[str | None] = mapped_column(String(500))


class ReturnImage(Base):
    __tablename__ = "return_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    return_id: Mapped[int] = mapped_column(ForeignKey("return_requests.id", ondelete="CASCADE"), index=True)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True)
    thumb_key: Mapped[str] = mapped_column(String(200), unique=True)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ReturnEvent(Base):
    """Append-only return history (DB trigger)."""
    __tablename__ = "return_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    return_id: Mapped[int] = mapped_column(ForeignKey("return_requests.id"), index=True)
    event: Mapped[str] = mapped_column(String(40))
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    actor_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
