"""Schemas for Phase 4: WhatsApp Business Commerce Integration."""
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from pydantic import BaseModel, Field


# -----------------------------------------------------------------------------
# Official Meta Webhook Schemas
# -----------------------------------------------------------------------------

class MetaTextMessage(BaseModel):
    body: str


class MetaButtonReply(BaseModel):
    id: str
    title: str


class MetaListReply(BaseModel):
    id: str
    title: str
    description: str | None = None


class MetaInteractiveMessage(BaseModel):
    type: Literal["button_reply", "list_reply"]
    button_reply: MetaButtonReply | None = None
    list_reply: MetaListReply | None = None


class MetaInboundMessage(BaseModel):
    id: str  # wamid.HBgL...
    from_: str = Field(alias="from")
    timestamp: str
    type: str  # text, interactive, button, etc.
    text: MetaTextMessage | None = None
    interactive: MetaInteractiveMessage | None = None

    model_config = {"populate_by_name": True}


class MetaInboundContact(BaseModel):
    profile: dict[str, Any] = Field(default_factory=dict)
    wa_id: str


class MetaStatusUpdate(BaseModel):
    id: str
    status: Literal["sent", "delivered", "read", "failed"]
    timestamp: str
    recipient_id: str
    errors: list[dict[str, Any]] | None = None


class MetaWebhookValue(BaseModel):
    messaging_product: str = "whatsapp"
    metadata: dict[str, Any] = Field(default_factory=dict)
    contacts: list[MetaInboundContact] = Field(default_factory=list)
    messages: list[MetaInboundMessage] = Field(default_factory=list)
    statuses: list[MetaStatusUpdate] = Field(default_factory=list)


class MetaWebhookChange(BaseModel):
    field: str = "messages"
    value: MetaWebhookValue


class MetaWebhookEntry(BaseModel):
    id: str
    changes: list[MetaWebhookChange]


class MetaWebhookPayload(BaseModel):
    object: str = "whatsapp_business_account"
    entry: list[MetaWebhookEntry]


# -----------------------------------------------------------------------------
# Outbound Message & Template Schemas
# -----------------------------------------------------------------------------

class WhatsAppTextMessageIn(BaseModel):
    phone_number: str
    message: str = Field(min_length=1, max_length=4096)


class WhatsAppTemplateMessageIn(BaseModel):
    phone_number: str
    template_name: str
    language_code: str = "en"
    parameters: list[str] = Field(default_factory=list)


class WhatsAppQuickReply(BaseModel):
    id: str
    title: str = Field(max_length=20)


class WhatsAppInteractiveAction(BaseModel):
    buttons: list[dict[str, Any]] | None = None
    button: str | None = None
    sections: list[dict[str, Any]] | None = None


class WhatsAppInteractiveMessageIn(BaseModel):
    phone_number: str
    body_text: str
    action: WhatsAppInteractiveAction


# -----------------------------------------------------------------------------
# Consent & Account Linking Schemas
# -----------------------------------------------------------------------------

class WhatsAppConsentOut(BaseModel):
    phone_number: str
    opt_in: bool
    status: str
    opt_in_at: datetime | None
    opt_out_at: datetime | None


class WhatsAppAccountLinkRequest(BaseModel):
    phone_number: str


class WhatsAppAccountLinkVerifyIn(BaseModel):
    phone_number: str
    verification_code: str = Field(min_length=4, max_length=10)


class WhatsAppAccountLinkOut(BaseModel):
    phone_number: str
    customer_id: int
    customer_name: str
    is_verified: bool
    verified_at: datetime | None


# -----------------------------------------------------------------------------
# Session & Commerce Schemas
# -----------------------------------------------------------------------------

class WhatsAppSessionOut(BaseModel):
    id: int
    phone_number: str
    customer_id: int | None
    customer_name: str | None
    household_id: int | None
    state: str
    context_data: dict[str, Any]
    last_message_at: datetime
    window_expires_at: datetime
    is_active: bool
    is_window_expired: bool


class WhatsAppCheckoutLinkOut(BaseModel):
    checkout_url: str
    checkout_token: str
    expires_at: datetime
    subtotal: Decimal
    delivery_fee: Decimal
    grand_total: Decimal
    currency: str
