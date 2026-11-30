"""Phase 4: WhatsApp Business Platform Commerce API Router.

Provides official Meta Cloud API webhook endpoints (verification & message ingestion),
outbound dispatch, consent lookup, account linking, and session inspection.
"""
import json
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.commerce import current_customer
from app.core.deps import require_permission
from app.core.permissions import Perm
from app.core.config import settings
from app.core.db import get_db
from app.models.commerce import Customer
from app.models.org import Organization, User
from app.models.whatsapp import (
    WhatsAppEvent, WhatsAppMessageDirection,
    WhatsAppMessageStatus, WhatsAppSession,
)
from app.schemas.whatsapp import (
    WhatsAppAccountLinkOut, WhatsAppAccountLinkRequest,
    WhatsAppAccountLinkVerifyIn, WhatsAppConsentOut, WhatsAppSessionOut,
    WhatsAppTemplateMessageIn, WhatsAppTextMessageIn,
)
from app.services import whatsapp as svc

logger = logging.getLogger("dealsmart.whatsapp")

router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Commerce"])


def _get_default_org_id(db: Session) -> int:
    org = db.scalar(select(Organization).order_by(Organization.id.asc()))
    return org.id if org else 1


# -----------------------------------------------------------------------------
# Official Meta Webhook Endpoints
# -----------------------------------------------------------------------------

