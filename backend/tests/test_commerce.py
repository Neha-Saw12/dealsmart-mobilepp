"""Phase 7A: customers, catalog, cart, checkout, orders, inventory reservations, fulfillment. Real PostgreSQL."""
import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app.core.permissions import Role
from app.core.security import create_access_token
from app.main import app
from app.models import InventoryMovement, Order, OrderStatusEvent, Product
from app.models.common import utcnow
from app.services import commerce

from .test_transfers import bal, env  # noqa: F401

API = "/api/v1"
PW = "correct-horse-1"


@pytest.fixture(autouse=True)
def reset_auth_limiter():
    from app.core.ratelimit import limiter
    limiter.clear()
    yield


@pytest.fixture
def shop(env, client, db):  # noqa: F811
    """HYD-BR1 sells online: pickup + delivery (fee 40, PIN 500001), prices exclusive of tax. A1 price 1, 5% tax."""
    w = env
    db.execute(update(Product).values(status="ACTIVE", tax_rate_pct=Decimal(5)))
    w.br_admin = w.user(Role.BRANCH_ADMIN, locations=[w.hyd_branch])
    db.commit()
    for sid, q in ((w.s1, 10), (w.s2, 3)):
        assert client.post(f"{API}/inventory/receipts", headers=w.h(w.super, f"br-seed-{sid}-01"),
                           json={"location_id": w.hyd_branch.id, "sku_id": sid, "quantity": q}).status_code == 201
    r = client.put(f"{API}/orders/settings/{w.hyd_branch.id}", headers=w.h(w.super), json={
        "online_orders_enabled": True, "pickup_enabled": True, "delivery_enabled": True, "delivery_fee": "40",
        "serviceable_postal_codes": ["500001"], "prices_include_tax": False})
    assert r.status_code == 200, r.text
    w.c1 = customer(client, "asha@example.com")
    w.c2 = customer(client, "ravi@example.com")
    return w


def registration_code(email, org="DM", deliver=True) -> str:
    """The newest registration code for this e-mail, read from its sealed outbox event (as the e-mail worker would).
    deliver=True marks the event handled, so later mailbox assertions only see the e-mails a test triggers itself."""
    from app.core import mfa as crypto
    from app.core.db import SessionLocal
    from app.models import AuthCodePurpose, Customer, CustomerAuthCode, Organization, OutboxEvent, OutboxStatus
    with SessionLocal() as s:
        row = s.scalar(select(CustomerAuthCode).join(Customer, Customer.id == CustomerAuthCode.customer_id)
                       .join(Organization, Organization.id == Customer.org_id)
                       .where(Organization.code == org, Customer.email == email.lower(), CustomerAuthCode.purpose == AuthCodePurpose.REGISTRATION)
                       .order_by(CustomerAuthCode.id.desc()).limit(1))
        ev = s.scalar(select(OutboxEvent).where(OutboxEvent.dedup_key == f"cauth:{row.id}"))
        code = crypto.unseal(ev.payload["sealed"], f"cauth:{row.id}")
        if deliver:
            ev.status, ev.payload = OutboxStatus.DONE, {"code_id": row.id, "sealed": None}
            s.commit()
        return code


def customer(client, email, org="DM"):
    r = client.post(f"{API}/customer/auth/register", json={"org_code": org, "full_name": email.split("@")[0].title(),
                                                           "email": email, "password": PW})
    assert r.status_code == 202, r.text
    r = client.post(f"{API}/customer/auth/register/confirm", json={"org_code": org, "email": email, "code": registration_code(email, org),
                                                                   "password": PW})
    assert r.status_code == 200, r.text
    tok = r.json()["access_token"]
    me = client.get(f"{API}/customer/me", headers={"Authorization": f"Bearer {tok}"}).json()
    return {"Authorization": f"Bearer {tok}", "id": me["id"]}


def H(c, key=None):
    h = {"Authorization": c["Authorization"]}
    if key:
        h["Idempotency-Key"] = key
    return h


