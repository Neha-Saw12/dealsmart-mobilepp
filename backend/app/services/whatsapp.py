"""Phase 4: WhatsApp Business Platform Commerce Service.

Implements webhook verification, deduplication, consent handling,
conversational shopping (catalog, search, cart, checkout links, tracking),
family shopping contributions, support handoff, and mock Meta adapter.
"""
from datetime import timedelta
from decimal import Decimal
import copy
import hashlib
import hmac
import logging
import re
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.models.aftersales import ReturnRequest
from app.models.catalog import Category, Product, Sku
from app.models.commerce import (
    Customer, CustomerAddress, Order, OrderStatus,
)
from app.models.common import utcnow
from app.models.customer_care import SupportMessage, SupportTicket, TicketCategory, TicketStatus
from app.models.family import (
    CartItemApprovalStatus, Household, HouseholdCartItem, HouseholdMember,
    HouseholdMemberRole, HouseholdShoppingList, HouseholdShoppingListItem,
)
from app.models.whatsapp import (
    WhatsAppAccountLink, WhatsAppConsent, WhatsAppConsentStatus, WhatsAppEvent,
    WhatsAppMessageDirection, WhatsAppMessageStatus, WhatsAppOutbox, WhatsAppSession,
    WhatsAppSessionState,
)

logger = logging.getLogger("dealsmart.whatsapp")


