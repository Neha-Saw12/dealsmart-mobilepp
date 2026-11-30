"""Phase 7A: customers, carts, branch commerce settings, orders, order events and exceptions.

Customer orders are a separate business record from Phase 3 stock transfers; they share only the inventory ledger
(reserve / release / order_fulfilled movements with reference_type="customer_order").
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class CustomerStatus(StrEnum):
    PENDING = "pending"       # registered, e-mail not yet confirmed with the registration code: cannot sign in
    ACTIVE = "active"
    SUSPENDED = "suspended"


class FulfillmentType(StrEnum):
    DELIVERY = "delivery"
    PICKUP = "pickup"


class OrderChannel(StrEnum):
    ONLINE = "online"        # Customer self-service web/mobile
    WHATSAPP = "whatsapp"    # Phase 4 WhatsApp Business commerce
    STORE_POS = "store_pos"  # Physical store register checkout


class PaymentMethod(StrEnum):
    CASH_ON_DELIVERY = "cash_on_delivery"
    PAY_AT_PICKUP = "pay_at_pickup"
    ONLINE = "online"                    # Phase 7B: Razorpay; PAID only after provider-verified capture


class PaymentStatus(StrEnum):
    PENDING = "pending"
    AUTHORIZED = "authorized"            # online: provider authorized, capture pending
    PAID = "paid"                        # cash recorded by staff, or provider-verified capture
    FAILED = "failed"                    # online: latest attempt failed (customer may retry)
    CANCELLED = "cancelled"
    REFUND_PENDING = "refund_pending"    # a refund was sent to the provider and is not yet confirmed
    REFUNDED = "refunded"
    PARTIALLY_REFUNDED = "partially_refunded"


class OrderStatus(StrEnum):
    PLACED = "placed"
    CONFIRMED = "confirmed"
    PICKING = "picking"
    PACKED = "packed"
    READY_FOR_DISPATCH = "ready_for_dispatch"   # for pickup orders: ready for collection
    DISPATCHED = "dispatched"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"                     # for pickup orders: collected
    CANCELLED = "cancelled"
    EXCEPTION = "exception"


class OrderExceptionKind(StrEnum):
    INSUFFICIENT_STOCK = "insufficient_stock"
    PACKING_DISCREPANCY = "packing_discrepancy"
    CANCELLATION_REQUEST = "cancellation_request"
    FULFILLMENT_FAILURE = "fulfillment_failure"
    DELIVERY_FAILED = "delivery_failed"


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class Customer(TimestampMixin, Base):
    """Customer identity: separate table, separate token kind, never a staff role."""
    __tablename__ = "customers"
    __table_args__ = (UniqueConstraint("org_id", "email", name="uq_customer_email"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(30))
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)   # set by the sign-up code (or the verification code)
    phone_verified: Mapped[bool] = mapped_column(Boolean, default=False)   # no SMS provider yet
    password_hash: Mapped[str] = mapped_column(String(255))
    status: Mapped[CustomerStatus] = mapped_column(_enum(CustomerStatus, 20), default=CustomerStatus.ACTIVE)
    # bumped on password reset / change and "sign out everywhere": every older customer token stops working
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerAddress(TimestampMixin, Base):
    __tablename__ = "customer_addresses"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(40))
    recipient_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(30))
    line1: Mapped[str] = mapped_column(String(200))
    line2: Mapped[str | None] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100))
    state: Mapped[str] = mapped_column(String(100))
    postal_code: Mapped[str] = mapped_column(String(12))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)       # kept for order snapshots / history


class BranchCommerceSettings(TimestampMixin, Base):
    """Commercial configuration per selling branch. Missing / disabled settings block checkout (no invented fees)."""
    __tablename__ = "branch_commerce_settings"
    __table_args__ = (
        UniqueConstraint("location_id", name="uq_commerce_settings_location"),
        CheckConstraint("delivery_fee IS NULL OR delivery_fee >= 0", name="ck_commerce_fee_nonneg"),
        CheckConstraint("min_order_value IS NULL OR min_order_value >= 0", name="ck_commerce_min_nonneg"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    online_orders_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    pickup_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    delivery_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    delivery_fee: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))     # required when delivery is enabled
    serviceable_postal_codes: Mapped[list] = mapped_column(JSON, default=list)
    min_order_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    prices_include_tax: Mapped[bool] = mapped_column(Boolean)                # explicit tax policy, no default
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    online_payments_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")   # Phase 7B
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class Cart(TimestampMixin, Base):
    __tablename__ = "carts"
    __table_args__ = (UniqueConstraint("customer_id", name="uq_cart_customer"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    items: Mapped[list["CartItem"]] = relationship(order_by="CartItem.id", cascade="all, delete-orphan")


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "sku_id", name="uq_cart_item_sku"),
        CheckConstraint("quantity > 0 AND quantity <= 1000", name="ck_cart_item_qty"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    cart_id: Mapped[int] = mapped_column(ForeignKey("carts.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("org_id", "reference", name="uq_order_reference"),
        UniqueConstraint("org_id", "customer_id", "idempotency_key", name="uq_order_idempotency"),
        Index("ix_orders_org_location_status", "org_id", "location_id", "status"),
        Index("ix_orders_org_paid_at", "org_id", "paid_at"),            # Phase 7C: recognized-sales range scans
        Index("ix_orders_org_created_at", "org_id", "created_at"),
        Index("ix_orders_org_updated_at", "org_id", "updated_at"),      # report cache data version (max per org)
        CheckConstraint("grand_total >= 0 AND subtotal >= 0 AND tax_total >= 0 AND delivery_fee >= 0 AND discount_total >= 0",
                        name="ck_order_amounts_nonneg"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    reference: Mapped[str] = mapped_column(String(30))
    channel: Mapped[OrderChannel] = mapped_column(_enum(OrderChannel, 20))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    fulfillment_type: Mapped[FulfillmentType] = mapped_column(_enum(FulfillmentType, 20))
    delivery_address: Mapped[dict | None] = mapped_column(JSON)              # snapshot at checkout
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    tax_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    discount_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0))
    delivery_fee: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    grand_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    prices_include_tax: Mapped[bool] = mapped_column(Boolean)
    payment_method: Mapped[PaymentMethod] = mapped_column(_enum(PaymentMethod, 30))
    payment_status: Mapped[PaymentStatus] = mapped_column(_enum(PaymentStatus, 30), default=PaymentStatus.PENDING)
    payment_reference: Mapped[str | None] = mapped_column(String(100))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refund_required: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[OrderStatus] = mapped_column(_enum(OrderStatus, 30), default=OrderStatus.PLACED)
    status_before_exception: Mapped[OrderStatus | None] = mapped_column(_enum(OrderStatus, 30))
    reservation_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reservation_state: Mapped[str] = mapped_column(String(20), default="reserved")   # reserved | released | fulfilled
    customer_note: Mapped[str | None] = mapped_column(String(500))
    cancel_reason: Mapped[str | None] = mapped_column(String(500))
    cancelled_by_customer: Mapped[bool] = mapped_column(Boolean, default=False)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=0)
    # membership benefit applied at checkout (snapshot; validated by the server, never by the client)
    membership_subscription_id: Mapped[int | None] = mapped_column(ForeignKey("customer_subscriptions.id"))
    membership_benefit: Mapped[dict | None] = mapped_column(JSON)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("households.id", ondelete="SET NULL"), index=True)
    subscription_id: Mapped[int | None] = mapped_column(ForeignKey("product_subscriptions.id", ondelete="SET NULL"), index=True)
    items: Mapped[list["OrderItem"]] = relationship(order_by="OrderItem.id", cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        UniqueConstraint("order_id", "sku_id", name="uq_order_item_sku"),
        CheckConstraint("quantity > 0 AND picked_quantity >= 0 AND picked_quantity <= quantity", name="ck_order_item_qty"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    sku_code: Mapped[str] = mapped_column(String(100))
    product_name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    tax_rate_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    line_subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    line_tax: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    line_discount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0))
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    picked_quantity: Mapped[int] = mapped_column(Integer, default=0)
    attributed_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"))
    item_notes: Mapped[str | None] = mapped_column(String(200))


class OrderStatusEvent(Base):
    """Append-only order history (DB trigger): every status / payment / reservation change with actor."""
    __tablename__ = "order_status_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    event: Mapped[str] = mapped_column(String(40))
    from_status: Mapped[str | None] = mapped_column(String(30))
    to_status: Mapped[str | None] = mapped_column(String(30))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    actor_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OrderException(Base):
    __tablename__ = "order_exceptions"
    __table_args__ = (Index("ix_order_exceptions_open", "org_id", "resolved_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    kind: Mapped[OrderExceptionKind] = mapped_column(_enum(OrderExceptionKind, 30))
    note: Mapped[str] = mapped_column(String(1000))
    raised_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    raised_by_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(String(500))


class CustomerProductView(Base):
    """Customer product view history (strictly isolated by customer & org, capped, no PII)."""
    __tablename__ = "customer_product_views"
    __table_args__ = (
        Index("ix_cust_prod_views_cust_time", "customer_id", "viewed_at"),
        Index("ix_cust_prod_views_cust_prod", "customer_id", "product_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    viewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