def fill_cart(client, w, c, items):
    assert client.put(f"{API}/customer/cart/location", headers=H(c), json={"location_id": w.hyd_branch.id}).status_code == 200
    for sid, q in items:
        r = client.post(f"{API}/customer/cart/items", headers=H(c), json={"sku_id": sid, "quantity": q})
        assert r.status_code == 200, r.text


def address(client, c, pin="500001"):
    return client.post(f"{API}/customer/addresses", headers=H(c), json={
        "label": "Home", "recipient_name": "Asha", "phone": "+91 90000 00000", "line1": "1 MG Road", "city": "Hyderabad",
        "state": "Telangana", "postal_code": pin}).json()["id"]


def checkout(client, c, **body):
    return client.post(f"{API}/customer/checkout/preview", headers=H(c), json={"fulfillment_type": "pickup", "payment_method": "pay_at_pickup", **body})


def place(client, c, key="order-key-0001", **body):
    q = checkout(client, c, **body).json()
    return client.post(f"{API}/customer/orders", headers=H(c, key), json={
        "fulfillment_type": q["fulfillment_type"], "payment_method": q["payment_method"], "address_id": body.get("address_id"),
        "checkout_token": q["checkout_token"]})


# 1, 2, 3, 4: identity and isolation -----------------------------------------------------------------------------

def test_customer_registration_and_token_separation(client, shop):
    w = shop
    # an existing e-mail gets the same reply as a new one (no enumeration) and never a second account: see test_customer_care
    assert client.post(f"{API}/customer/auth/register", json={"org_code": "DM", "full_name": "Dup", "email": "asha@example.com",
                                                              "password": PW}).status_code == 202
    assert client.post(f"{API}/customer/auth/register", json={"org_code": "DM", "full_name": "Weak", "email": "w@example.com",
                                                              "password": "short"}).status_code == 422
    assert client.post(f"{API}/customer/auth/register", json={"org_code": "DM", "full_name": "Role", "email": "r@example.com",
                                                              "password": PW, "role": "super_admin"}).json().get("role") is None
    me = client.get(f"{API}/customer/me", headers=H(w.c1)).json()
    assert (me["email"], me["email_verified"]) == ("asha@example.com", True)        # the registration code proved the mailbox
    # a customer token never authenticates staff APIs (even if its id collides with a staff user id) and vice versa
    assert client.get(f"{API}/auth/me", headers=H(w.c1)).status_code == 401
    assert client.get(f"{API}/orders", headers=H(w.c1)).status_code == 401
    assert client.get(f"{API}/customer/me", headers=w.h(w.super)).status_code == 401
    assert client.post(f"{API}/customer/auth/login", json={"org_code": "DM", "email": "asha@example.com", "password": "wrong-password"}).status_code == 401


def test_login_rate_limited(client, shop):
    codes = [client.post(f"{API}/customer/auth/login", json={"org_code": "DM", "email": "flood@example.com", "password": "x" * 10}).status_code
             for _ in range(12)]
    assert codes.count(429) >= 1 and codes[0] == 401


