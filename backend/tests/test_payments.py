"""Phase 7B: Razorpay payments, webhooks, refunds, invoices, reconciliation. Real PostgreSQL + deterministic Razorpay stub."""
import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update

from app.core.db import SessionLocal
from app.core.permissions import Role
from app.models import (
    Invoice, Order, PaymentAttempt, PaymentEvent, PaymentTransaction, PaymentWebhookEvent, ReconciliationRecord, RefundRequest,
)
from app.models.common import utcnow
from app.services import commerce, outbox, payment_provider, reconciliation

from .fake_razorpay import KEY_SECRET, FakeRazorpay
from .test_commerce import API, H, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import bal, env  # noqa: F401


@pytest.fixture
def rzp():
    fake = FakeRazorpay()
    payment_provider.set_provider(fake.provider())
    yield fake
    payment_provider.set_provider(None)


@pytest.fixture
def pay_shop(shop, rzp, client):  # noqa: F811
    w = shop
    r = client.put(f"{API}/orders/settings/{w.hyd_branch.id}", headers=w.h(w.super), json={
        "online_orders_enabled": True, "pickup_enabled": True, "delivery_enabled": True, "delivery_fee": "40",
        "serviceable_postal_codes": ["500001"], "prices_include_tax": False, "online_payments_enabled": True})
    assert r.status_code == 200, r.text
    w.fin = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])
    w.db.commit()
    w.rzp = rzp
    return w


def online_order(client, w, c=None, key="order-key-0001", qty=2):
    """2 x A1 at 1.00 + 5% tax = 2.10 INR = 210 paise, pickup, paid online."""
    c = c or w.c1
    fill_cart(client, w, c, [(w.s1, qty)])
    r = place(client, c, key, payment_method="online")
    assert r.status_code == 201, r.text
    return r.json()


def start(client, c, o, key="pay-key-0001"):
    return client.post(f"{API}/customer/orders/{o['id']}/payments", headers=H(c, key))


def verify(client, c, o, p):
    return client.post(f"{API}/customer/orders/{o['id']}/payments/verify", headers=H(c), json={
        "razorpay_order_id": p["order_id"], "razorpay_payment_id": p["id"],
        "razorpay_signature": FakeRazorpay.checkout_signature(p["order_id"], p["id"])})


def paid_order(client, w, c=None, key="order-key-0001"):
    c = c or w.c1
    o = online_order(client, w, c, key)
    att = start(client, c, o, f"pay-{key}").json()
    assert verify(client, c, o, w.rzp.pay(att["provider_order_id"])).status_code == 200
    return o


def send_webhook(client, raw, headers):
    return client.post(f"{API}/payments/webhooks/razorpay", content=raw, headers=headers)


def drain():
    return outbox.run_until_idle(SessionLocal)


def order(db, oid):
    db.expire_all()
    return db.get(Order, oid)


def staff_payment(client, w, o):
    return client.get(f"{API}/payments/orders/{o['id']}", headers=w.h(w.fin)).json()


# 1, 11: provider order creation, idempotency, no duplicate provider orders ----------------------------------------------

def test_payment_order_creation_reuse_and_retry(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    assert o["payment_method"] == "online" and o["payment_status"] == "pending" and o["reservation_state"] == "reserved"
    r = start(client, w.c1, o)
    assert r.status_code == 201, r.text
    a = r.json()
    assert (a["amount_minor"], a["currency"], a["status"]) == (210, "INR", "created")
    assert a["provider_order_id"].startswith("order_") and a["key_id"].startswith("rzp_test_")
    assert KEY_SECRET not in r.text and "secret" not in r.text.lower()
    assert start(client, w.c1, o).json()["attempt_id"] == a["attempt_id"]                 # same key: replay (200)
    assert start(client, w.c1, o, "pay-key-0002").json()["attempt_id"] == a["attempt_id"]  # live attempt reused
    assert len(w.rzp.orders) == 1
    # staff cannot confirm before verified payment; browser "success" without provider proof changes nothing
    assert client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json={"to": "confirmed"}).status_code == 409
    # provider outage: attempt recorded as failed, customer may retry with a new key
    o2 = online_order(client, w, w.c2, "order-key-0002", qty=1)
    w.rzp.order_mode = "down"
    bad = start(client, w.c2, o2, "pay-key-0101")
    assert bad.status_code == 502
    w.rzp.order_mode = "ok"
    assert start(client, w.c2, o2, "pay-key-0102").status_code == 201
    assert db.scalar(select(func.count()).select_from(PaymentAttempt).where(PaymentAttempt.order_id == o2["id"])) == 2


