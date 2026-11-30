"""Customer account recovery / verification codes, customer notifications and devices, support tickets."""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class AuthCodePurpose(StrEnum):
    PASSWORD_RESET = "password_reset"
    EMAIL_VERIFY = "email_verify"
    REGISTRATION = "registration"     # completes sign-up (proves the mailbox before the account can sign in)


class CustomerAuthCode(Base):
    """One-time code (stored as a salted hash only). Single use (used_at), short-lived (expires_at), attempt-limited."""
    __tablename__ = "customer_auth_codes"
    __table_args__ = (Index("ix_customer_auth_codes_customer_purpose", "customer_id", "purpose"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    purpose: Mapped[AuthCodePurpose] = mapped_column(_enum(AuthCodePurpose, 30))
    code_hash: Mapped[str] = mapped_column(String(120))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomerNotification(Base):
    """Customer inbox entry, written in the same transaction as the business change. dedup_key = exactly once."""
    __tablename__ = "customer_notifications"
    __table_args__ = (
        UniqueConstraint("customer_id", "dedup_key", name="uq_customer_notifications_dedup"),
        Index("ix_customer_notifications_inbox", "customer_id", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(1000))
    data: Mapped[dict] = mapped_column(JSON, default=dict)      # ids only (order_id, return_id, ticket_id ...), never PII
    dedup_key: Mapped[str] = mapped_column(String(200))
    push_status: Mapped[str] = mapped_column(String(30), default="pending")   # pending | sent | no_devices | not_configured | failed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerDevice(TimestampMixin, Base):
    """Push token of an app install (FCM). A token belongs to one customer at a time (re-registration moves it)."""
    __tablename__ = "customer_devices"
    __table_args__ = (UniqueConstraint("token", name="uq_customer_devices_token"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(10))           # android | ios
    token: Mapped[str] = mapped_column(String(4096))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TicketStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    AWAITING_CUSTOMER = "awaiting_customer"
    RESOLVED = "resolved"
    CLOSED = "closed"


class TicketCategory(StrEnum):
    ORDER = "order"
    PAYMENT = "payment"
    DELIVERY = "delivery"
    RETURN_REFUND = "return_refund"
    MEMBERSHIP = "membership"
    ACCOUNT = "account"
    PRODUCT = "product"
    OTHER = "other"


class SupportTicket(TimestampMixin, Base):
    __tablename__ = "support_tickets"
    __table_args__ = (
        UniqueConstraint("org_id", "reference", name="uq_support_ticket_reference"),
        UniqueConstraint("customer_id", "idempotency_key", name="uq_support_ticket_idempotency"),
        Index("ix_support_tickets_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    reference: Mapped[str] = mapped_column(String(30))
    category: Mapped[TicketCategory] = mapped_column(_enum(TicketCategory, 20))
    subject: Mapped[str] = mapped_column(String(200))
    status: Mapped[TicketStatus] = mapped_column(_enum(TicketStatus, 20), default=TicketStatus.OPEN)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"), index=True)   # from the order: staff scope
    pos_sale_id: Mapped[int | None] = mapped_column(ForeignKey("pos_sales.id"), index=True)   # store / mobile-store receipt
    assigned_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    last_customer_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_staff_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SupportMessage(Base):
    """Conversation entry (append-only, DB trigger). internal=True: staff note, never shown to the customer."""
    __tablename__ = "support_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("support_tickets.id"), index=True)
    author_type: Mapped[str] = mapped_column(String(10))       # customer | staff | system
    author_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    author_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    body: Mapped[str] = mapped_column(Text)
    internal: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