def test_customer_and_org_isolation(client, shop, db):
    w = shop
    a = address(client, w.c1)
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    o = place(client, w.c1).json()
    assert client.get(f"{API}/customer/orders/{o['id']}", headers=H(w.c2)).status_code == 404
    assert client.put(f"{API}/customer/addresses/{a}", headers=H(w.c2), json={"label": "x", "recipient_name": "xx", "phone": "123456",
                      "line1": "abc", "city": "ab", "state": "ab", "postal_code": "1234"}).status_code == 404
    assert client.get(f"{API}/customer/orders", headers=H(w.c2)).json() == []
    other = customer(client, "zed@example.com", org="OTHER")
    assert client.get(f"{API}/customer/orders/{o['id']}", headers=H(other)).status_code == 404
    assert client.get(f"{API}/orders/{o['id']}", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/shop/OTHER/products?location_id={w.hyd_branch.id}").status_code == 422   # not their store


# 5, 6, 7: catalog and cart ---------------------------------------------------------------------------------------

def test_catalog_availability_hides_quantities(client, shop):
    w = shop
    branches = client.get(f"{API}/shop/DM/branches").json()
    assert [(b["id"], b["pickup"], b["delivery"]) for b in branches] == [(w.hyd_branch.id, True, True)]
    prods = client.get(f"{API}/shop/DM/products?location_id={w.hyd_branch.id}").json()
    skus = {s["id"]: s for p in prods for s in p["skus"]}
    assert skus[w.s1]["availability"] == "available" and set(skus[w.s1]) == {"id", "code", "barcode", "attributes", "price", "availability"}
    assert "on_hand" not in str(prods) and "reserved" not in str(prods)
    assert client.get(f"{API}/shop/DM/products?location_id={w.hyd_wh.id}").status_code == 422   # godown does not sell
    assert client.get(f"{API}/shop/DM/products").json()[0]["skus"][0]["availability"] == "unknown"
    assert client.get(f"{API}/shop/NOPE/products").status_code == 404


def test_cart_crud_and_invalid_quantities(client, shop):
    w = shop
    assert client.post(f"{API}/customer/cart/items", headers=H(w.c1), json={"sku_id": w.s1, "quantity": 1}).status_code == 422  # no store
    fill_cart(client, w, w.c1, [(w.s1, 2), (w.s1, 1), (w.s2, 1)])
    cart = client.get(f"{API}/customer/cart", headers=H(w.c1)).json()
    assert {i["sku_id"]: i["quantity"] for i in cart["items"]} == {w.s1: 3, w.s2: 1}
    assert cart["estimate"]["subtotal"] == "4.00" and cart["notice"].startswith("Prices are estimates")
    assert client.patch(f"{API}/customer/cart/items/{w.s1}", headers=H(w.c1), json={"quantity": 5}).json()["items"][0]["quantity"] == 5
    for bad in (0, -1, 1001):
        assert client.post(f"{API}/customer/cart/items", headers=H(w.c1), json={"sku_id": w.s1, "quantity": bad}).status_code == 422
    assert client.post(f"{API}/customer/cart/items", headers=H(w.c1), json={"sku_id": 999999, "quantity": 1}).status_code == 404
    assert len(client.delete(f"{API}/customer/cart/items/{w.s2}", headers=H(w.c1)).json()["items"]) == 1
    assert client.delete(f"{API}/customer/cart", headers=H(w.c1)).json()["items"] == []
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 0                       # carts never reserve


# 8, 9: checkout -----------------------------------------------------------------------------------------------------

def test_checkout_tax_fees_and_configuration_errors(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 3)])
    q = checkout(client, w.c1).json()                                                    # exclusive: 3.00 + 5% = 3.15
    assert (q["subtotal"], q["tax_total"], q["delivery_fee"], q["discount_total"], q["grand_total"]) == ("3.00", "0.15", "0.00", "0.00", "3.15")
    assert q["can_place_order"] is True and q["checkout_token"]
    a = address(client, w.c1)
    d = checkout(client, w.c1, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=a).json()
    assert (d["delivery_fee"], d["grand_total"]) == ("40.00", "43.15")
    far = address(client, w.c1, pin="110001")
    r = checkout(client, w.c1, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=far)
    assert r.status_code == 422 and "110001" in r.json()["detail"]
    assert checkout(client, w.c1, payment_method="cash_on_delivery").status_code == 422           # pickup paid at store
    client.put(f"{API}/orders/settings/{w.hyd_branch.id}", headers=w.h(w.super), json={
        "online_orders_enabled": True, "pickup_enabled": True, "delivery_enabled": False, "prices_include_tax": True})
    inc = checkout(client, w.c1).json()                                                  # inclusive: 3.00 contains 0.14 tax
    assert (inc["subtotal"], inc["tax_total"], inc["grand_total"]) == ("3.00", "0.14", "3.00")
    assert "does not deliver" in checkout(client, w.c1, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=a).json()["detail"]
    assert client.put(f"{API}/orders/settings/{w.hyd_branch.id}", headers=w.h(w.super), json={
        "online_orders_enabled": True, "pickup_enabled": True, "delivery_enabled": True, "prices_include_tax": True}).status_code == 422  # fee required


