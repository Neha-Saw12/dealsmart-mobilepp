"""Phase 4: WhatsApp Business Commerce Models.

Stores consent, conversation sessions, message events, account linking,
and outbound retry queues for the official WhatsApp Business Platform.
"""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    JSON, Boolean, DateTime, Enum, ForeignKey, Index, Integer, String, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class WhatsAppConsentStatus(StrEnum):
    OPTED_IN = "opted_in"
    OPTED_OUT = "opted_out"
    BLOCKED = "blocked"


class WhatsAppSessionState(StrEnum):
    IDLE = "idle"
    BROWSING = "browsing"
    SEARCHING = "searching"
    VIEWING_PRODUCT = "viewing_product"
    CART = "cart"
    ADDRESS_SELECTION = "address_selection"
    CHECKOUT = "checkout"
    ORDER_TRACKING = "order_tracking"
    FAMILY_CONTRIBUTION = "family_contribution"
    SUPPORT = "support"


class WhatsAppMessageDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class WhatsAppMessageStatus(StrEnum):
    RECEIVED = "received"
    PROCESSED = "processed"
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class WhatsAppConsent(TimestampMixin, Base):
    """Explicit customer consent and opt-in / opt-out management."""
    __tablename__ = "whatsapp_consents"
    __table_args__ = (
        UniqueConstraint("org_id", "phone_number", name="uq_whatsapp_consent_org_phone"),
        Index("ix_whatsapp_consents_phone", "phone_number"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    phone_number: Mapped[str] = mapped_column(String(30))
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), index=True)
    opt_in: Mapped[bool] = mapped_column(Boolean, default=True)
    opt_in_source: Mapped[str] = mapped_column(String(50), default="whatsapp_inbound")
    opt_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow)
    opt_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[WhatsAppConsentStatus] = mapped_column(_enum(WhatsAppConsentStatus, 20), default=WhatsAppConsentStatus.OPTED_IN)


class WhatsAppSession(TimestampMixin, Base):
    """Conversational state machine per phone number within the 24-hour service window."""
    __tablename__ = "whatsapp_sessions"
    __table_args__ = (
        Index("ix_whatsapp_sessions_org_phone", "org_id", "phone_number"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    phone_number: Mapped[str] = mapped_column(String(30), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), index=True)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("households.id", ondelete="SET NULL"), index=True)
    state: Mapped[WhatsAppSessionState] = mapped_column(_enum(WhatsAppSessionState, 30), default=WhatsAppSessionState.IDLE)
    context_data: Mapped[dict] = mapped_column(JSON, default=dict)
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    window_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    @property
    def is_window_expired(self) -> bool:
        return utcnow() > self.window_expires_at


class WhatsAppEvent(Base):
    """Audit log of raw and processed WhatsApp webhook events with duplicate detection."""
    __tablename__ = "whatsapp_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_whatsapp_event_id"),
        Index("ix_whatsapp_events_phone", "phone_number"),
        Index("ix_whatsapp_events_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    event_id: Mapped[str] = mapped_column(String(100))  # Meta wamid or webhook delivery id
    phone_number: Mapped[str] = mapped_column(String(30))
    direction: Mapped[WhatsAppMessageDirection] = mapped_column(_enum(WhatsAppMessageDirection, 15))
    message_type: Mapped[str] = mapped_column(String(30))  # text, interactive, button, template, order, status
    content: Mapped[str | None] = mapped_column(String(1000))
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[WhatsAppMessageStatus] = mapped_column(_enum(WhatsAppMessageStatus, 20), default=WhatsAppMessageStatus.RECEIVED)
    error_message: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WhatsAppAccountLink(TimestampMixin, Base):
    """Secure OTP-based account linking between WhatsApp phone number and DealsMart Customer."""
    __tablename__ = "whatsapp_account_links"
    __table_args__ = (
        UniqueConstraint("org_id", "phone_number", "customer_id", name="uq_whatsapp_account_link"),
        Index("ix_whatsapp_links_phone", "phone_number"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    phone_number: Mapped[str] = mapped_column(String(30))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    verification_code: Mapped[str | None] = mapped_column(String(10))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WhatsAppOutbox(TimestampMixin, Base):
    """Reliable outbox queue for outbound template and session messages with retry support."""
    __tablename__ = "whatsapp_outbox"
    __table_args__ = (
        Index("ix_whatsapp_outbox_status_next_retry", "status", "next_retry_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    phone_number: Mapped[str] = mapped_column(String(30))
    template_name: Mapped[str | None] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending, sent, failed, dead_letter
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, default=3)
    next_retry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_error: Mapped[str | None] = mapped_column(String(500))
