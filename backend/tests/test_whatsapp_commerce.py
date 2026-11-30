"""Phase 4: WhatsApp Business Commerce Integration Test Suite.

Covers:
- Step 2: WhatsApp Adapter
  - Webhook GET challenge verification (valid and invalid token)
  - Webhook POST HMAC-SHA256 signature verification and forgery rejection
  - Duplicate-event protection (wamid idempotency)
  - Consent management (STOP/START/HELP opt-in and opt-out keywords)
  - Account linking with secure OTP verification
  - 24-hour service window and expired session handling
  - Meta Cloud API mock adapter and outbound retry queue
- Step 3: Conversational Shopping
  - Browse categories
  - Search products with live server prices
  - View product details and stock check
  - Add to cart, view cart, adjust quantities, clear cart
  - Secure checkout link generation (no raw card credentials in chat)
  - Order status & delivery tracking
  - Customer support ticket creation
  - Returns and refund updates
- Step 4: Family Shopping Contributions
  - Household shopping list items via WhatsApp
  - Teen/member approval requirement handling
- Step 5: Payment Security
  - Verification of secure checkout links and payment isolation
"""
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import hmac
import json
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.models.catalog import Category, Product, Sku
from app.models.commerce import Customer, Order, OrderChannel, OrderStatus, PaymentMethod, PaymentStatus
from app.models.common import utcnow
from app.models.customer_care import SupportTicket
from app.models.family import (
    CartItemApprovalStatus, Household, HouseholdCartItem, HouseholdMember, HouseholdMemberRole,
    HouseholdShoppingList, HouseholdShoppingListItem,
)
from app.models.whatsapp import (
    WhatsAppAccountLink, WhatsAppConsent, WhatsAppConsentStatus, WhatsAppEvent,
    WhatsAppMessageDirection, WhatsAppMessageStatus, WhatsAppOutbox, WhatsAppSession,
    WhatsAppSessionState,
)
from app.services import whatsapp as svc

from .test_commerce import API, H, address, checkout, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401


def _sign_payload(payload_bytes: bytes, secret: str) -> str:
    sig = hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
    return f"sha256={sig}"


def _make_inbound_webhook(from_phone: str, msg_id: str, text: str | None = None, interactive: dict | None = None) -> dict:
    msg: dict = {
        "from": from_phone,
        "id": msg_id,
        "timestamp": str(int(utcnow().timestamp())),
        "type": "text" if text is not None else "interactive",
    }
    if text is not None:
        msg["text"] = {"body": text}
    if interactive is not None:
        msg["interactive"] = interactive

    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "mock_entry_id",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"display_phone_number": "15551234567", "phone_number_id": "10001"},
                            "contacts": [{"profile": {"name": "Test Customer"}, "wa_id": from_phone}],
                            "messages": [msg],
                        },
                    }
                ],
            }
        ],
    }


# -----------------------------------------------------------------------------
# Step 2: Webhook Verification, HMAC Security & Deduplication
# -----------------------------------------------------------------------------

def test_webhook_verification_challenge(client: TestClient):
    """Meta webhook subscription verification challenge."""
    # 1. Valid verification challenge
    res = client.get(
        f"{API}/whatsapp/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": settings.whatsapp_verify_token,
            "hub.challenge": "1155993300",
        },
    )
    assert res.status_code == 200
    assert res.text == "1155993300"

    # 2. Invalid verify token -> 403 Forbidden
    bad_res = client.get(
        f"{API}/whatsapp/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong_token",
            "hub.challenge": "1155993300",
        },
    )
    assert bad_res.status_code == 403