def test_stale_checkout_is_rejected(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    q = checkout(client, w.c1).json()
    db.execute(text("UPDATE skus SET price = 2 WHERE id = :i"), {"i": w.s1})
    db.commit()
    r = client.post(f"{API}/customer/orders", headers=H(w.c1, "stale-key-0001"), json={
        "fulfillment_type": "pickup", "payment_method": "pay_at_pickup", "checkout_token": q["checkout_token"]})
    assert r.status_code == 409 and r.json()["detail"]["quote"]["grand_total"] == "4.20"
    forged = q["checkout_token"].rsplit(".", 1)[0] + ".deadbeef"
    assert client.post(f"{API}/customer/orders", headers=H(w.c1, "stale-key-0002"), json={
        "fulfillment_type": "pickup", "payment_method": "pay_at_pickup", "checkout_token": forged}).status_code == 409


# 10, 11, 13, 14: order creation, idempotency, reservations ------------------------------------------------------------------

def test_order_creation_reserves_stock_once(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 4), (w.s2, 1)])
    r1 = place(client, w.c1, key="place-key-0001")
    assert r1.status_code == 201, r1.text
    o = r1.json()
    assert o["reference"].startswith("ORD-") and (o["status"], o["payment_status"], o["reservation_state"]) == ("placed", "pending", "reserved")
    assert (o["grand_total"], o["channel"]) == ("5.25", "online")
    assert (bal(client, w, w.hyd_branch.id, w.s1)["reserved"], bal(client, w, w.hyd_branch.id, w.s2)["reserved"]) == (4, 1)
    assert client.get(f"{API}/customer/cart", headers=H(w.c1)).json()["items"] == []
    r2 = client.post(f"{API}/customer/orders", headers=H(w.c1, "place-key-0001"), json={
        "fulfillment_type": "pickup", "payment_method": "pay_at_pickup", "checkout_token": "1.2.3456789012"})
    assert r2.status_code == 200 and r2.json()["id"] == o["id"]                         # retry: same order, no new reservation
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 4
    moves = db.scalars(select(InventoryMovement).where(InventoryMovement.reference_type == "customer_order")).all()
    assert sorted((m.type.value, m.reserved_delta, m.actor_id) for m in moves) == [("reserve", 1, None), ("reserve", 4, None)]


def test_insufficient_stock(client, shop):
    w = shop
    fill_cart(client, w, w.c1, [(w.s2, 3)])
    client.post(f"{API}/inventory/reservations", headers=w.h(w.br_admin, "resv-ord-0001"),
                json={"location_id": w.hyd_branch.id, "sku_id": w.s2, "quantity": 2})
    q = checkout(client, w.c1).json()
    assert q["can_place_order"] is False and q["issues"] == ["A2: insufficient"]
    assert place(client, w.c1).status_code == 409
    assert bal(client, w, w.hyd_branch.id, w.s2)["reserved"] == 2


# 12: concurrency ----------------------------------------------------------------------------------------------------------------

def test_concurrent_checkout_never_oversells(client, shop):
    w = shop
    buyers = [customer(client, f"buyer{i}@example.com") for i in range(4)]
    tokens = []
    for b in buyers:
        fill_cart(client, w, b, [(w.s2, 2)])                                              # 4 x 2 wanted, 3 in stock
        tokens.append(checkout(client, b).json()["checkout_token"])
    results, barrier = [], threading.Barrier(4)

    def go(i):
        barrier.wait()
        with TestClient(app) as c:
            results.append(c.post(f"{API}/customer/orders", headers=H(buyers[i], f"conc-key-{i:04d}"), json={
                "fulfillment_type": "pickup", "payment_method": "pay_at_pickup", "checkout_token": tokens[i]}).status_code)
    th = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    assert results.count(201) == 1 and results.count(409) == 3
    b = bal(client, w, w.hyd_branch.id, w.s2)
    assert (b["reserved"], b["available"]) == (2, 1)


# 15, 16, 17: release, expiry, cancellation -----------------------------------------------------------------------------------