# 2, 3: amount and currency validation ------------------------------------------------------------------------------

def test_amount_and_currency_validation(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    short = w.rzp.pay(a["provider_order_id"], amount=100)        # provider reports a different amount
    assert verify(client, w.c1, o, short).status_code == 200
    assert order(db, o["id"]).payment_status.value == "pending"   # under-paid: never PAID
    rec = db.scalar(select(ReconciliationRecord).where(ReconciliationRecord.kind == "AMOUNT_MISMATCH"))
    assert (rec.expected_minor, rec.actual_minor) == (210, 100)
    o2 = online_order(client, w, w.c2, "order-key-0002")
    db.execute(update(Order).where(Order.id == o2["id"]).values(currency="USD"))
    db.commit()
    r = start(client, w.c2, o2)
    assert r.status_code == 422 and "USD" in r.text
    # verify cannot attach another order's payment
    other = w.rzp.pay(a["provider_order_id"])
    assert client.post(f"{API}/customer/orders/{o2['id']}/payments/verify", headers=H(w.c2), json={
        "razorpay_order_id": other["order_id"], "razorpay_payment_id": other["id"],
        "razorpay_signature": FakeRazorpay.checkout_signature(other["order_id"], other["id"])}).status_code == 404
    bad_sig = client.post(f"{API}/customer/orders/{o['id']}/payments/verify", headers=H(w.c1), json={
        "razorpay_order_id": other["order_id"], "razorpay_payment_id": other["id"], "razorpay_signature": "0" * 64})
    assert bad_sig.status_code == 400


# 4, 5, 6, 7: webhooks -------------------------------------------------------------------------------------------------

def test_webhook_signature_processing_duplicates_and_order(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    p = w.rzp.pay(a["provider_order_id"])
    raw, hdr = FakeRazorpay.webhook("payment.captured", payment=p, event_id="evt_cap_1")
    forged = send_webhook(client, raw, {**hdr, "X-Razorpay-Signature": "f" * 64})
    assert forged.status_code == 400
    wrong_secret = FakeRazorpay.webhook("payment.captured", payment=p, secret="attacker")
    assert send_webhook(client, *wrong_secret).status_code == 400
    assert db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 0
    assert send_webhook(client, raw, hdr).json() == {"status": "accepted"}
    assert send_webhook(client, raw, hdr).json() == {"status": "duplicate"}
    stored = db.scalar(select(PaymentWebhookEvent))
    assert "email" not in str(stored.payload) and "vpa" not in str(stored.payload) and "contact" not in str(stored.payload)
    assert order(db, o["id"]).payment_status.value == "pending"   # processing is asynchronous (worker)
    assert drain()["failed"] == 0
    assert order(db, o["id"]).payment_status.value == "paid"
    assert db.scalar(select(func.count()).select_from(PaymentTransaction)) == 1
    db.expire_all()
    assert db.scalar(select(PaymentWebhookEvent)).duplicate_count == 1
    # late, out-of-order FAILED for the same payment never overwrites the verified capture
    late = dict(p, status="failed", error_code="BAD_REQUEST_ERROR")
    send_webhook(client, *FakeRazorpay.webhook("payment.failed", payment=late, event_id="evt_fail_late"))
    drain()
    assert order(db, o["id"]).payment_status.value == "paid"
    assert db.scalar(select(PaymentTransaction)).status.value == "captured"
    assert db.scalar(select(func.count()).select_from(PaymentEvent).where(PaymentEvent.event == "stale_event_ignored")) == 1
    # order.paid after payment.captured is also harmless
    send_webhook(client, *FakeRazorpay.webhook("order.paid", payment=p, event_id="evt_order_paid"))
    drain()
    assert db.scalar(select(func.count()).select_from(PaymentEvent).where(PaymentEvent.event == "payment_captured")) == 1
    # payment_events are append-only
    with pytest.raises(Exception, match="append-only"):
        with SessionLocal() as s:
            s.execute(text("UPDATE payment_events SET event = 'x'"))
            s.commit()


def test_out_of_order_authorized_after_captured_and_failed_then_success(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    first = w.rzp.pay(a["provider_order_id"], status="failed")
    second = w.rzp.pay(a["provider_order_id"], status="captured")
    for ev, ent, eid in (("payment.captured", second, "e1"), ("payment.authorized", dict(second, status="authorized"), "e2"),
                         ("payment.failed", first, "e3")):
        send_webhook(client, *FakeRazorpay.webhook(ev, payment=ent, event_id=eid))
    drain()
    assert order(db, o["id"]).payment_status.value == "paid"
    assert db.scalar(select(PaymentAttempt)).status.value == "captured"


# 8: concurrent confirmation ------------------------------------------------------------------------------------------

def test_concurrent_confirmation_records_one_capture(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    p = w.rzp.pay(a["provider_order_id"])
    for i in range(3):
        send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=p, event_id=f"evt_{i}"))
    barrier, results = threading.Barrier(3), []

    def verify_thread():
        barrier.wait()
        results.append(verify(client, w.c1, o, p).status_code)

    def worker_thread():
        barrier.wait()
        drain()

    ts = [threading.Thread(target=verify_thread), threading.Thread(target=verify_thread), threading.Thread(target=worker_thread)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    drain()
    assert results == [200, 200]
    assert db.scalar(select(func.count()).select_from(PaymentTransaction)) == 1
    assert db.scalar(select(func.count()).select_from(PaymentEvent).where(PaymentEvent.event == "payment_captured")) == 1
    assert order(db, o["id"]).payment_status.value == "paid"


# 9, 10: failure and timeout ------------------------------------------------------------------------------------------

def test_failed_payment_then_retry(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    r = verify(client, w.c1, o, w.rzp.pay(a["provider_order_id"], status="failed"))
    assert r.json()["payment_status"] == "failed" and r.json()["final"] is True
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 2          # still reserved within the window
    a2 = start(client, w.c1, o, "pay-key-0002").json()
    assert a2["attempt_id"] != a["attempt_id"]
    assert verify(client, w.c1, o, w.rzp.pay(a2["provider_order_id"])).json()["payment_status"] == "paid"


def test_payment_timeout_releases_reservation_unless_provider_paid(client, pay_shop, db):
    w = pay_shop
    unpaid = online_order(client, w)
    start(client, w.c1, unpaid)
    paid_silently = online_order(client, w, w.c2, "order-key-0002", qty=1)
    a2 = start(client, w.c2, paid_silently, "pay-key-0002").json()
    w.rzp.pay(a2["provider_order_id"])                                          # captured, but no webhook / verify arrived
    db.execute(update(Order).values(reservation_expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    with SessionLocal() as s:
        assert commerce.expire_unconfirmed(s) == 1
        s.commit()
    gone, kept = order(db, unpaid["id"]), order(db, paid_silently["id"])
    assert (gone.status.value, gone.reservation_state, gone.payment_status.value) == ("cancelled", "released", "cancelled")
    assert db.scalar(select(PaymentAttempt).where(PaymentAttempt.order_id == unpaid["id"])).status.value == "expired"
    assert (kept.status.value, kept.payment_status.value, kept.reservation_expires_at) == ("placed", "paid", None)
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 1
    assert start(client, w.c1, unpaid, "pay-key-0009").status_code == 409


# 12, 13: payment after cancellation / expiry ---------------------------------------------------------------------------

def test_capture_after_cancellation_and_expiry_becomes_refund_request(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    assert client.post(f"{API}/customer/orders/{o['id']}/cancel", headers=H(w.c1), json={"reason": "Changed my mind"}).status_code == 200
    late = w.rzp.pay(a["provider_order_id"])
    send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=late, event_id="late_1"))
    drain()
    got = order(db, o["id"])
    assert (got.status.value, got.reservation_state, got.refund_required) == ("cancelled", "released", True)
    assert got.payment_status.value == "paid"                                   # money is real; refund is owed
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 0               # never re-reserved, never oversold
    rr = db.scalar(select(RefundRequest).where(RefundRequest.order_id == o["id"]))
    assert (rr.status.value, rr.amount_minor) == ("requested", 210)
    assert db.scalar(select(ReconciliationRecord.kind).where(ReconciliationRecord.order_id == o["id"])).value == "captured_on_cancelled"
    # expiry path
    o2 = online_order(client, w, w.c2, "order-key-0002", qty=1)
    a2 = start(client, w.c2, o2, "pay-key-0002").json()
    db.execute(update(Order).where(Order.id == o2["id"]).values(reservation_expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    with SessionLocal() as s:
        commerce.expire_unconfirmed(s)
        s.commit()
    late2 = w.rzp.pay(a2["provider_order_id"])
    assert verify(client, w.c2, o2, late2).status_code == 200
    got2 = order(db, o2["id"])
    assert (got2.status.value, got2.refund_required) == ("cancelled", True)
    assert db.scalar(select(RefundRequest.status).where(RefundRequest.order_id == o2["id"])).value == "requested"
    # finance executes the requested refund; the order becomes REFUNDED, stock untouched
    r = client.post(f"{API}/payments/refunds/{rr.id}/execute", headers=w.h(w.fin))
    assert r.status_code == 200 and r.json()["status"] == "processed"
    got = order(db, o["id"])
    assert (got.payment_status.value, got.refund_required) == ("refunded", False)
    assert bal(client, w, w.hyd_branch.id, w.s1)["on_hand"] == 10


# 14, 15: authorization and isolation ------------------------------------------------------------------------------------

def test_payment_authorization_and_isolation(client, pay_shop, db):
    w = pay_shop
    o = paid_order(client, w)
    assert start(client, w.c2, o).status_code == 404
    assert client.get(f"{API}/customer/orders/{o['id']}/payment", headers=H(w.c2)).status_code == 404
    assert client.get(f"{API}/payments/summary", headers=H(w.c1)).status_code == 401              # customer token
    assert client.get(f"{API}/payments/summary", headers=w.h(w.hyd_wm)).status_code == 403        # no payments:read
    assert client.post(f"{API}/payments/orders/{o['id']}/refunds", headers=w.h(w.br_admin, "rf-key-0001"),
                       json={"reason": "not allowed"}).status_code == 403                          # branch admin cannot refund
    assert client.get(f"{API}/payments/orders/{o['id']}", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/payments/transactions", headers=w.h(w.other_super)).json() == []
    blr_admin = w.user(Role.REGIONAL_ADMIN, regions=[w.blr])
    db.commit()
    assert client.get(f"{API}/payments/orders/{o['id']}", headers=w.h(blr_admin)).status_code == 404
    rows = client.get(f"{API}/payments/transactions", headers=w.h(w.br_admin)).json()
    assert len(rows) == 1 and rows[0]["customer_name"] and rows[0]["order_reference"] == o["reference"]
    summary = client.get(f"{API}/payments/summary", headers=w.h(w.fin)).json()
    assert summary["currency_totals"] == {"INR": {"captured_minor": 210, "refunded_minor": 0}} and summary["captured"] == 1
    # cash orders cannot be "paid" by the provider, and online orders cannot be cash-recorded
    assert client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.br_admin),
                       json={"amount": "2.10", "reference": "CB-1"}).status_code == 409


# 16, 17, 18, 19: refunds -----------------------------------------------------------------------------------------------

def test_full_and_partial_refunds_limits_and_idempotency(client, pay_shop, db):
    w = pay_shop
    o = paid_order(client, w)
    url = f"{API}/payments/orders/{o['id']}/refunds"
    assert client.post(url, headers=w.h(w.fin, "rf-key-over"), json={"amount": "2.11", "reason": "too much"}).status_code == 409
    w.rzp.refund_mode = "pending"
    r1 = client.post(url, headers=w.h(w.fin, "rf-key-0001"), json={"amount": "1.00", "reason": "Damaged item"})
    assert r1.status_code == 201 and r1.json()["status"] == "pending"
    assert order(db, o["id"]).payment_status.value == "refund_pending"           # never reported complete early
    assert client.post(url, headers=w.h(w.fin, "rf-key-0001"), json={"amount": "1.00", "reason": "Damaged item"}).json()["id"] == r1.json()["id"]
    assert client.post(url, headers=w.h(w.fin, "rf-key-0002"), json={"amount": "1.20", "reason": "over"}).status_code == 409
    prov = w.rzp.set_refund_status(r1.json()["provider_refund_id"], "processed")
    send_webhook(client, *FakeRazorpay.webhook("refund.processed", refund=prov, event_id="rf_evt_1"))
    send_webhook(client, *FakeRazorpay.webhook("refund.failed", refund=dict(prov, status="failed"), event_id="rf_evt_2"))  # late, ignored
    drain()
    assert order(db, o["id"]).payment_status.value == "partially_refunded"
    assert client.get(f"{API}/payments/refunds/{r1.json()['id']}", headers=w.h(w.fin)).json()["status"] == "processed"
    # retry safety: provider created the refund but the response timed out -> retry adopts it, never refunds twice
    w.rzp.refund_mode = "timeout_after_create"
    r2 = client.post(url, headers=w.h(w.fin, "rf-key-0003"), json={"reason": "Rest of the order"})
    assert r2.status_code == 201 and r2.json()["status"] == "pending" and r2.json()["amount_minor"] == 110
    w.rzp.refund_mode = "processed"
    again = client.post(f"{API}/payments/refunds/{r2.json()['id']}/execute", headers=w.h(w.fin))
    assert again.status_code == 200
    synced = client.post(f"{API}/payments/refunds/{r2.json()['id']}/sync", headers=w.h(w.fin)).json()
    assert len(w.rzp.refunds) == 2 and synced["status"] == "pending"
    w.rzp.set_refund_status(synced["transactions"][0]["provider_refund_id"] or next(iter(
        r for r in w.rzp.refunds.values() if r["receipt"] == synced["transactions"][0]["receipt"]))["id"], "processed")
    assert client.post(f"{API}/payments/refunds/{r2.json()['id']}/sync", headers=w.h(w.fin)).json()["status"] == "processed"
    got = order(db, o["id"])
    assert got.payment_status.value == "refunded"
    assert client.post(url, headers=w.h(w.fin, "rf-key-0004"), json={"reason": "nothing left"}).status_code == 409
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 2                # refunds never touch inventory
    events = client.get(f"{API}/payments/refunds/{r1.json()['id']}/events", headers=w.h(w.fin)).json()
    assert [e["event"] for e in events][:2] == ["refund_requested", "refund_sent"]


def test_refund_failure_is_reported_and_retryable(client, pay_shop, db):
    w = pay_shop
    o = paid_order(client, w)
    w.rzp.refund_mode = "fail"
    r = client.post(f"{API}/payments/orders/{o['id']}/refunds", headers=w.h(w.fin, "rf-key-0001"), json={"reason": "Customer return"})
    assert r.status_code == 201 and r.json()["status"] == "failed" and "declined" in r.json()["failure_reason"].lower()
    assert order(db, o["id"]).payment_status.value == "paid"
    w.rzp.refund_mode = "processed"
    assert client.post(f"{API}/payments/refunds/{r.json()['id']}/execute", headers=w.h(w.fin)).json()["status"] == "processed"
    assert order(db, o["id"]).payment_status.value == "refunded"


# 20, 21, 22: invoices ------------------------------------------------------------------------------------------------------

def billing(client, w):
    r = client.put(f"{API}/invoices/billing-profile", headers=w.h(w.super), json={
        "legal_name": "DealsMart Retail (test fixture)", "address": "1 Test Street, Hyderabad", "state": "Telangana",
        "invoice_prefix": "DMI", "credit_note_prefix": "DMC"})
    assert r.status_code == 200, r.text


def test_invoice_generation_pdf_credit_note_and_immutability(client, pay_shop, db):
    w = pay_shop
    o = paid_order(client, w)
    assert client.post(f"{API}/invoices/orders/{o['id']}", headers=w.h(w.br_admin)).status_code == 422   # no business identity
    billing(client, w)
    r = client.post(f"{API}/invoices/orders/{o['id']}", headers=w.h(w.br_admin))
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["number"].startswith("DMI/20") and inv["number"].endswith("/000001")
    assert (inv["grand_total"], inv["tax_total"], inv["subtotal"]) == ("2.10", "0.10", "2.00")
    assert inv["tax_breakdown"] == [{"rate_pct": "5.00", "taxable": "2.00", "tax": "0.10"}]
    assert inv["seller"]["gstin"] is None and inv["payment_reference"].startswith("pay_")
    assert client.post(f"{API}/invoices/orders/{o['id']}", headers=w.h(w.br_admin)).json()["id"] == inv["id"]   # never re-issued
    pdf = client.get(f"{API}/invoices/{inv['id']}/pdf", headers=w.h(w.br_admin))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-1.4") and b"DMI/" in pdf.content
    with pytest.raises(Exception, match="append-only"):
        with SessionLocal() as s:
            s.execute(text("UPDATE invoices SET grand_total = 0"))
            s.commit()
    rf = client.post(f"{API}/payments/orders/{o['id']}/refunds", headers=w.h(w.fin, "rf-key-0001"), json={"amount": "0.50", "reason": "Short"}).json()
    cn = client.post(f"{API}/invoices/{inv['id']}/credit-notes", headers=w.h(w.br_admin), json={"refund_request_id": rf["id"]})
    assert cn.status_code == 201 and cn.json()["kind"] == "credit_note" and cn.json()["number"].startswith("DMC/")
    assert cn.json()["grand_total"] == "0.50" and "not apportioned" in cn.json()["note"]
    # unpaid / cancelled orders are not invoiced
    o2 = online_order(client, w, w.c2, "order-key-0002", qty=1)
    assert client.post(f"{API}/invoices/orders/{o2['id']}", headers=w.h(w.br_admin)).status_code == 409


def test_concurrent_invoice_numbering(client, pay_shop, db):
    w = pay_shop
    billing(client, w)
    orders = [paid_order(client, w, w.c1, "order-key-0001"), paid_order(client, w, w.c2, "order-key-0002")]
    c3 = customer(client, "meena@example.com")
    orders.append(paid_order(client, w, c3, "order-key-0003"))
    barrier, numbers = threading.Barrier(3), []

    def issue(oid):
        barrier.wait()
        numbers.append(client.post(f"{API}/invoices/orders/{oid}", headers=w.h(w.br_admin)).json()["number"])

    ts = [threading.Thread(target=issue, args=(o["id"],)) for o in orders]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(n[-6:] for n in numbers) == ["000001", "000002", "000003"]


def test_invoice_access_restrictions(client, pay_shop, db):
    w = pay_shop
    billing(client, w)
    o = paid_order(client, w)
    inv = client.post(f"{API}/invoices/orders/{o['id']}", headers=w.h(w.br_admin)).json()
    assert [i["id"] for i in client.get(f"{API}/customer/invoices", headers=H(w.c1)).json()] == [inv["id"]]
    assert client.get(f"{API}/customer/invoices/{inv['id']}/pdf", headers=H(w.c1)).status_code == 200
    assert client.get(f"{API}/customer/invoices", headers=H(w.c2)).json() == []
    assert client.get(f"{API}/customer/invoices/{inv['id']}", headers=H(w.c2)).status_code == 404
    assert client.get(f"{API}/customer/invoices/{inv['id']}/pdf", headers=H(w.c2)).status_code == 404
    assert client.get(f"{API}/invoices/{inv['id']}", headers=w.h(w.hyd_wm)).status_code == 403
    assert client.get(f"{API}/invoices/{inv['id']}", headers=w.h(w.other_super)).status_code == 404
    assert client.post(f"{API}/invoices/orders/{o['id']}", headers=w.h(w.pm)).status_code == 403


# 23: reconciliation -------------------------------------------------------------------------------------------------------

def test_reconciliation_dry_run_and_apply(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    w.rzp.pay(a["provider_order_id"])                    # captured at the provider; webhook never arrives
    dry = client.post(f"{API}/payments/reconciliation/run?dry_run=true&grace_minutes=0", headers=w.h(w.fin)).json()
    kinds = {f["kind"] for f in dry["findings"]}
    assert "missing_webhook" in kinds
    assert db.scalar(select(func.count()).select_from(ReconciliationRecord)) == 0      # report-only: nothing written
    assert order(db, o["id"]).payment_status.value == "pending"
    with SessionLocal() as s:
        found = reconciliation.run(s, w.org.id, dry_run=False, grace_minutes=0)
        s.commit()
    assert any(f["kind"] == "missing_webhook" for f in found)
    assert order(db, o["id"]).payment_status.value == "paid"                           # provider-verified rule, audited
    assert db.scalar(select(func.count()).select_from(PaymentEvent).where(PaymentEvent.source == "reconcile")) >= 1
    # status drift is detected, not silently corrected
    db.execute(update(Order).where(Order.id == o["id"]).values(payment_status="REFUNDED"))
    db.commit()
    with SessionLocal() as s:
        found = reconciliation.run(s, w.org.id, dry_run=False, grace_minutes=0)
        s.commit()
    assert any(f["kind"] == "status_mismatch" for f in found)
    assert order(db, o["id"]).payment_status.value == "refunded"
    recs = client.get(f"{API}/payments/reconciliation", headers=w.h(w.fin)).json()
    mismatch = next(r for r in recs if r["kind"] == "status_mismatch")
    assert client.post(f"{API}/payments/reconciliation/{mismatch['id']}/resolve", headers=w.h(w.fin),
                       json={"resolution": "Investigated: manual DB edit reverted"}).status_code == 200
    assert client.get(f"{API}/payments/reconciliation", headers=w.h(w.br_admin)).status_code == 403
    assert client.get(f"{API}/payments/reconciliation", headers=w.h(w.other_super)).json() == []


# 24, 25: Phase 7A compatibility ------------------------------------------------------------------------------------------

def test_cash_and_reservation_compatibility(client, pay_shop, db):
    w = pay_shop
    cash = place(client, w.c2, "order-key-cash") if fill_cart(client, w, w.c2, [(w.s1, 1)]) is None else None
    assert cash.status_code == 201 and cash.json()["payment_method"] == "pay_at_pickup"
    c = cash.json()
    assert start(client, w.c2, c).status_code == 409                                    # cash orders have no online attempt
    o = paid_order(client, w)
    assert bal(client, w, w.hyd_branch.id, w.s1)["reserved"] == 3
    for oid in (c["id"], o["id"]):
        for to in ("confirmed", "picking"):
            assert client.post(f"{API}/orders/{oid}/advance", headers=w.h(w.br_admin), json={"to": to}).status_code == 200
    for oid, qty in ((c["id"], 1), (o["id"], 2)):
        assert client.post(f"{API}/orders/{oid}/advance", headers=w.h(w.br_admin),
                           json={"to": "packed", "picks": [{"sku_id": w.s1, "quantity": qty}]}).status_code == 200
        assert client.post(f"{API}/orders/{oid}/advance", headers=w.h(w.br_admin), json={"to": "ready_for_dispatch"}).status_code == 200
    rec = client.post(f"{API}/orders/{c['id']}/payment", headers=w.h(w.br_admin), json={"amount": "1.05", "reference": "CB-0001"})
    assert rec.status_code == 200 and rec.json()["payment_status"] == "paid"
    for oid in (c["id"], o["id"]):
        assert client.post(f"{API}/orders/{oid}/advance", headers=w.h(w.br_admin), json={"to": "delivered"}).status_code == 200
    b = bal(client, w, w.hyd_branch.id, w.s1)
    assert (b["on_hand"], b["reserved"]) == (7, 0)
    assert client.post(f"{API}/payments/orders/{c['id']}/refunds", headers=w.h(w.fin, "rf-key-cash"),
                       json={"reason": "cash"}).status_code == 409