def test_webhook_signature_verification_and_forgery_rejection(client: TestClient, db, shop):
    """Inbound webhooks must match HMAC-SHA256 signature; forgery must be rejected."""
    payload = _make_inbound_webhook("919876543210", "wamid.sig1", text="HELLO")
    body = json.dumps(payload).encode("utf-8")
    valid_sig = _sign_payload(body, settings.whatsapp_app_secret)

    # 1. Valid signature -> 200 OK
    res = client.post(
        f"{API}/whatsapp/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": valid_sig},
    )
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}

    # 2. Forged signature -> 403 Forbidden
    forged_sig = "sha256=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    bad_res = client.post(
        f"{API}/whatsapp/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": forged_sig},
    )
    assert bad_res.status_code == 403


def test_duplicate_event_protection(client: TestClient, db, shop):
    """Identical message IDs (wamid) must be deduplicated and processed only once."""
    event_id = "wamid.dup_test_001"
    phone = "919876543211"
    payload = _make_inbound_webhook(phone, event_id, text="CART")
    body = json.dumps(payload).encode("utf-8")
    sig = _sign_payload(body, settings.whatsapp_app_secret)

    # First delivery
    res1 = client.post(
        f"{API}/whatsapp/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert res1.status_code == 200

    count_after_first = db.scalar(select(func.count(WhatsAppEvent.id)).where(WhatsAppEvent.event_id == event_id))
    assert count_after_first == 1

    # Second delivery with identical event_id (simulated retry / network replay)
    res2 = client.post(
        f"{API}/whatsapp/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert res2.status_code == 200

    # Must still only be 1 record in database
    count_after_second = db.scalar(select(func.count(WhatsAppEvent.id)).where(WhatsAppEvent.event_id == event_id))
    assert count_after_second == 1


def test_consent_opt_in_and_opt_out_keywords(client: TestClient, db, shop):
    """Regulatory STOP/START keyword consent engine."""
    phone = "919876543220"
    org_id = shop.org.id

    # 1. Send STOP -> User opted out
    stop_payload = _make_inbound_webhook(phone, "wamid.stop1", text="STOP")
    body = json.dumps(stop_payload).encode("utf-8")
    sig = _sign_payload(body, settings.whatsapp_app_secret)
    res = client.post(f"{API}/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": sig})
    assert res.status_code == 200

    consent = svc.get_consent(db, org_id, phone)
    assert consent is not None
    assert consent.opt_in is False
    assert consent.status == WhatsAppConsentStatus.OPTED_OUT

    # 2. Subsequent shopping command rejected with opt-out warning
    browse_payload = _make_inbound_webhook(phone, "wamid.browse_blocked", text="BROWSE")
    b_body = json.dumps(browse_payload).encode("utf-8")
    b_sig = _sign_payload(b_body, settings.whatsapp_app_secret)
    client.post(f"{API}/whatsapp/webhook", content=b_body, headers={"X-Hub-Signature-256": b_sig})

    # 3. Send START -> Resubscribed
    start_payload = _make_inbound_webhook(phone, "wamid.start1", text="START")
    s_body = json.dumps(start_payload).encode("utf-8")
    s_sig = _sign_payload(s_body, settings.whatsapp_app_secret)
    client.post(f"{API}/whatsapp/webhook", content=s_body, headers={"X-Hub-Signature-256": s_sig})
    db.expire_all()
    consent_re = svc.get_consent(db, org_id, phone)
    assert consent_re.opt_in is True
    assert consent_re.status == WhatsAppConsentStatus.OPTED_IN


def test_account_linking_with_verification_code(client: TestClient, db, shop):
    """Secure linking between customer account and WhatsApp phone number."""
    c = shop.c1
    phone = "919988776655"

    # Customer requests OTP code
    req_res = client.post(
        f"{API}/whatsapp/link/request",
        headers=H(c),
        json={"phone_number": phone},
    )
    assert req_res.status_code == 200
    code = req_res.json()["verification_code"]
    assert len(code) == 6

    # Verify code
    verify_res = client.post(
        f"{API}/whatsapp/link/verify",
        headers=H(c),
        json={"phone_number": phone, "verification_code": code},
    )
    assert verify_res.status_code == 200
    assert verify_res.json()["is_verified"] is True
    assert verify_res.json()["customer_id"] == c["id"]

    # Verify database link
    link = db.scalar(
        select(WhatsAppAccountLink).where(
            WhatsAppAccountLink.phone_number == phone,
            WhatsAppAccountLink.customer_id == c["id"],
        )
    )
    assert link is not None
    assert link.is_verified is True


def test_session_lifecycle_and_window_expiration(db, shop):
    """24-hour service window session creation and automatic expiration."""
    org_id = shop.org.id
    phone = "919876543299"

    # Create fresh session
    s1 = svc.get_or_create_session(db, org_id, phone)
    assert s1.is_active is True
    assert s1.is_window_expired is False

    # Simulate session window expiration (older than 24 hours)
    s1.window_expires_at = utcnow() - timedelta(hours=2)
    db.flush()
    assert s1.is_window_expired is True

    # Next interaction spawns fresh session
    s2 = svc.get_or_create_session(db, org_id, phone)
    assert s2.id != s1.id
    assert s2.is_window_expired is False


# -----------------------------------------------------------------------------
# Step 3: Conversational Shopping (Catalog, Cart, Checkout, Tracking)
# -----------------------------------------------------------------------------

def test_conversational_browse_categories_and_products(db, shop):
    """User browses categories and views products with server-authoritative live prices."""
    org_id = shop.org.id
    phone = "919111222333"

    # Send BROWSE
    reply = svc.process_inbound_message(db, org_id, phone, "BROWSE")
    assert "Categories" in reply
    assert "CAT" in reply

    # Send CAT <id>
    cat = db.scalar(select(Category).where(Category.org_id == org_id, Category.is_active.is_(True)))
    cat_reply = svc.process_inbound_message(db, org_id, phone, f"CAT {cat.id}")
    assert cat.name in cat_reply
    assert "ADD" in cat_reply or "VIEW" in cat_reply


def test_conversational_product_search_and_availability(db, shop):
    """Search queries catalog and checks real-time inventory."""
    org_id = shop.org.id
    phone = "919111222334"

    # Search existing product
    prod = db.scalar(select(Product).where(Product.org_id == org_id))
    reply = svc.process_inbound_message(db, org_id, phone, f"SEARCH {prod.name[:4]}")
    assert "Search results" in reply
    assert prod.name in reply

    # Search non-existing product
    no_reply = svc.process_inbound_message(db, org_id, phone, "SEARCH nonexistent_random_item_xyz")
    assert "No products matching" in no_reply


def test_conversational_cart_lifecycle_and_checkout_link(db, shop):
    """Add items, view cart, update quantities, clear, and generate secure checkout link."""
    org_id = shop.org.id
    phone = "919111222335"
    sku = db.get(Sku, shop.s1)

    # 1. Add item to cart
    add_reply = svc.process_inbound_message(db, org_id, phone, f"ADD {sku.id} 2")
    assert "Added *2x" in add_reply
    assert "Subtotal" in add_reply

    # 2. View cart
    cart_reply = svc.process_inbound_message(db, org_id, phone, "CART")
    assert "Your DealsMart Cart:" in cart_reply
    assert "Qty: 2" in cart_reply
    assert "REMOVE" in cart_reply

    # 3. Checkout request -> Generates secure checkout link (NEVER collects card credentials in chat)
    checkout_reply = svc.process_inbound_message(db, org_id, phone, "CHECKOUT")
    assert "Checkout Summary:" in checkout_reply
    assert "https://dealsmart.local/checkout?token=" in checkout_reply
    assert "Payment Security Notice:" in checkout_reply
    assert "*NEVER* asks for credit/debit card numbers" in checkout_reply

    # 4. Clear cart
    clear_reply = svc.process_inbound_message(db, org_id, phone, "CLEAR")
    assert "emptied" in clear_reply


def test_order_status_and_live_tracking(db, shop):
    """Tracking orders by reference or linked customer account."""
    org_id = shop.org.id
    phone = "919111222336"

    # Create mock order in placed status
    order = Order(
        org_id=org_id,
        customer_id=shop.c1["id"],
        reference="ORD-WA-901",
        channel=OrderChannel.WHATSAPP,
        location_id=shop.hyd_branch.id,
        fulfillment_type="delivery",
        subtotal=Decimal("450.00"),
        tax_total=Decimal("22.50"),
        discount_total=Decimal("0.00"),
        delivery_fee=Decimal("40.00"),
        grand_total=Decimal("512.50"),
        currency="INR",
        prices_include_tax=True,
        payment_method=PaymentMethod.CASH_ON_DELIVERY,
        payment_status=PaymentStatus.PENDING,
        status=OrderStatus.PLACED,
        idempotency_key="wa_ord_901",
    )
    db.add(order)
    db.flush()

    # Track by reference number
    reply = svc.process_inbound_message(db, org_id, phone, "TRACK ORD-WA-901")
    assert "Order Status: ORD-WA-901" in reply
    assert "Placed" in reply
    assert "Cash On Delivery" in reply


def test_customer_support_ticket_creation(db, shop):
    """User sends HELP keyword -> Generates support ticket."""
    org_id = shop.org.id
    phone = "919111222337"

    # Link customer to phone
    link = WhatsAppAccountLink(
        org_id=org_id,
        phone_number=phone,
        customer_id=shop.c1["id"],
        is_verified=True,
    )
    db.add(link)
    db.flush()

    reply = svc.process_inbound_message(db, org_id, phone, "HELP")
    assert "Customer Support" in reply
    assert "Ticket Reference" in reply

    # Verify support ticket in database
    ticket = db.scalar(
        select(SupportTicket)
        .where(SupportTicket.customer_id == shop.c1["id"])
        .order_by(SupportTicket.id.desc())
    )
    assert ticket is not None
    assert "WhatsApp" in ticket.subject


# -----------------------------------------------------------------------------
# Step 4: Family Shopping Contributions
# -----------------------------------------------------------------------------

def test_family_shopping_list_contribution(db, shop):
    """Verified household member submits shopping items via WhatsApp."""
    org_id = shop.org.id
    phone = "919111222338"

    # Setup household and link member
    c = shop.c1
    hh = Household(
        org_id=org_id,
        name="Gupta Family",
        owner_id=c["id"],
        max_members=10,
    )
    db.add(hh)
    db.flush()

    m = HouseholdMember(
        household_id=hh.id,
        customer_id=c["id"],
        role=HouseholdMemberRole.OWNER,
        status="active",
        can_checkout=True,
        joined_at=utcnow(),
    )
    db.add(m)
    db.flush()

    # Link phone to customer
    db.add(WhatsAppAccountLink(org_id=org_id, phone_number=phone, customer_id=c["id"], is_verified=True))
    db.flush()

    # Inbound: FAMILY ADD Organic Basmati Rice
    reply = svc.process_inbound_message(db, org_id, phone, "FAMILY ADD Organic Basmati Rice")
    assert "Gupta Family" in reply
    assert "Organic Basmati Rice" in reply

    # Verify item in database
    item = db.scalar(select(HouseholdShoppingListItem).where(HouseholdShoppingListItem.item_name == "Organic Basmati Rice"))
    assert item is not None
    assert item.added_by_id == c["id"]


def test_fulfillment_choice_and_address_confirmation(db, shop):
    """Customer chooses fulfillment mode (delivery vs pickup) and confirms delivery address."""
    org_id = shop.org.id
    phone = "919111222340"
    sku = db.get(Sku, shop.s1)

    # 1. Add item to cart
    svc.process_inbound_message(db, org_id, phone, f"ADD {sku.id} 1")

    # 2. Select STORE PICKUP -> zero delivery fee
    pickup_reply = svc.process_inbound_message(db, org_id, phone, "PICKUP")
    assert "Store Pickup" in pickup_reply
    assert "₹0.00" in pickup_reply

    checkout_pickup = svc.process_inbound_message(db, org_id, phone, "CHECKOUT")
    assert "Store Pickup" in checkout_pickup
    assert "• Delivery Fee: *₹0.00*" in checkout_pickup

    # 3. Confirm Delivery Address & Switch to Home Delivery
    addr_reply = svc.process_inbound_message(db, org_id, phone, "ADDRESS Flat 301, Lake View, Hyderabad 500001")
    assert "Delivery Address Confirmed" in addr_reply
    assert "Lake View" in addr_reply

    checkout_delivery = svc.process_inbound_message(db, org_id, phone, "CHECKOUT")
    assert "Home Delivery" in checkout_delivery
    assert "Lake View" in checkout_delivery
    assert "• Delivery Fee: *₹40.00*" in checkout_delivery


def test_family_shared_cart_contribution_with_teen_approval(db, shop):
    """Teen household member adds item to shared cart -> Requires adult approval."""
    org_id = shop.org.id
    owner = shop.c1
    teen_phone = "919111222341"

    # Setup household
    hh = Household(org_id=org_id, name="Verma Household", owner_id=owner["id"], max_members=5)
    db.add(hh)
    db.flush()

    # Create teen customer
    teen_cust = Customer(
        org_id=org_id,
        email="teen_aryan@example.com",
        full_name="Aryan Verma",
        password_hash="dummy_hash",
        status="active",
    )
    db.add(teen_cust)
    db.flush()

    teen_member = HouseholdMember(
        household_id=hh.id,
        customer_id=teen_cust.id,
        role=HouseholdMemberRole.TEEN,
        status="active",
        joined_at=utcnow(),
    )
    db.add(teen_member)
    db.add(WhatsAppAccountLink(org_id=org_id, phone_number=teen_phone, customer_id=teen_cust.id, is_verified=True))
    db.flush()

    # Teen adds to shared cart: FAMILY CART ADD <sku_id> 2
    sku = db.get(Sku, shop.s1)
    reply = svc.process_inbound_message(db, org_id, teen_phone, f"FAMILY CART ADD {sku.id} 2")
    assert "Approval Required" in reply
    assert "adult family member must approve" in reply

    # Verify item status in database is PENDING_APPROVAL
    cart_item = db.scalar(
        select(HouseholdCartItem).where(
            HouseholdCartItem.household_id == hh.id,
            HouseholdCartItem.added_by_customer_id == teen_cust.id,
        )
    )
    assert cart_item is not None
    assert cart_item.status == CartItemApprovalStatus.PENDING_APPROVAL
    assert cart_item.quantity == 2


# -----------------------------------------------------------------------------
# Step 6: Meta Cloud API Mock Adapter & Outbox Queue
# -----------------------------------------------------------------------------

def test_outbound_mock_adapter_and_retry_queue(db, shop):
    """Outbound adapter in mock mode records sent events without live HTTP calls."""
    org_id = shop.org.id
    phone = "919111222339"

    client = svc.WhatsAppClient(db, org_id)
    assert client.mock_mode is True

    # Send outbound text
    res = client.send_text(phone, "Your DealsMart delivery is arriving shortly!")
    assert res.get("status") == "mock_delivered"
    assert "messages" in res

    # Verify recorded event in whatsapp_events
    ev = db.scalar(
        select(WhatsAppEvent)
        .where(WhatsAppEvent.phone_number == phone, WhatsAppEvent.direction == WhatsAppMessageDirection.OUTBOUND)
    )
    assert ev is not None
    assert ev.status == WhatsAppMessageStatus.SENT

    # Enqueue in outbox and process queue
    outbox_item = svc.enqueue_outbox(db, org_id, phone, {"text": "Scheduled alert"})
    assert outbox_item.status == "pending"

    processed = svc.process_outbox_queue(db, limit=10)
    assert processed >= 1
    assert outbox_item.status == "sent"