def test_cancellation_rules_and_release(client, shop):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    o = place(client, w.c1).json()
    c1 = client.post(f"{API}/customer/orders/{o['id']}/cancel", headers=H(w.c1), json={"reason": "Ordered by mistake"})
    assert c1.status_code == 200 and (c1.json()["status"], c1.json()["payment_status"], c1.json()["reservation_state"]) == ("cancelled", "cancelled", "released")
    assert client.post(f"{API}/customer/orders/{o['id']}/cancel", headers=H(w.c1), json={"reason": "again please"}).status_code == 200  # idempotent
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 0
    # once picking starts, the customer can only ask; staff decide
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o2 = place(client, w.c1, key="order-key-0002").json()
    for to in ("confirmed", "picking"):
        assert client.post(f"{API}/orders/{o2['id']}/advance", headers=w.h(w.br_admin), json={"to": to}).status_code == 200
    assert client.post(f"{API}/customer/orders/{o2['id']}/cancel", headers=H(w.c1), json={"reason": "too slow"}).status_code == 409
    req = client.post(f"{API}/customer/orders/{o2['id']}/cancellation-request", headers=H(w.c1), json={"reason": "too slow"})
    assert req.status_code == 201 and req.json()["kind"] == "cancellation_request"
    assert client.post(f"{API}/orders/{o2['id']}/cancel", headers=w.h(w.hyd_wm), json={"reason": "per customer"}).status_code == 403
    s = client.post(f"{API}/orders/{o2['id']}/cancel", headers=w.h(w.br_admin), json={"reason": "per customer request"})
    assert s.status_code == 200 and s.json()["open_exceptions"] == 0
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 0


def test_unconfirmed_orders_expire(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 3)])
    o = place(client, w.c1).json()
    db.execute(update(Order).values(reservation_expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    from app.core.db import SessionLocal
    with SessionLocal() as s:
        assert commerce.expire_unconfirmed(s) == 1
        s.commit()
    got = client.get(f"{API}/customer/orders/{o['id']}", headers=H(w.c1)).json()
    assert (got["status"], got["reservation_state"]) == ("cancelled", "released")
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 0


# 18, 19, 20, 22: fulfillment, payments, authorization, audit --------------------------------------------------------------------

def test_delivery_fulfillment_payment_and_history(client, shop, db):
    w = shop
    a = address(client, w.c1)
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    o = place(client, w.c1, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=a).json()
    adv = lambda to, **kw: client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json={"to": to, **kw})  # noqa: E731
    assert adv("packed").status_code == 409                                              # invalid transition
    assert adv("confirmed").json()["reservation_expires_at"] is None
    adv("picking")
    assert adv("packed", picks=[{"sku_id": w.s1, "quantity": 1}]).status_code == 409    # short pick
    ex = client.post(f"{API}/orders/{o['id']}/exceptions", headers=w.h(w.br_admin), json={"kind": "packing_discrepancy", "note": "1 bag torn"})
    assert ex.status_code == 201
    assert client.get(f"{API}/orders/{o['id']}", headers=w.h(w.br_admin)).json()["status"] == "exception"
    client.post(f"{API}/orders/exceptions/{ex.json()['id']}/resolve", headers=w.h(w.br_admin), json={"resolution": "replaced bag"})
    assert adv("packed", picks=[{"sku_id": w.s1, "quantity": 2}]).json()["status"] == "packed"
    adv("ready_for_dispatch")
    assert adv("delivered").status_code == 409                                           # delivery orders must be dispatched
    before = bal(client, w, w.hyd_branch.id, w.s1)
    assert adv("dispatched").json()["reservation_state"] == "fulfilled"
    after = bal(client, w, w.hyd_branch.id, w.s1)
    assert (after["on_hand"], after["reserved"]) == (before["on_hand"] - 2, before["reserved"] - 2)
    assert client.post(f"{API}/orders/{o['id']}/cancel", headers=w.h(w.br_admin), json={"reason": "too late now"}).status_code == 409
    # payments: no customer route; product managers cannot; exact amount; only at delivery
    assert client.post(f"{API}/orders/{o['id']}/payment", headers=H(w.c1), json={"amount": "42.10", "reference": "CASH-1"}).status_code == 401
    assert client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.pm), json={"amount": "42.10", "reference": "CASH-1"}).status_code == 403
    assert client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.br_admin), json={"amount": "42.10", "reference": "CASH-1"}).status_code == 409
    adv("out_for_delivery")
    assert client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.br_admin), json={"amount": "40.00", "reference": "CASH-1"}).status_code == 422
    paid = client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.br_admin), json={"amount": "42.10", "reference": "CASH-1"})
    assert paid.status_code == 200 and paid.json()["payment_status"] == "paid"
    assert adv("delivered").json()["status"] == "delivered"
    # authorization: contact data only for fulfilment roles; other branches see nothing
    pm = client.get(f"{API}/orders/{o['id']}", headers=w.h(w.pm))
    assert pm.status_code == 404                                                         # pm is HYD-WH1 only
    hyd_pm = w.user(Role.PRODUCT_MANAGER, locations=[w.hyd_branch])
    db.commit()
    seen = client.get(f"{API}/orders/{o['id']}", headers=w.h(hyd_pm)).json()
    assert seen["customer_name"] == "Asha" and seen["customer_phone"] is None and seen["delivery_address"] is None
    assert client.get(f"{API}/orders/{o['id']}", headers=w.h(w.br_admin)).json()["delivery_address"]["postal_code"] == "500001"
    assert client.get(f"{API}/orders/{o['id']}", headers=w.h(w.blr_wm)).status_code == 404
    events = [e["event"] for e in client.get(f"{API}/orders/{o['id']}/events", headers=w.h(w.br_admin)).json()]
    assert events[0] == "placed" and "payment_recorded" in events and events.count("status") == 7
    with pytest.raises(Exception):
        db.execute(text("UPDATE order_status_events SET event = 'x'"))
    db.rollback()
    s = client.get(f"{API}/orders/summary", headers=w.h(w.super)).json()
    assert (s["total"], s["completed"]) == (1, 1)