@router.get("/webhook")
def meta_webhook_verification(
    hub_mode: str | None = Query(None, alias="hub.mode"),
    hub_verify_token: str | None = Query(None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(None, alias="hub.challenge"),
):
    """Meta webhook subscription verification challenge.

    Meta sends hub.mode=subscribe, hub.verify_token, hub.challenge.
    Returns hub.challenge in plain text on success.
    """
    if hub_mode == "subscribe" and hub_verify_token == settings.whatsapp_verify_token:
        logger.info("WhatsApp webhook challenge verified successfully")
        return PlainTextResponse(content=hub_challenge or "")
    logger.warning("WhatsApp webhook challenge rejected: invalid verify_token")
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Verification token mismatch")


@router.post("/webhook")
async def meta_webhook_inbound(
    request: Request,
    x_hub_signature_256: str | None = Header(None, alias="X-Hub-Signature-256"),
    db: Session = Depends(get_db),
):
    """Inbound message and status updates from official WhatsApp Business Platform."""
    raw_body = await request.body()
    org_id = _get_default_org_id(db)

    # Validate HMAC signature in non-mock or if signature provided
    if x_hub_signature_256 or not settings.whatsapp_mock_mode:
        if not svc.verify_webhook_signature(raw_body, x_hub_signature_256, settings.whatsapp_app_secret):
            logger.warning("Rejected WhatsApp webhook: invalid HMAC signature")
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid webhook signature")

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except Exception as e:
        logger.error(f"Malformed JSON in WhatsApp webhook: {e}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed JSON")

    entries = data.get("entry", [])
    for entry in entries:
        for change in entry.get("changes", []):
            val = change.get("value", {})

            # 1. Handle Status updates (sent, delivered, read, failed)
            statuses = val.get("statuses", [])
            for st in statuses:
                status_id = st.get("id")
                status_val = st.get("status")
                if status_id and status_val:
                    ev = db.scalar(select(WhatsAppEvent).where(WhatsAppEvent.event_id == status_id))
                    if ev:
                        ev.status = WhatsAppMessageStatus(status_val) if status_val in WhatsAppMessageStatus.__members__.values() else ev.status
                        db.flush()

            # 2. Handle Inbound Messages
            messages = val.get("messages", [])
            for msg in messages:
                msg_id = msg.get("id")
                sender = msg.get("from")
                msg_type = msg.get("type", "text")

                if not msg_id or not sender:
                    continue

                # Idempotent deduplication
                if svc.is_duplicate_event(db, msg_id):
                    logger.info(f"Ignored duplicate WhatsApp event {msg_id}")
                    continue

                # Extract text or interactive selection
                content = None
                interactive_id = None
                if msg_type == "text":
                    content = msg.get("text", {}).get("body", "")
                elif msg_type == "interactive":
                    interactive = msg.get("interactive", {})
                    i_type = interactive.get("type")
                    if i_type == "button_reply":
                        interactive_id = interactive.get("button_reply", {}).get("id")
                        content = interactive.get("button_reply", {}).get("title")
                    elif i_type == "list_reply":
                        interactive_id = interactive.get("list_reply", {}).get("id")
                        content = interactive.get("list_reply", {}).get("title")
                elif msg_type == "button":
                    content = msg.get("button", {}).get("text")
                    interactive_id = msg.get("button", {}).get("payload")

                # Record inbound event
                svc.record_event(
                    db,
                    org_id,
                    msg_id,
                    sender,
                    WhatsAppMessageDirection.INBOUND,
                    msg_type,
                    content,
                    msg,
                    WhatsAppMessageStatus.RECEIVED,
                )

                # Process conversational shopping response
                try:
                    svc.process_inbound_message(
                        db,
                        org_id,
                        sender,
                        content or "",
                        interactive_id=interactive_id,
                    )
                except Exception as ex:
                    logger.error(f"Error handling WhatsApp message {msg_id}: {ex}")

    db.commit()
    return {"status": "ok"}


# -----------------------------------------------------------------------------
# Account Linking Endpoints (Customer Authenticated)
# -----------------------------------------------------------------------------

@router.post("/link/request")
def request_account_linking(
    body: WhatsAppAccountLinkRequest,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    """Generate a secure verification OTP code to link WhatsApp to customer profile."""
    norm_phone = svc.normalize_phone(body.phone_number)
    code = svc.create_account_link_code(db, customer.org_id, norm_phone, customer.id)
    db.commit()
    return {
        "phone_number": norm_phone,
        "verification_code": code,
        "message": f"Enter OTP code {code} in WhatsApp or app to link your account.",
        "expires_in_minutes": 15,
    }


@router.post("/link/verify", response_model=WhatsAppAccountLinkOut)
def verify_account_linking(
    body: WhatsAppAccountLinkVerifyIn,
    customer: Customer = Depends(current_customer),
    db: Session = Depends(get_db),
):
    """Verify phone linking code."""
    norm_phone = svc.normalize_phone(body.phone_number)
    ok, cust = svc.verify_account_link(db, customer.org_id, norm_phone, body.verification_code)
    if not ok or not cust:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired verification code")
    db.commit()
    return WhatsAppAccountLinkOut(
        phone_number=norm_phone,
        customer_id=cust.id,
        customer_name=cust.full_name,
        is_verified=True,
        verified_at=cust.updated_at,
    )


# -----------------------------------------------------------------------------
# Staff / Administrative Endpoints
# -----------------------------------------------------------------------------

@router.get("/consent", response_model=WhatsAppConsentOut | None)
def check_phone_consent(
    phone: str = Query(..., description="Phone number to check consent for"),
    user: User = Depends(require_permission(Perm.SUPPORT_MANAGE)),
    db: Session = Depends(get_db),
):
    """Check regulatory consent status for a phone number."""
    consent = svc.get_consent(db, user.org_id, phone)
    if not consent:
        norm = svc.normalize_phone(phone)
        return WhatsAppConsentOut(
            phone_number=norm,
            opt_in=True,
            status="implicit_opt_in",
            opt_in_at=None,
            opt_out_at=None,
        )
    return WhatsAppConsentOut(
        phone_number=consent.phone_number,
        opt_in=consent.opt_in,
        status=consent.status.value,
        opt_in_at=consent.opt_in_at,
        opt_out_at=consent.opt_out_at,
    )


@router.post("/outbound")
def send_staff_outbound_message(
    body: WhatsAppTextMessageIn,
    user: User = Depends(require_permission(Perm.SUPPORT_MANAGE)),
    db: Session = Depends(get_db),
):
    """Dispatch an outbound WhatsApp message (staff tool / order update)."""
    norm_phone = svc.normalize_phone(body.phone_number)
    client = svc.WhatsAppClient(db, user.org_id)
    res = client.send_text(norm_phone, body.message)
    db.commit()
    return res


@router.post("/outbound/template")
def send_staff_template_message(
    body: WhatsAppTemplateMessageIn,
    user: User = Depends(require_permission(Perm.SUPPORT_MANAGE)),
    db: Session = Depends(get_db),
):
    """Dispatch a pre-approved WhatsApp Business template message."""
    norm_phone = svc.normalize_phone(body.phone_number)
    client = svc.WhatsAppClient(db, user.org_id)
    res = client.send_template(norm_phone, body.template_name, body.parameters, body.language_code)
    db.commit()
    return res


@router.get("/sessions", response_model=list[WhatsAppSessionOut])
def list_active_sessions(
    limit: int = Query(50, ge=1, le=100),
    user: User = Depends(require_permission(Perm.SUPPORT_MANAGE)),
    db: Session = Depends(get_db),
):
    """List customer conversation sessions and service window status."""
    sessions = db.scalars(
        select(WhatsAppSession)
        .where(WhatsAppSession.org_id == user.org_id)
        .order_by(WhatsAppSession.last_message_at.desc())
        .limit(limit)
    ).all()

    out = []
    for s in sessions:
        cust = db.get(Customer, s.customer_id) if s.customer_id else None
        out.append(WhatsAppSessionOut(
            id=s.id,
            phone_number=s.phone_number,
            customer_id=s.customer_id,
            customer_name=cust.full_name if cust else None,
            household_id=s.household_id,
            state=s.state.value,
            context_data=s.context_data or {},
            last_message_at=s.last_message_at,
            window_expires_at=s.window_expires_at,
            is_active=s.is_active,
            is_window_expired=s.is_window_expired,
        ))
    return out