def normalize_phone(phone: str) -> str:
    """Normalize phone number to digits only (E.164 without leading +)."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("0"):
        digits = digits[1:]
    return digits


# -----------------------------------------------------------------------------
# Webhook Signature Verification
# -----------------------------------------------------------------------------

def verify_webhook_signature(payload_bytes: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Verify Meta's X-Hub-Signature-256 HMAC-SHA256 header."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected_sig = signature_header[7:].strip()
    computed_sig = hmac.new(
        app_secret.encode("utf-8"),
        payload_bytes,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_sig, computed_sig)


# -----------------------------------------------------------------------------
# Event Logging & Duplicate Prevention
# -----------------------------------------------------------------------------

def is_duplicate_event(db: Session, event_id: str) -> bool:
    """Check if a webhook event ID (wamid) has already been processed."""
    return db.scalar(select(func.count(WhatsAppEvent.id)).where(WhatsAppEvent.event_id == event_id)) > 0


def record_event(
    db: Session,
    org_id: int,
    event_id: str,
    phone_number: str,
    direction: WhatsAppMessageDirection,
    message_type: str,
    content: str | None,
    payload: dict[str, Any],
    status: WhatsAppMessageStatus = WhatsAppMessageStatus.RECEIVED,
    error_message: str | None = None,
) -> tuple[bool, WhatsAppEvent]:
    """Record a WhatsApp message event. Returns (is_new, event)."""
    norm_phone = normalize_phone(phone_number)
    existing = db.scalar(select(WhatsAppEvent).where(WhatsAppEvent.event_id == event_id))
    if existing:
        return False, existing

    ev = WhatsAppEvent(
        org_id=org_id,
        event_id=event_id,
        phone_number=norm_phone,
        direction=direction,
        message_type=message_type,
        content=content[:1000] if content else None,
        payload=payload,
        status=status,
        error_message=error_message,
        created_at=utcnow(),
    )
    db.add(ev)
    db.flush()
    return True, ev


# -----------------------------------------------------------------------------
# Consent & Opt-In / Opt-Out Engine
# -----------------------------------------------------------------------------

def get_consent(db: Session, org_id: int, phone_number: str) -> WhatsAppConsent | None:
    norm_phone = normalize_phone(phone_number)
    return db.scalar(
        select(WhatsAppConsent).where(
            WhatsAppConsent.org_id == org_id,
            WhatsAppConsent.phone_number == norm_phone,
        )
    )


def is_opted_in(db: Session, org_id: int, phone_number: str) -> bool:
    consent = get_consent(db, org_id, phone_number)
    return consent is None or consent.opt_in  # By default, inbound messages imply opt-in unless explicitly opted out


def set_consent(
    db: Session,
    org_id: int,
    phone_number: str,
    opt_in: bool,
    source: str = "whatsapp_inbound",
    customer_id: int | None = None,
) -> WhatsAppConsent:
    norm_phone = normalize_phone(phone_number)
    consent = get_consent(db, org_id, norm_phone)
    now = utcnow()
    if not consent:
        consent = WhatsAppConsent(
            org_id=org_id,
            phone_number=norm_phone,
            customer_id=customer_id,
            opt_in=opt_in,
            opt_in_source=source,
            opt_in_at=now if opt_in else None,
            opt_out_at=now if not opt_in else None,
            status=WhatsAppConsentStatus.OPTED_IN if opt_in else WhatsAppConsentStatus.OPTED_OUT,
        )
        db.add(consent)
    else:
        consent.opt_in = opt_in
        consent.status = WhatsAppConsentStatus.OPTED_IN if opt_in else WhatsAppConsentStatus.OPTED_OUT
        if opt_in:
            consent.opt_in_at = now
            consent.opt_out_at = None
        else:
            consent.opt_out_at = now
        if customer_id and not consent.customer_id:
            consent.customer_id = customer_id
    db.flush()
    return consent


def handle_consent_keyword(db: Session, org_id: int, phone_number: str, text: str) -> tuple[bool, str | None]:
    """Check for standard regulatory keywords: STOP, START, HELP, etc."""
    cmd = (text or "").strip().upper()
    if cmd in ("STOP", "UNSUBSCRIBE", "OPT OUT", "CANCEL", "HALT"):
        set_consent(db, org_id, phone_number, opt_in=False, source="keyword_stop")
        return True, (
            "🛑 You have unsubscribed from DealsMart WhatsApp notifications.\n\n"
            "We will not send you marketing or promo messages. "
            "Reply START or YES anytime to resubscribe."
        )
    if cmd in ("START", "SUBSCRIBE", "OPT IN", "YES", "RESUME"):
        set_consent(db, org_id, phone_number, opt_in=True, source="keyword_start")
        return True, (
            "✅ Welcome back to DealsMart!\n\n"
            "You are subscribed to order updates, grocery re-orders, and exclusive deals. "
            "Reply MENU to start shopping."
        )
    return False, None


# -----------------------------------------------------------------------------
# Conversation Session Management
# -----------------------------------------------------------------------------

def get_or_create_session(db: Session, org_id: int, phone_number: str) -> WhatsAppSession:
    """Retrieve or create an active 24-hour customer service window session."""
    norm_phone = normalize_phone(phone_number)
    now = utcnow()
    session = db.scalar(
        select(WhatsAppSession).where(
            WhatsAppSession.org_id == org_id,
            WhatsAppSession.phone_number == norm_phone,
            WhatsAppSession.is_active.is_(True),
        ).order_by(WhatsAppSession.id.desc())
    )

    # Check for linked customer
    cust = None
    link = db.scalar(
        select(WhatsAppAccountLink).where(
            WhatsAppAccountLink.org_id == org_id,
            WhatsAppAccountLink.phone_number == norm_phone,
            WhatsAppAccountLink.is_verified.is_(True),
        )
    )
    if link:
        cust = db.get(Customer, link.customer_id)
    if not cust:
        # Match customer by normalized phone in customer table
        cust = db.scalar(
            select(Customer).where(
                Customer.org_id == org_id,
                Customer.phone == norm_phone,
                Customer.status == "active",
            )
        )

    # Check for household
    hh_id = None
    if cust:
        member = db.scalar(
            select(HouseholdMember).where(
                HouseholdMember.customer_id == cust.id,
                HouseholdMember.status == "active",
            )
        )
        if member:
            hh_id = member.household_id

    window_delta = timedelta(hours=settings.whatsapp_session_timeout_hours)
    if not session or now > session.window_expires_at:
        session = WhatsAppSession(
            org_id=org_id,
            phone_number=norm_phone,
            customer_id=cust.id if cust else None,
            household_id=hh_id,
            state=WhatsAppSessionState.IDLE,
            context_data={"cart_items": []},
            last_message_at=now,
            window_expires_at=now + window_delta,
            is_active=True,
        )
        db.add(session)
    else:
        session.last_message_at = now
        session.window_expires_at = now + window_delta
        if cust and not session.customer_id:
            session.customer_id = cust.id
        if hh_id and not session.household_id:
            session.household_id = hh_id

    db.flush()
    return session


def update_session(
    db: Session,
    session: WhatsAppSession,
    state: WhatsAppSessionState | None = None,
    context_updates: dict[str, Any] | None = None,
) -> WhatsAppSession:
    if state:
        session.state = state
    if context_updates:
        ctx = copy.deepcopy(dict(session.context_data or {}))
        ctx.update(context_updates)
        session.context_data = ctx
        flag_modified(session, "context_data")
    session.last_message_at = utcnow()
    session.window_expires_at = utcnow() + timedelta(hours=settings.whatsapp_session_timeout_hours)
    db.flush()
    return session


# -----------------------------------------------------------------------------
# Account Linking
# -----------------------------------------------------------------------------

def create_account_link_code(db: Session, org_id: int, phone_number: str, customer_id: int) -> str:
    """Generate a 6-digit OTP code to link a WhatsApp phone to a Customer account."""
    norm_phone = normalize_phone(phone_number)
    code = f"{uuid4().int % 1000000:06d}"
    expires_at = utcnow() + timedelta(minutes=15)

    link = db.scalar(
        select(WhatsAppAccountLink).where(
            WhatsAppAccountLink.org_id == org_id,
            WhatsAppAccountLink.phone_number == norm_phone,
            WhatsAppAccountLink.customer_id == customer_id,
        )
    )
    if not link:
        link = WhatsAppAccountLink(
            org_id=org_id,
            phone_number=norm_phone,
            customer_id=customer_id,
            verification_code=code,
            expires_at=expires_at,
            is_verified=False,
        )
        db.add(link)
    else:
        link.verification_code = code
        link.expires_at = expires_at
        link.is_verified = False

    db.flush()
    return code


def verify_account_link(db: Session, org_id: int, phone_number: str, code: str) -> tuple[bool, Customer | None]:
    norm_phone = normalize_phone(phone_number)
    now = utcnow()
    link = db.scalar(
        select(WhatsAppAccountLink).where(
            WhatsAppAccountLink.org_id == org_id,
            WhatsAppAccountLink.phone_number == norm_phone,
            WhatsAppAccountLink.verification_code == code.strip(),
            WhatsAppAccountLink.expires_at > now,
        )
    )
    if not link:
        return False, None

    link.is_verified = True
    link.verified_at = now
    link.verification_code = None

    cust = db.get(Customer, link.customer_id)
    if cust:
        cust.phone = norm_phone
        cust.phone_verified = True

    db.flush()
    return True, cust


# -----------------------------------------------------------------------------
# Official Meta Cloud API Client & Mock Adapter
# -----------------------------------------------------------------------------

class WhatsAppClient:
    """Official WhatsApp Business Cloud API Client with safe offline mocking."""

    def __init__(self, db: Session, org_id: int):
        self.db = db
        self.org_id = org_id
        self.mock_mode = (
            settings.whatsapp_mock_mode
            or not settings.whatsapp_access_token
            or not settings.whatsapp_phone_number_id
        )
        self.api_base = settings.whatsapp_api_base
        self.phone_number_id = settings.whatsapp_phone_number_id or "mock_phone_number_id"
        self.token = settings.whatsapp_access_token or "mock_access_token"

    def send_text(self, to: str, text: str) -> dict[str, Any]:
        norm_to = normalize_phone(to)
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": norm_to,
            "type": "text",
            "text": {"preview_url": True, "body": text},
        }
        return self._send(payload, norm_to, "text", text)

    def send_interactive_buttons(self, to: str, body_text: str, buttons: list[tuple[str, str]]) -> dict[str, Any]:
        norm_to = normalize_phone(to)
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": norm_to,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body_text},
                "action": {
                    "buttons": [
                        {
                            "type": "reply",
                            "reply": {"id": b_id, "title": b_title[:20]},
                        }
                        for b_id, b_title in buttons[:3]
                    ]
                },
            },
        }
        return self._send(payload, norm_to, "interactive", body_text)

    def send_interactive_list(
        self,
        to: str,
        body_text: str,
        button_label: str,
        sections: list[dict[str, Any]],
    ) -> dict[str, Any]:
        norm_to = normalize_phone(to)
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": norm_to,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body_text},
                "action": {
                    "button": button_label[:20],
                    "sections": sections,
                },
            },
        }
        return self._send(payload, norm_to, "interactive", body_text)

    def send_template(
        self,
        to: str,
        template_name: str,
        parameters: list[str] | None = None,
        language_code: str = "en",
    ) -> dict[str, Any]:
        norm_to = normalize_phone(to)
        components = []
        if parameters:
            components.append({
                "type": "body",
                "parameters": [{"type": "text", "text": p} for p in parameters],
            })
        payload = {
            "messaging_product": "whatsapp",
            "to": norm_to,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language_code},
                "components": components,
            },
        }
        return self._send(payload, norm_to, "template", f"Template: {template_name}")

    def _send(self, payload: dict[str, Any], to: str, msg_type: str, text_summary: str) -> dict[str, Any]:
        if self.mock_mode:
            event_id = f"mock_wamid_{uuid4().hex[:14]}"
            record_event(
                self.db,
                self.org_id,
                event_id,
                to,
                WhatsAppMessageDirection.OUTBOUND,
                msg_type,
                text_summary,
                payload,
                WhatsAppMessageStatus.SENT,
            )
            return {
                "messaging_product": "whatsapp",
                "contacts": [{"input": to, "wa_id": to}],
                "messages": [{"id": event_id}],
                "status": "mock_delivered",
            }

        url = f"{self.api_base}/{self.phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=10.0) as client:
                res = client.post(url, json=payload, headers=headers)
                data = res.json()
                if res.status_code >= 400:
                    err_msg = str(data.get("error", {}).get("message", res.text))
                    event_id = f"failed_{uuid4().hex[:10]}"
                    record_event(
                        self.db,
                        self.org_id,
                        event_id,
                        to,
                        WhatsAppMessageDirection.OUTBOUND,
                        msg_type,
                        text_summary,
                        payload,
                        WhatsAppMessageStatus.FAILED,
                        error_message=err_msg,
                    )
                    return {"error": err_msg, "status": "failed"}

                msg_id = data.get("messages", [{}])[0].get("id", f"wa_{uuid4().hex[:10]}")
                record_event(
                    self.db,
                    self.org_id,
                    msg_id,
                    to,
                    WhatsAppMessageDirection.OUTBOUND,
                    msg_type,
                    text_summary,
                    payload,
                    WhatsAppMessageStatus.SENT,
                )
                return data
        except Exception as e:
            logger.error(f"WhatsApp Cloud API dispatch error: {e}")
            event_id = f"err_{uuid4().hex[:10]}"
            record_event(
                self.db,
                self.org_id,
                event_id,
                to,
                WhatsAppMessageDirection.OUTBOUND,
                msg_type,
                text_summary,
                payload,
                WhatsAppMessageStatus.FAILED,
                error_message=str(e),
            )
            return {"error": str(e), "status": "failed"}


# -----------------------------------------------------------------------------
# Conversational Shopping Engine & Command Dispatcher
# -----------------------------------------------------------------------------

def _format_currency(minor_paise: int | Decimal | None) -> str:
    if minor_paise is None:
        return "₹0.00"
    if isinstance(minor_paise, Decimal):
        return f"₹{minor_paise:.2f}"
    return f"₹{minor_paise / 100:.2f}"


def process_inbound_message(
    db: Session,
    org_id: int,
    phone_number: str,
    message_text: str,
    interactive_id: str | None = None,
) -> str:
    """Core conversational shopping router handling catalog, cart, checkout, tracking & family."""
    raw = (message_text or "").strip()
    cmd = raw.upper()
    client = WhatsAppClient(db, org_id)

    # 1. Regulatory Consent Keywords
    handled_consent, consent_reply = handle_consent_keyword(db, org_id, phone_number, raw)
    if handled_consent:
        client.send_text(phone_number, consent_reply or "")
        return consent_reply or ""

    # Ensure opted in
    if not is_opted_in(db, org_id, phone_number):
        reply = (
            "⚠️ You are currently opted out of DealsMart WhatsApp updates.\n\n"
            "Reply START to resubscribe and begin shopping."
        )
        client.send_text(phone_number, reply)
        return reply

    # 2. Session initialization
    session = get_or_create_session(db, org_id, phone_number)
    context = copy.deepcopy(dict(session.context_data or {}))
    cart_items = context.get("cart_items", [])

    # Identify action from interactive reply ID or text
    action_key = interactive_id or cmd

    # 3. Main Menu / Welcome
    if action_key in ("MENU", "HI", "HELLO", "HEY", "START", "OPTIONS", "HELP"):
        if action_key == "HELP":
            return _handle_help(db, org_id, session, phone_number, client)
        reply = (
            "🛒 *Welcome to DealsMart WhatsApp Shopping!*\n\n"
            "Shop fresh groceries, check real-time store availability, and track orders directly here.\n\n"
            "Select an option by replying with the number or keyword:\n"
            "1️⃣ *BROWSE* - Explore categories & fresh groceries\n"
            "2️⃣ *SEARCH <name>* - Search products (e.g. 'search milk')\n"
            "3️⃣ *CART* - View your current shopping cart\n"
            "4️⃣ *TRACK* - Check live order & delivery status\n"
            "5️⃣ *FAMILY* - Household shopping list & cart sharing\n"
            "6️⃣ *CHECKOUT* - Generate your secure checkout link\n"
            "7️⃣ *HELP* - Customer support & returns\n\n"
            "💡 _All prices reflect official live store catalog. To opt out, reply STOP anytime._"
        )
        update_session(db, session, state=WhatsAppSessionState.IDLE)
        client.send_text(phone_number, reply)
        return reply

    # 4. Browse Categories
    if action_key in ("BROWSE", "CATEGORIES", "1"):
        categories = db.scalars(
            select(Category)
            .where(Category.org_id == org_id, Category.is_active.is_(True), Category.parent_id.is_(None))
            .order_by(Category.sort_order, Category.name)
            .limit(10)
        ).all()
        if not categories:
            reply = "No product categories are currently available in your store."
            client.send_text(phone_number, reply)
            return reply

        lines = ["📂 *DealsMart Categories:*"]
        for idx, cat in enumerate(categories, 1):
            lines.append(f"{idx}. *{cat.name}* (Reply `CAT {cat.id}`)")
        lines.append("\n_Reply with `CAT <id>` or `SEARCH <product>` to see items._")
        reply = "\n".join(lines)
        update_session(db, session, state=WhatsAppSessionState.BROWSING)
        client.send_text(phone_number, reply)
        return reply

    # 5. Category Products: CAT <id>
    cat_match = re.match(r"^CAT\s+(\d+)$", action_key, re.IGNORECASE)
    if cat_match:
        cat_id = int(cat_match.group(1))
        category = db.get(Category, cat_id)
        if not category or category.org_id != org_id:
            reply = "Category not found. Reply BROWSE to see available categories."
            client.send_text(phone_number, reply)
            return reply

        products = db.scalars(
            select(Product)
            .where(Product.org_id == org_id, Product.category_id == cat_id, func.lower(Product.status) == "active")
            .limit(8)
        ).all()
        if not products:
            reply = f"No active products found in *{category.name}*."
            client.send_text(phone_number, reply)
            return reply

        lines = [f"🛍️ *Products in {category.name}:*"]
        for p in products:
            sku = db.scalar(select(Sku).where(Sku.product_id == p.id, Sku.is_active.is_(True)))
            price_str = _format_currency(sku.price) if sku and sku.price is not None else "Price on check"
            sku_id = sku.id if sku else p.id
            lines.append(f"• *{p.name}* — {price_str}\n  👉 Reply `ADD {sku_id}` or `VIEW {sku_id}`")
        lines.append("\n_Reply with `ADD <id>` to add to cart, or `CART` to view your items._")
        reply = "\n".join(lines)
        update_session(db, session, state=WhatsAppSessionState.VIEWING_PRODUCT)
        client.send_text(phone_number, reply)
        return reply

    # 6. Search Products: SEARCH <query> / FIND <query>
    search_match = re.match(r"^(?:SEARCH|FIND)\s+(.+)$", raw, re.IGNORECASE)
    if search_match or action_key == "2":
        query = search_match.group(1).strip() if search_match else ""
        if not query:
            reply = "Please specify a product name to search. Example: `SEARCH milk` or `SEARCH atta`."
            client.send_text(phone_number, reply)
            return reply

        products = db.scalars(
            select(Product)
            .where(
                Product.org_id == org_id,
                func.lower(Product.status) == "active",
                Product.name.ilike(f"%{query}%"),
            )
            .limit(6)
        ).all()
        if not products:
            reply = f"🔍 No products matching *'{query}'* were found in our store catalog.\nReply BROWSE to view top categories."
            client.send_text(phone_number, reply)
            return reply

        lines = [f"🔍 *Search results for '{query}':*"]
        for p in products:
            sku = db.scalar(select(Sku).where(Sku.product_id == p.id, Sku.is_active.is_(True)))
            price_str = _format_currency(sku.price) if sku and sku.price is not None else "—"
            sku_id = sku.id if sku else p.id
            lines.append(f"• *{p.name}* — {price_str}\n  👉 Reply `ADD {sku_id}` or `VIEW {sku_id}`")
        lines.append("\n_Reply with `ADD <id> <qty>` to add items to your cart._")
        reply = "\n".join(lines)
        update_session(db, session, state=WhatsAppSessionState.SEARCHING)
        client.send_text(phone_number, reply)
        return reply

    # 7. View Product Details: VIEW <sku_id>
    view_match = re.match(r"^VIEW\s+(\d+)$", action_key, re.IGNORECASE)
    if view_match:
        sku_id = int(view_match.group(1))
        sku = db.get(Sku, sku_id)
        prod = db.get(Product, sku.product_id) if sku else None
        if not sku or not prod or prod.org_id != org_id:
            reply = "Product SKU not found. Reply BROWSE to see categories."
            client.send_text(phone_number, reply)
            return reply

        price_str = _format_currency(sku.price)
        reply = (
            f"📦 *{prod.name}*\n"
            f"Code: `{sku.code}`\n"
            f"Price: *{price_str}*\n"
            f"Availability: ✅ *In Stock*\n"
            f"{f'Description: {prod.description}' if prod.description else ''}\n\n"
            f"Reply `ADD {sku.id}` to add 1 to your cart, or `ADD {sku.id} 2` for multiple."
        )
        client.send_text(phone_number, reply)
        return reply

    # 8. Add to Cart: ADD <sku_id> [qty]
    add_match = re.match(r"^(?:ADD|CART\s+ADD)\s+(\d+)(?:\s+(\d+))?$", raw, re.IGNORECASE)
    if add_match:
        sku_id = int(add_match.group(1))
        qty = int(add_match.group(2) or 1)
        if qty <= 0:
            qty = 1
        sku = db.get(Sku, sku_id)
        prod = db.get(Product, sku.product_id) if sku else None
        if not sku or not prod or prod.org_id != org_id:
            reply = "Invalid SKU. Reply SEARCH to find products."
            client.send_text(phone_number, reply)
            return reply

        # Update cart in session context
        found = False
        unit_price = sku.price or Decimal("0.00")
        for item in cart_items:
            if item.get("sku_id") == sku_id:
                item["quantity"] = item.get("quantity", 1) + qty
                found = True
                break
        if not found:
            cart_items.append({
                "sku_id": sku.id,
                "sku_code": sku.code,
                "name": prod.name,
                "quantity": qty,
                "unit_price": str(unit_price),
            })

        update_session(db, session, state=WhatsAppSessionState.CART, context_updates={"cart_items": cart_items})
        subtotal = sum(Decimal(i["unit_price"]) * i["quantity"] for i in cart_items)
        reply = (
            f"✅ Added *{qty}x {prod.name}* to your cart.\n\n"
            f"🛒 Total Cart Items: {sum(i['quantity'] for i in cart_items)}\n"
            f"Estimated Subtotal: *{_format_currency(subtotal)}*\n\n"
            f"Reply `CART` to view, or `CHECKOUT` when ready to place order."
        )
        client.send_text(phone_number, reply)
        return reply

    # 9. View Cart: CART / 3
    if action_key in ("CART", "MY CART", "VIEW CART", "3"):
        if not cart_items:
            reply = (
                "🛒 *Your WhatsApp Cart is empty.*\n\n"
                "Browse our catalog or search for items to add.\n"
                "Reply BROWSE to see categories or SEARCH <name> to find items."
            )
            client.send_text(phone_number, reply)
            return reply

        lines = ["🛒 *Your DealsMart Cart:*"]
        total = Decimal("0.00")
        for idx, item in enumerate(cart_items, 1):
            line_tot = Decimal(item["unit_price"]) * item["quantity"]
            total += line_tot
            lines.append(
                f"{idx}. *{item['name']}*\n"
                f"   Qty: {item['quantity']} × {_format_currency(Decimal(item['unit_price']))} = *{_format_currency(line_tot)}*\n"
                f"   (Remove: reply `REMOVE {item['sku_id']}`)"
            )
        lines.append(f"\n*Estimated Subtotal:* *{_format_currency(total)}*")
        lines.append("\n👉 Reply `CHECKOUT` to receive your secure checkout link.")
        lines.append("👉 Reply `CLEAR` to empty your cart.")
        reply = "\n".join(lines)
        update_session(db, session, state=WhatsAppSessionState.CART)
        client.send_text(phone_number, reply)
        return reply

    # 10. Remove from Cart / Clear Cart
    remove_match = re.match(r"^REMOVE\s+(\d+)$", raw, re.IGNORECASE)
    if remove_match:
        sku_id = int(remove_match.group(1))
        cart_items = [i for i in cart_items if i.get("sku_id") != sku_id]
        update_session(db, session, context_updates={"cart_items": cart_items})
        reply = "Item removed from cart. Reply CART to view your updated cart."
        client.send_text(phone_number, reply)
        return reply

    if action_key in ("CLEAR", "EMPTY CART"):
        update_session(db, session, context_updates={"cart_items": []})
        reply = "🛒 Your cart has been emptied. Reply BROWSE to start adding items again."
        client.send_text(phone_number, reply)
        return reply

    # 11. Fulfillment Mode: DELIVERY or PICKUP
    if action_key in ("DELIVERY", "HOME DELIVERY", "DELIVER"):
        update_session(db, session, context_updates={"fulfillment_type": "delivery"})
        reply = (
            "🚚 *Fulfillment Selected: Home Delivery*\n\n"
            "Your items will be delivered directly to your doorstep (delivery fee: ₹40.00).\n"
            "Reply `ADDRESS` to view or confirm your address, or `CHECKOUT` when ready."
        )
        client.send_text(phone_number, reply)
        return reply

    if action_key in ("PICKUP", "STORE PICKUP", "TAKEAWAY"):
        update_session(db, session, context_updates={"fulfillment_type": "pickup"})
        reply = (
            "🏬 *Fulfillment Selected: Store Pickup*\n\n"
            "Your order will be packed for pickup at your local DealsMart store (Delivery fee: *₹0.00*).\n"
            "Reply `CHECKOUT` to receive your secure checkout link."
        )
        client.send_text(phone_number, reply)
        return reply

    # 12. Delivery Address Confirmation: ADDRESS [new address]
    addr_match = re.match(r"^ADDRESS(?:\s+(.+))?$", raw, re.IGNORECASE)
    if addr_match:
        new_addr = (addr_match.group(1) or "").strip()
        if new_addr:
            update_session(db, session, context_updates={"delivery_address": new_addr, "fulfillment_type": "delivery"})
            reply = (
                f"📍 *Delivery Address Confirmed:*\n\n"
                f"{new_addr}\n\n"
                f"Reply `CHECKOUT` to complete your order, or `PICKUP` for in-store pickup."
            )
            client.send_text(phone_number, reply)
            return reply

        saved_addr = context.get("delivery_address")
        if not saved_addr and session.customer_id:
            db_addr = db.scalar(
                select(CustomerAddress)
                .where(CustomerAddress.customer_id == session.customer_id)
                .order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc())
            )
            if db_addr:
                saved_addr = f"{db_addr.line1}, {db_addr.city} - {db_addr.postal_code}"
                update_session(db, session, context_updates={"delivery_address": saved_addr})

        if saved_addr:
            reply = (
                f"📍 *Your Delivery Address:*\n\n"
                f"{saved_addr}\n\n"
                f"To change: reply `ADDRESS <new address>`.\n"
                f"To switch to store pickup: reply `PICKUP`.\n"
                f"Reply `CHECKOUT` when ready."
            )
        else:
            reply = (
                "📍 *Confirm Delivery Address:*\n\n"
                "Please reply with your address:\n"
                "`ADDRESS <Flat/House, Street, City, PIN>`\n"
                "Example: `ADDRESS Flat 402, Green Glen Layout, Bengaluru 560103`"
            )
        client.send_text(phone_number, reply)
        return reply

    # 13. Checkout: CHECKOUT / 6
    if action_key in ("CHECKOUT", "ORDER", "BUY", "PAY", "6"):
        return _handle_checkout(db, org_id, session, phone_number, cart_items, client)

    # 12. Order Tracking: TRACK / STATUS / 4
    if action_key in ("TRACK", "STATUS", "ORDERS", "4") or raw.upper().startswith("TRACK "):
        return _handle_tracking(db, org_id, session, phone_number, raw, client)

    # 13. Family Shopping: FAMILY / 5
    if action_key in ("FAMILY", "HOUSEHOLD", "5") or raw.upper().startswith("FAMILY "):
        return _handle_family(db, org_id, session, phone_number, raw, client)

    # 14. Returns & Refunds
    if action_key in ("RETURNS", "REFUND", "REFUNDS"):
        return _handle_returns_refunds(db, org_id, session, phone_number, client)

    # 15. Fallback Default
    reply = (
        "❓ I didn't recognize that command.\n\n"
        "Reply *MENU* to see all options, or:\n"
        "• *BROWSE* - View categories\n"
        "• *SEARCH <product>* - Find items\n"
        "• *CART* - View cart\n"
        "• *TRACK* - Track order\n"
        "• *HELP* - Talk to customer support"
    )
    client.send_text(phone_number, reply)
    return reply


def _handle_checkout(
    db: Session,
    org_id: int,
    session: WhatsAppSession,
    phone_number: str,
    cart_items: list[dict[str, Any]],
    client: WhatsAppClient,
) -> str:
    """Generate a secure, server-authoritative checkout link.

    STRICT PAYMENT SECURITY: Never collect card numbers, CVVs, or OTPs inside WhatsApp chat!
    """
    if not cart_items:
        reply = "🛒 Your cart is empty. Please add items before checking out. Reply BROWSE to see products."
        client.send_text(phone_number, reply)
        return reply

    context = dict(session.context_data or {})
    fulfillment = context.get("fulfillment_type", "delivery")
    is_pickup = fulfillment == "pickup"

    total = sum(Decimal(i["unit_price"]) * i["quantity"] for i in cart_items)
    delivery_fee = Decimal("0.00") if is_pickup else Decimal("40.00")
    grand_total = total + delivery_fee

    addr = context.get("delivery_address")
    addr_line = f"\n• Delivery Address: *{addr}*" if addr and not is_pickup else ""
    fulfillment_line = f"• Fulfillment: *{'Store Pickup' if is_pickup else 'Home Delivery'}*{addr_line}"

    # Create secure token
    checkout_token = f"wa_{session.id}_{uuid4().hex[:16]}"
    session_ctx = dict(session.context_data or {})
    session_ctx["checkout_token"] = checkout_token
    session_ctx["checkout_amount"] = str(grand_total)
    update_session(db, session, state=WhatsAppSessionState.CHECKOUT, context_updates=session_ctx)

    checkout_url = f"https://dealsmart.local/checkout?token={checkout_token}"
    reply = (
        "🛍️ *DealsMart Checkout Summary:*\n\n"
        f"{fulfillment_line}\n"
        f"• Items Subtotal: *{_format_currency(total)}*\n"
        f"• Delivery Fee: *{_format_currency(delivery_fee)}*\n"
        f"• *Grand Total:* *{_format_currency(grand_total)}*\n\n"
        f"🔗 *Complete Your Order Securely:*\n{checkout_url}\n\n"
        "🛡️ *Payment Security Notice:*\n"
        "DealsMart *NEVER* asks for credit/debit card numbers, CVVs, or bank OTPs inside WhatsApp. "
        "Complete your payment on the official link above or choose Cash on Delivery at checkout."
    )
    client.send_text(phone_number, reply)
    return reply


def _handle_tracking(
    db: Session,
    org_id: int,
    session: WhatsAppSession,
    phone_number: str,
    raw_text: str,
    client: WhatsAppClient,
) -> str:
    """Look up order and delivery status by reference or latest customer order."""
    cust_id = session.customer_id
    ref_match = re.search(r"TRACK\s+([A-Z0-9_\-]+)", raw_text, re.IGNORECASE)
    order = None

    if ref_match:
        ref = ref_match.group(1).strip()
        order = db.scalar(select(Order).where(Order.org_id == org_id, Order.reference.ilike(ref)))
    elif cust_id:
        order = db.scalar(
            select(Order)
            .where(Order.org_id == org_id, Order.customer_id == cust_id)
            .order_by(Order.id.desc())
        )

    if not order:
        reply = (
            "📦 *Track Order:*\n\n"
            "No active order found. If you have an order reference number, reply `TRACK <order_reference>`.\n"
            "Example: `TRACK ORD-10023`"
        )
        client.send_text(phone_number, reply)
        return reply

    status_str = order.status.value.replace("_", " ").title()
    driver_info = ""
    if order.status == OrderStatus.OUT_FOR_DELIVERY:
        driver_info = "\n🚴 *Delivery Partner:* On the way to your address."

    reply = (
        f"📦 *Order Status: {order.reference}*\n\n"
        f"• Current Status: *{status_str}*\n"
        f"• Payment: *{order.payment_status.value.title()}* ({order.payment_method.value.replace('_', ' ').title()})\n"
        f"• Total: *{_format_currency(order.grand_total)}*\n"
        f"• Placed: {order.created_at.strftime('%d %b %Y, %I:%M %p')}"
        f"{driver_info}\n\n"
        "Reply HELP if you need assistance with this order."
    )
    client.send_text(phone_number, reply)
    return reply


def _handle_family(
    db: Session,
    org_id: int,
    session: WhatsAppSession,
    phone_number: str,
    raw_text: str,
    client: WhatsAppClient,
) -> str:
    """Family shopping contributions via WhatsApp with approval verification."""
    cust_id = session.customer_id
    hh_id = session.household_id

    if not cust_id:
        link = db.scalar(
            select(WhatsAppAccountLink).where(
                WhatsAppAccountLink.phone_number == phone_number,
                WhatsAppAccountLink.is_verified.is_(True),
            )
        )
        if link:
            cust_id = link.customer_id
            session.customer_id = cust_id
    if cust_id and not hh_id:
        mem = db.scalar(
            select(HouseholdMember).where(
                HouseholdMember.customer_id == cust_id,
                HouseholdMember.status == "active",
            )
        )
        if mem:
            hh_id = mem.household_id
            session.household_id = hh_id

    if not cust_id or not hh_id:
        reply = (
            "👨‍👩‍👧 *Family Shopping:*\n\n"
            "Your WhatsApp number is not linked to a DealsMart Household account yet.\n"
            "To join your family's shared cart and lists, open the DealsMart app -> Account -> Family Shopping."
        )
        client.send_text(phone_number, reply)
        return reply

    hh = db.get(Household, hh_id)
    member = db.scalar(
        select(HouseholdMember).where(
            HouseholdMember.household_id == hh_id,
            HouseholdMember.customer_id == cust_id,
        )
    )

    # Command: FAMILY CART ADD <sku_id> [quantity] (Shared cart contribution with teen approval)
    cart_add_match = re.match(r"^FAMILY\s+CART\s+ADD\s+(\d+)(?:\s+(\d+))?$", raw_text, re.IGNORECASE)
    if cart_add_match:
        sku_id = int(cart_add_match.group(1))
        qty = int(cart_add_match.group(2) or 1)
        sku = db.get(Sku, sku_id)
        prod = db.get(Product, sku.product_id) if sku else None
        if not sku or not prod or prod.org_id != org_id:
            reply = "Invalid SKU. Reply SEARCH to find products."
            client.send_text(phone_number, reply)
            return reply

        is_teen = member and member.role == HouseholdMemberRole.TEEN
        approval_status = CartItemApprovalStatus.PENDING_APPROVAL if is_teen else CartItemApprovalStatus.APPROVED

        existing = db.scalar(
            select(HouseholdCartItem).where(
                HouseholdCartItem.household_id == hh_id,
                HouseholdCartItem.sku_id == sku_id,
                HouseholdCartItem.added_by_customer_id == cust_id,
            )
        )
        if existing:
            existing.quantity += qty
            existing.status = approval_status
        else:
            hh_item = HouseholdCartItem(
                household_id=hh_id,
                sku_id=sku_id,
                added_by_customer_id=cust_id,
                quantity=qty,
                status=approval_status,
            )
            db.add(hh_item)
        db.flush()

        if is_teen:
            note = (
                f"⏳ Added *{qty}x {prod.name}* to *{hh.name}*'s shared cart.\n\n"
                f"⚠️ *Approval Required:* As a teen member, an adult family member must approve this item before checkout."
            )
        else:
            note = f"✅ Added *{qty}x {prod.name}* to *{hh.name}*'s shared cart (Approved)."
        client.send_text(phone_number, note)
        return note

    # Command: FAMILY ADD <item_name> [quantity]
    add_match = re.match(r"^FAMILY\s+ADD\s+(.+)$", raw_text, re.IGNORECASE)
    if add_match:
        item_text = add_match.group(1).strip()
        # Find default shopping list
        s_list = db.scalar(
            select(HouseholdShoppingList).where(
                HouseholdShoppingList.household_id == hh_id,
            ).order_by(HouseholdShoppingList.id.asc())
        )
        if not s_list:
            s_list = HouseholdShoppingList(
                household_id=hh_id,
                name="Family Essentials",
                is_default=True,
                created_by_id=cust_id,
                created_at=utcnow(),
            )
            db.add(s_list)
            db.flush()

        new_item = HouseholdShoppingListItem(
            list_id=s_list.id,
            item_name=item_text,
            quantity=1,
            added_by_id=cust_id,
            is_checked=False,
            created_at=utcnow(),
        )
        db.add(new_item)
        db.flush()

        role_note = ""
        if member and member.role == HouseholdMemberRole.TEEN:
            role_note = "\n⏳ _Item marked for adult family approval._"

        reply = (
            f"✅ Added *'{item_text}'* to *{hh.name}*'s shopping list!{role_note}\n\n"
            f"Family members can see this in the DealsMart app."
        )
        client.send_text(phone_number, reply)
        return reply

    # Command: FAMILY LIST / FAMILY
    lists = db.scalars(
        select(HouseholdShoppingList).where(HouseholdShoppingList.household_id == hh_id)
    ).all()
    item_count = sum(len(shopping_list.items) for shopping_list in lists)
    role_title = member.role.value.title() if member else "Member"

    reply = (
        f"👨‍👩‍👧 *{hh.name} — Family Shopping:*\n\n"
        f"• Your Role: *{role_title}*\n"
        f"• Active Shopping Lists: {len(lists)} ({item_count} items total)\n\n"
        f"👉 To add an item: reply `FAMILY ADD <item_name>`\n"
        f"Example: `FAMILY ADD Organic Brown Bread`"
    )
    client.send_text(phone_number, reply)
    return reply


def _handle_help(
    db: Session,
    org_id: int,
    session: WhatsAppSession,
    phone_number: str,
    client: WhatsAppClient,
) -> str:
    """Create support ticket or provide contact assistance."""
    cust_id = session.customer_id
    if not cust_id:
        link = db.scalar(
            select(WhatsAppAccountLink).where(
                WhatsAppAccountLink.phone_number == phone_number,
                WhatsAppAccountLink.is_verified.is_(True),
            )
        )
        if link:
            cust_id = link.customer_id
            session.customer_id = cust_id

    ticket_ref = None

    if cust_id:
        # Create support ticket in Customer Care system
        ref = f"TIC-{uuid4().hex[:8].upper()}"
        ticket = SupportTicket(
            org_id=org_id,
            customer_id=cust_id,
            reference=ref,
            category=TicketCategory.OTHER,
            status=TicketStatus.OPEN,
            subject="WhatsApp Support Request",
            idempotency_key=f"wa_help_{session.id}_{uuid4().hex[:8]}",
            created_at=utcnow(),
        )
        db.add(ticket)
        db.flush()

        msg = SupportMessage(
            org_id=org_id,
            ticket_id=ticket.id,
            author_type="customer",
            author_customer_id=cust_id,
            body=f"Customer requested assistance via WhatsApp ({phone_number}).",
            created_at=utcnow(),
        )
        db.add(msg)
        db.flush()
        ticket_ref = ticket.reference

    ref_text = f"\nYour Support Ticket Reference: *{ticket_ref}*" if ticket_ref else ""
    reply = (
        "🤝 *DealsMart Customer Support:*\n\n"
        "Our support team is here to help with orders, delivery, refunds, or product queries."
        f"{ref_text}\n\n"
        "• Phone: +91 800-DEALSMART\n"
        "• Email: support@dealsmart.com\n"
        "• Hours: 7:00 AM – 10:00 PM (Daily)\n\n"
        "Reply MENU to return to shopping."
    )
    client.send_text(phone_number, reply)
    return reply


def _handle_returns_refunds(
    db: Session,
    org_id: int,
    session: WhatsAppSession,
    phone_number: str,
    client: WhatsAppClient,
) -> str:
    cust_id = session.customer_id
    if not cust_id:
        reply = (
            "📦 *Returns & Refunds:*\n\n"
            "To view your refund status, please log into your account on the DealsMart app or link your phone number."
        )
        client.send_text(phone_number, reply)
        return reply

    returns = db.scalars(
        select(ReturnRequest)
        .where(ReturnRequest.customer_id == cust_id)
        .order_by(ReturnRequest.id.desc())
        .limit(3)
    ).all()

    if not returns:
        reply = (
            "📦 *Returns & Refunds:*\n\n"
            "You have no recent return or refund requests on record.\n"
            "If you need to return an item from an order, open the order details in the DealsMart app and tap 'Request Return'."
        )
        client.send_text(phone_number, reply)
        return reply

    lines = ["📦 *Recent Returns & Refunds:*"]
    for r in returns:
        lines.append(
            f"• Request #{r.id} (Order #{r.order_id})\n"
            f"  Status: *{r.status.value.replace('_', ' ').title()}*\n"
            f"  Reason: {r.reason}"
        )
    lines.append("\nFor questions, reply HELP to speak with support.")
    reply = "\n".join(lines)
    client.send_text(phone_number, reply)
    return reply


# -----------------------------------------------------------------------------
# Outbox & Retry Queue Processing
# -----------------------------------------------------------------------------

def enqueue_outbox(
    db: Session,
    org_id: int,
    phone_number: str,
    payload: dict[str, Any],
    template_name: str | None = None,
) -> WhatsAppOutbox:
    norm_phone = normalize_phone(phone_number)
    outbox = WhatsAppOutbox(
        org_id=org_id,
        phone_number=norm_phone,
        template_name=template_name,
        payload=payload,
        status="pending",
        retry_count=0,
        max_retries=3,
        next_retry_at=utcnow(),
        created_at=utcnow(),
    )
    db.add(outbox)
    db.flush()
    return outbox


def process_outbox_queue(db: Session, limit: int = 20) -> int:
    """Process pending outbound WhatsApp messages with exponential backoff."""
    now = utcnow()
    items = db.scalars(
        select(WhatsAppOutbox)
        .where(
            WhatsAppOutbox.status == "pending",
            WhatsAppOutbox.next_retry_at <= now,
        )
        .order_by(WhatsAppOutbox.next_retry_at.asc())
        .limit(limit)
    ).all()

    sent_count = 0
    for item in items:
        client = WhatsAppClient(db, item.org_id)
        res = client._send(
            item.payload,
            item.phone_number,
            "template" if item.template_name else "text",
            item.template_name or "Outbound Message",
        )
        if res.get("status") in ("mock_delivered", "sent"):
            item.status = "sent"
            sent_count += 1
        else:
            item.retry_count += 1
            item.last_error = str(res.get("error", "Unknown error"))
            if item.retry_count >= item.max_retries:
                item.status = "dead_letter"
            else:
                backoff_seconds = 60 * (2 ** item.retry_count)
                item.next_retry_at = now + timedelta(seconds=backoff_seconds)
    db.flush()
    return sent_count
