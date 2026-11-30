"""Phase 2: Product Subscriptions & Recurring Delivery Plans.

Supports recurring product delivery for groceries and household essentials:
- Frequencies: Daily, Weekly, Fortnightly, Monthly
- Configurable items and quantities
- Preferred delivery windows
- Pause, resume, and skip upcoming delivery
- Calendar generation and server-authoritative order placement
- Substitution preference on unavailable products
- Strict separation from prepaid fixed-term memberships
- Transparent, non-silent payment policies
"""
from datetime import date
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Date, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin


class SubscriptionFrequency(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    FORTNIGHTLY = "fortnightly"
    MONTHLY = "monthly"


class ProductSubStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class DeliveryScheduleStatus(StrEnum):
    SCHEDULED = "scheduled"
    SKIPPED = "skipped"
    ORDER_CREATED = "order_created"
    FAILED = "failed"
    CANCELLED = "cancelled"


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class ProductSubscription(TimestampMixin, Base):
    """Recurring product delivery plan for a customer or household."""
    __tablename__ = "product_subscriptions"
    __table_args__ = (
        CheckConstraint("delivery_day_of_week IS NULL OR (delivery_day_of_week >= 0 AND delivery_day_of_week <= 6)",
                        name="ck_sub_delivery_day_of_week"),
        CheckConstraint("delivery_day_of_month IS NULL OR (delivery_day_of_month >= 1 AND delivery_day_of_month <= 28)",
                        name="ck_sub_delivery_day_of_month"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("households.id", ondelete="SET NULL"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    delivery_address_id: Mapped[int | None] = mapped_column(ForeignKey("customer_addresses.id", ondelete="SET NULL"))
    delivery_address_snapshot: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[ProductSubStatus] = mapped_column(_enum(ProductSubStatus, 20), default=ProductSubStatus.ACTIVE)
    frequency: Mapped[SubscriptionFrequency] = mapped_column(_enum(SubscriptionFrequency, 20), default=SubscriptionFrequency.WEEKLY)
    delivery_day_of_week: Mapped[int | None] = mapped_column(Integer)   # 0=Monday .. 6=Sunday
    delivery_day_of_month: Mapped[int | None] = mapped_column(Integer)  # 1..28 for monthly
    preferred_time_window: Mapped[str] = mapped_column(String(40), default="07:00-09:00", server_default="07:00-09:00")
    payment_method: Mapped[str] = mapped_column(String(30), default="cash_on_delivery", server_default="cash_on_delivery")
    payment_mandate_id: Mapped[str | None] = mapped_column(String(100))
    allow_substitutions: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    notes: Mapped[str | None] = mapped_column(String(500))
    next_delivery_date: Mapped[date | None] = mapped_column(Date, index=True)
    paused_until: Mapped[date | None] = mapped_column(Date)

    items: Mapped[list["ProductSubscriptionItem"]] = relationship(
        "ProductSubscriptionItem", back_populates="subscription", cascade="all, delete-orphan", order_by="ProductSubscriptionItem.id"
    )
    deliveries: Mapped[list["ProductSubscriptionDelivery"]] = relationship(
        "ProductSubscriptionDelivery", back_populates="subscription", cascade="all, delete-orphan", order_by="ProductSubscriptionDelivery.scheduled_date"
    )


class ProductSubscriptionItem(TimestampMixin, Base):
    """Items included in the recurring delivery."""
    __tablename__ = "product_subscription_items"
    __table_args__ = (
        UniqueConstraint("subscription_id", "sku_id", name="uq_product_sub_item_sku"),
        CheckConstraint("quantity > 0 AND quantity <= 100", name="ck_product_sub_item_qty"),
        CheckConstraint("estimated_unit_price >= 0", name="ck_product_sub_item_price"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("product_subscriptions.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    estimated_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))

    subscription: Mapped["ProductSubscription"] = relationship("ProductSubscription", back_populates="items")


class ProductSubscriptionDelivery(TimestampMixin, Base):
    """Scheduled and fulfilled delivery runs for a product subscription."""
    __tablename__ = "product_subscription_deliveries"
    __table_args__ = (
        UniqueConstraint("subscription_id", "scheduled_date", name="uq_product_sub_delivery_date"),
        Index("ix_product_sub_deliveries_date_status", "scheduled_date", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("product_subscriptions.id", ondelete="CASCADE"), index=True)
    scheduled_date: Mapped[date] = mapped_column(Date)
    status: Mapped[DeliveryScheduleStatus] = mapped_column(_enum(DeliveryScheduleStatus, 30), default=DeliveryScheduleStatus.SCHEDULED)
    skip_reason: Mapped[str | None] = mapped_column(String(200))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"), index=True)
    failure_reason: Mapped[str | None] = mapped_column(String(300))

    subscription: Mapped["ProductSubscription"] = relationship("ProductSubscription", back_populates="deliveries")