def test_pickup_handover(client, shop):
    w = shop
    fill_cart(client, w, w.c1, [(w.s2, 1)])
    o = place(client, w.c1).json()
    for to in ("confirmed", "picking"):
        client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json={"to": to})
    client.post(f"{API}/orders/{o['id']}/picks", headers=w.h(w.br_admin), json={"picks": [{"sku_id": w.s2, "quantity": 1}]})
    for to in ("packed", "ready_for_dispatch"):
        assert client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json={"to": to}).status_code == 200
    assert client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json={"to": "dispatched"}).status_code == 409
    done = client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json={"to": "delivered"}).json()
    assert (done["status"], done["reservation_state"]) == ("delivered", "fulfilled")
    assert bal(client, w, w.hyd_branch.id, w.s2)["on_hand"] == 2


# 21: shared ledger with warehouse transfers -----------------------------------------------------------------------------------

def test_transfer_and_order_reservations_share_availability(client, shop):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 8)])
    assert place(client, w.c1).status_code == 201                                       # 8 of 10 promised to a customer
    t = client.post(f"{API}/transfers", headers=w.h(w.br_admin), json={"source_location_id": w.hyd_branch.id,
        "destination_location_id": w.hyd_wh.id, "items": [{"sku_id": w.s1, "quantity": 5}], "submit": True}).json()
    r = client.post(f"{API}/transfers/{t['id']}/approve", headers=w.h(w.hyd_admin), json={"capacity_override_reason": "godown has no capacity config"})
    assert r.status_code == 409 and "available" in str(r.json()["detail"]).lower()       # transfer cannot take promised stock
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 8
    with TestClient(app) as c:
        staff = {"Authorization": f"Bearer {create_access_token(w.br_admin.id, w.org.id)}"}
        moves = c.get(f"{API}/inventory/movements?location_id={w.hyd_branch.id}", headers=staff).json()
    assert {m["reference_type"] for m in moves if m["type"] == "reserve"} == {"customer_order"}


def test_order_events_are_recorded(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    client.post(f"{API}/customer/orders/{o['id']}/cancel", headers=H(w.c1), json={"reason": "changed mind"})
    rows = db.scalars(select(OrderStatusEvent).where(OrderStatusEvent.order_id == o["id"]).order_by(OrderStatusEvent.id)).all()
    assert [(r.event, r.actor_customer_id is not None) for r in rows] == [("placed", True), ("cancelled", True)]
    assert db.scalar(select(func.count()).select_from(OrderStatusEvent)) == 2
