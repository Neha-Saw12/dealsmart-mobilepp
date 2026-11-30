"""Customer memberships: prepaid fixed-term subscriptions (1 / 3 / 6 / 12 months) with manual renewal.

Commercial terms (price, tax, duration, benefits) are snapshotted on each subscription, so editing a plan never changes
existing memberships unless an authorized admin migrates them. Money is in integer minor units, like Phase 7B.
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow

DURATIONS = (1, 3, 6, 12)


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class PlanStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    INACTIVE = "inactive"


class BenefitKind(StrEnum):
    FREE_DELIVERY = "free_delivery"            # enforced at checkout (delivery fee waived, optional minimum subtotal)
    MEMBER_OFFER = "member_offer"              # informational: no offers engine yet
    LOYALTY = "loyalty"                        # informational: no loyalty ledger yet
    PRIORITY_PROMOTIONS = "priority_promotions"  # informational
    CATEGORY_BENEFIT = "category_benefit"      # informational: category pricing rules not implemented


ENFORCED_BENEFITS = {BenefitKind.FREE_DELIVERY}


class SubscriptionStatus(StrEnum):
    PENDING_PAYMENT = "pending_payment"
    ACTIVE = "active"
    PAST_DUE = "past_due"          # term ended; inside the plan's grace period; renewal not yet paid; no benefits
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    SUSPENDED = "suspended"        # admin hold; no benefits


LIVE = (SubscriptionStatus.PENDING_PAYMENT, SubscriptionStatus.ACTIVE, SubscriptionStatus.PAST_DUE, SubscriptionStatus.SUSPENDED)

TRANSITIONS: dict[SubscriptionStatus, set[SubscriptionStatus]] = {
    SubscriptionStatus.PENDING_PAYMENT: {SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED},
    SubscriptionStatus.ACTIVE: {SubscriptionStatus.PAST_DUE, SubscriptionStatus.EXPIRED, SubscriptionStatus.CANCELLED, SubscriptionStatus.SUSPENDED},
    SubscriptionStatus.PAST_DUE: {SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED, SubscriptionStatus.CANCELLED},
    SubscriptionStatus.SUSPENDED: {SubscriptionStatus.ACTIVE, SubscriptionStatus.CANCELLED},
    SubscriptionStatus.EXPIRED: set(),
    SubscriptionStatus.CANCELLED: set(),
}


class SubscriptionPlan(TimestampMixin, Base):
    __tablename__ = "subscription_plans"
    __table_args__ = (
        UniqueConstraint("org_id", "code", name="uq_plan_code"),
        CheckConstraint("duration_months IN (1, 3, 6, 12)", name="ck_plan_duration"),
        CheckConstraint("price >= 0", name="ck_plan_price"),
        CheckConstraint("grace_days >= 0 AND grace_days <= 60 AND refund_window_days >= 0 AND refund_window_days <= 60", name="ck_plan_days"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    duration_months: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    tax_rate_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal(0))
    prices_include_tax: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[PlanStatus] = mapped_column(_enum(PlanStatus, 20), default=PlanStatus.DRAFT)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    grace_days: Mapped[int] = mapped_column(Integer, default=0)
    refund_window_days: Mapped[int] = mapped_column(Integer, default=0)   # full refund on immediate cancellation within N days
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class PlanBenefit(Base):
    __tablename__ = "plan_benefits"
    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("subscription_plans.id", ondelete="CASCADE"), index=True)
    kind: Mapped[BenefitKind] = mapped_column(_enum(BenefitKind, 30))
    title: Mapped[str] = mapped_column(String(120))
    config: Mapped[dict] = mapped_column(JSON, default=dict)   # free_delivery: {"min_order_value": "199.00"}


class CustomerSubscription(TimestampMixin, Base):
    __tablename__ = "customer_subscriptions"
    __table_args__ = (
        # one live membership per customer: no overlapping entitlements
        Index("uq_subscription_live", "customer_id", unique=True,
              postgresql_where=text("status IN ('PENDING_PAYMENT', 'ACTIVE', 'PAST_DUE', 'SUSPENDED')")),
        Index("ix_subscriptions_org_status", "org_id", "status", "current_period_end"),
        UniqueConstraint("customer_id", "idempotency_key", name="uq_subscription_idempotency"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("subscription_plans.id"), index=True)
    status: Mapped[SubscriptionStatus] = mapped_column(_enum(SubscriptionStatus, 20))
    # commercial snapshot (unchanged by plan edits unless migrated by an authorized admin)
    plan_name: Mapped[str] = mapped_column(String(120))
    duration_months: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    price_minor: Mapped[int] = mapped_column(BigInteger)        # amount charged per term (tax included)
    tax_minor: Mapped[int] = mapped_column(BigInteger)
    tax_rate_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    grace_days: Mapped[int] = mapped_column(Integer)
    refund_window_days: Mapped[int] = mapped_column(Integer)
    benefits: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    cancellation_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel_reason: Mapped[str | None] = mapped_column(String(500))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminder_sent_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # period_end already reminded
    renewals: Mapped[int] = mapped_column(Integer, default=0)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=0)


class SubscriptionEntitlement(Base):
    """Benefits granted for one paid term. Checked together with the subscription status (ACTIVE only)."""
    __tablename__ = "subscription_entitlements"
    __table_args__ = (Index("ix_entitlements_active", "subscription_id", "kind", "valid_until"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    subscription_id: Mapped[int] = mapped_column(ForeignKey("customer_subscriptions.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("subscription_payments.id"))
    kind: Mapped[BenefitKind] = mapped_column(_enum(BenefitKind, 30))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SubPaymentStatus(StrEnum):
    CREATED = "created"
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    FAILED = "failed"
    EXPIRED = "expired"


class SubscriptionPayment(TimestampMixin, Base):
    """One prepaid term (initial or renewal) paid through Razorpay Orders. Same verification rules as Phase 7B."""
    __tablename__ = "subscription_payments"
    __table_args__ = (
        UniqueConstraint("provider", "provider_order_id", name="uq_sub_payment_provider_order"),
        UniqueConstraint("provider", "provider_payment_id", name="uq_sub_payment_provider_payment"),
        UniqueConstraint("subscription_id", "idempotency_key", name="uq_sub_payment_idempotency"),
        Index("uq_sub_payment_live", "subscription_id", unique=True, postgresql_where=text("status IN ('CREATED', 'AUTHORIZED')")),
        CheckConstraint("amount_minor > 0", name="ck_sub_payment_amount"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("customer_subscriptions.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    kind: Mapped[str] = mapped_column(String(10))                     # initial | renewal
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    provider: Mapped[str] = mapped_column(String(20))
    provider_order_id: Mapped[str | None] = mapped_column(String(64))
    provider_payment_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[SubPaymentStatus] = mapped_column(_enum(SubPaymentStatus, 20))
    method: Mapped[str | None] = mapped_column(String(30))
    failure_code: Mapped[str | None] = mapped_column(String(80))
    failure_reason: Mapped[str | None] = mapped_column(String(300))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # term granted (exactly once)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SubscriptionRefund(TimestampMixin, Base):
    __tablename__ = "subscription_refunds"
    __table_args__ = (UniqueConstraint("receipt", name="uq_sub_refund_receipt"), CheckConstraint("amount_minor > 0", name="ck_sub_refund_amount"))
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("customer_subscriptions.id"), index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("subscription_payments.id"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20))          # requested | pending | processed | failed | rejected
    receipt: Mapped[str] = mapped_column(String(40))
    provider_refund_id: Mapped[str | None] = mapped_column(String(64))
    failure_reason: Mapped[str | None] = mapped_column(String(300))
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SubscriptionEvent(Base):
    """Append-only lifecycle history (DB trigger)."""
    __tablename__ = "subscription_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("customer_subscriptions.id"), index=True)
    event: Mapped[str] = mapped_column(String(50))
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(20))        # customer | staff | webhook | verify | system
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    actor_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
