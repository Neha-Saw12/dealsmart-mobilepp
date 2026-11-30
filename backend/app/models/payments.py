"""Phase 7B: online payments (Razorpay), refunds, invoices and financial reconciliation.

Money is stored in integer minor units (paise) for provider-facing records; invoices keep Decimal(14,2) snapshots.
No PAN / CVV / card credentials are stored: provider payloads are reduced to ids, amounts, status and method name.
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class AttemptStatus(StrEnum):
    CREATED = "created"          # provider order exists; customer has not paid yet
    AUTHORIZED = "authorized"    # provider authorized funds, capture pending
    CAPTURED = "captured"        # verified capture (terminal success)
    FAILED = "failed"
    EXPIRED = "expired"          # payment window closed or order cancelled before payment


class TxnStatus(StrEnum):
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    FAILED = "failed"


class RefundStatus(StrEnum):
    REQUESTED = "requested"      # awaiting an authorized staff decision (customer cancellation / late capture)
    PENDING = "pending"          # sent to the provider; not complete until the provider confirms
    PROCESSED = "processed"      # provider confirmed
    FAILED = "failed"            # provider rejected; may be retried
    REJECTED = "rejected"        # staff declined the request


class WebhookStatus(StrEnum):
    PENDING = "pending"
    PROCESSED = "processed"
    FAILED = "failed"
    IGNORED = "ignored"          # event type not handled
    UNMATCHED = "unmatched"      # no local payment attempt for the provider order


class InvoiceKind(StrEnum):
    INVOICE = "invoice"
    CREDIT_NOTE = "credit_note"


class ReconKind(StrEnum):
    MISSING_WEBHOOK = "missing_webhook"
    DUPLICATE_EVENT = "duplicate_event"
    DUPLICATE_CAPTURE = "duplicate_capture"
    CAPTURED_ON_CANCELLED = "captured_on_cancelled"
    CAPTURE_WITHOUT_ORDER = "capture_without_order"
    AMOUNT_MISMATCH = "amount_mismatch"
    STATUS_MISMATCH = "status_mismatch"
    REFUND_DISCREPANCY = "refund_discrepancy"


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class PaymentAttempt(TimestampMixin, Base):
    __tablename__ = "payment_attempts"
    __table_args__ = (
        UniqueConstraint("provider", "provider_order_id", name="uq_attempt_provider_order"),
        UniqueConstraint("order_id", "idempotency_key", name="uq_attempt_idempotency"),
        # at most one live attempt per order: no duplicate provider orders for the same payment
        Index("uq_attempt_active", "order_id", unique=True, postgresql_where=text("status IN ('CREATED', 'AUTHORIZED')")),
        CheckConstraint("amount_minor > 0", name="ck_attempt_amount_pos"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    provider_order_id: Mapped[str | None] = mapped_column(String(64))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[AttemptStatus] = mapped_column(_enum(AttemptStatus, 20), default=AttemptStatus.CREATED)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(80))
    failure_reason: Mapped[str | None] = mapped_column(String(300))


class PaymentTransaction(TimestampMixin, Base):
    """One provider payment (Razorpay `pay_...`). A repeated webhook never records it twice (unique id)."""
    __tablename__ = "payment_transactions"
    __table_args__ = (
        UniqueConstraint("provider", "provider_payment_id", name="uq_txn_provider_payment"),
        Index("ix_txn_org_captured_at", "org_id", "captured_at"),
        CheckConstraint("amount_minor > 0", name="ck_txn_amount_pos"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("payment_attempts.id"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    provider_payment_id: Mapped[str] = mapped_column(String(64))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[TxnStatus] = mapped_column(_enum(TxnStatus, 20))
    method: Mapped[str | None] = mapped_column(String(30))            # "upi", "card", ... (no card data)
    failure_code: Mapped[str | None] = mapped_column(String(80))
    failure_reason: Mapped[str | None] = mapped_column(String(300))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # provider lookup / signed webhook
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaymentEvent(Base):
    """Append-only financial audit trail (DB trigger)."""
    __tablename__ = "payment_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    attempt_id: Mapped[int | None] = mapped_column(ForeignKey("payment_attempts.id"))
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("payment_transactions.id"))
    refund_id: Mapped[int | None] = mapped_column(ForeignKey("refund_requests.id"))
    event: Mapped[str] = mapped_column(String(50))
    source: Mapped[str] = mapped_column(String(20))                    # customer | webhook | verify | staff | reconcile | system
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    actor_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PaymentWebhookEvent(Base):
    """Durable inbox of verified provider webhooks. Payload is redacted to ids / amounts / status."""
    __tablename__ = "payment_webhook_events"
    __table_args__ = (UniqueConstraint("provider", "event_id", name="uq_webhook_event"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    event_id: Mapped[str] = mapped_column(String(100))
    event_type: Mapped[str] = mapped_column(String(60))
    provider_order_id: Mapped[str | None] = mapped_column(String(64), index=True)
    provider_payment_id: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[WebhookStatus] = mapped_column(_enum(WebhookStatus, 20), default=WebhookStatus.PENDING)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RefundRequest(TimestampMixin, Base):
    __tablename__ = "refund_requests"
    __table_args__ = (
        UniqueConstraint("org_id", "idempotency_key", name="uq_refund_idempotency"),
        Index("ix_refund_org_processed_at", "org_id", "processed_at"),
        Index("ix_refund_org_updated_at", "org_id", "updated_at"),
        CheckConstraint("amount_minor > 0", name="ck_refund_amount_pos"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("payment_transactions.id"))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[RefundStatus] = mapped_column(_enum(RefundStatus, 20))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    requested_by_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    initiated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    provider_refund_id: Mapped[str | None] = mapped_column(String(64))
    failure_reason: Mapped[str | None] = mapped_column(String(300))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    transactions: Mapped[list["RefundTransaction"]] = relationship(order_by="RefundTransaction.id")


class RefundTransaction(TimestampMixin, Base):
    """One provider refund call. Retries look up the provider by `receipt` first, so a timeout never refunds twice."""
    __tablename__ = "refund_transactions"
    __table_args__ = (
        UniqueConstraint("receipt", name="uq_refund_txn_receipt"),
        UniqueConstraint("provider", "provider_refund_id", name="uq_refund_txn_provider"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    refund_request_id: Mapped[int] = mapped_column(ForeignKey("refund_requests.id"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    receipt: Mapped[str] = mapped_column(String(40))
    provider_refund_id: Mapped[str | None] = mapped_column(String(64))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[RefundStatus] = mapped_column(_enum(RefundStatus, 20))
    failure_reason: Mapped[str | None] = mapped_column(String(300))


class BillingProfile(TimestampMixin, Base):
    """Seller identity printed on invoices. Configured by staff; nothing is invented (GSTIN optional)."""
    __tablename__ = "billing_profiles"
    __table_args__ = (UniqueConstraint("org_id", name="uq_billing_profile_org"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    legal_name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(String(500))
    state: Mapped[str] = mapped_column(String(100))
    gstin: Mapped[str | None] = mapped_column(String(15))
    invoice_prefix: Mapped[str] = mapped_column(String(10))
    credit_note_prefix: Mapped[str] = mapped_column(String(10))
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class InvoiceSequence(Base):
    """Gap-free per-org, per-series, per-financial-year counter (row-locked while issuing)."""
    __tablename__ = "invoice_sequences"
    __table_args__ = (UniqueConstraint("org_id", "series", "fiscal_year", name="uq_invoice_sequence"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    series: Mapped[str] = mapped_column(String(20))
    fiscal_year: Mapped[str] = mapped_column(String(9))        # "2026-27"
    last_number: Mapped[int] = mapped_column(Integer, default=0)


class Invoice(Base):
    """Issued invoice / credit note: an immutable snapshot (append-only trigger; corrections are credit notes)."""
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("org_id", "number", name="uq_invoice_number"),
        Index("uq_invoice_per_order", "order_id", unique=True, postgresql_where=text("kind = 'INVOICE'")),
        Index("uq_credit_note_per_refund", "refund_request_id", unique=True, postgresql_where=text("refund_request_id IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    kind: Mapped[InvoiceKind] = mapped_column(_enum(InvoiceKind, 20))
    number: Mapped[str] = mapped_column(String(40))
    original_invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"))
    refund_request_id: Mapped[int | None] = mapped_column(ForeignKey("refund_requests.id"))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    issued_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    seller: Mapped[dict] = mapped_column(JSON)
    buyer: Mapped[dict] = mapped_column(JSON)
    prices_include_tax: Mapped[bool]
    currency: Mapped[str] = mapped_column(String(3))
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    tax_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    delivery_fee: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    grand_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    tax_breakdown: Mapped[list] = mapped_column(JSON)          # [{rate_pct, taxable, tax}]
    payment_reference: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(String(500))
    items: Mapped[list["InvoiceItem"]] = relationship(order_by="InvoiceItem.id")


class InvoiceItem(Base):
    __tablename__ = "invoice_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    sku_code: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    tax_rate_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    line_subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    line_tax: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))


class ReconciliationRecord(Base):
    """A discrepancy found by reconciliation, for authorized review. Never auto-corrects balances."""
    __tablename__ = "financial_reconciliation_records"
    __table_args__ = (
        Index("uq_recon_open", "org_id", "dedup_key", unique=True, postgresql_where=text("resolved_at IS NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    kind: Mapped[ReconKind] = mapped_column(_enum(ReconKind, 30))
    dedup_key: Mapped[str] = mapped_column(String(150))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    attempt_id: Mapped[int | None] = mapped_column(ForeignKey("payment_attempts.id"))
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("payment_transactions.id"))
    refund_id: Mapped[int | None] = mapped_column(ForeignKey("refund_requests.id"))
    expected_minor: Mapped[int | None] = mapped_column(BigInteger)
    actual_minor: Mapped[int | None] = mapped_column(BigInteger)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolution: Mapped[str | None] = mapped_column(String(500))
