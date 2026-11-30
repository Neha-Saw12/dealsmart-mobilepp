"""Prepaid memberships: plans, enrollment, verified payments, renewals, expiry, cancellation, refunds, benefits."""
import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.core.db import SessionLocal
from app.core.permissions import Role
from app.models import CustomerSubscription, SubscriptionEntitlement, SubscriptionPayment
from app.models.common import utcnow
from app.services import outbox, subscriptions

from .fake_razorpay import FakeRazorpay
from .test_commerce import API, H, address, checkout, customer, fill_cart, reset_auth_limiter, shop  # noqa: F401
from .test_payments import rzp, send_webhook  # noqa: F401
from .test_transfers import env  # noqa: F401

PLAN = {"code": "GOLD-3", "name": "Gold 3 months", "duration_months": 3, "currency": "INR", "price": "299.00", "tax_rate_pct": "18",
        "prices_include_tax": True, "status": "active", "grace_days": 0, "refund_window_days": 7,
        "benefits": [{"kind": "free_delivery", "title": "Free delivery", "config": {"min_order_value": "1.00"}},
                     {"kind": "loyalty", "title": "Member points"}]}


@pytest.fixture
def subs(shop, rzp, client):  # noqa: F811
    w = shop
    w.rzp = rzp
    r = client.post(f"{API}/subscriptions/plans", headers=w.h(w.super), json=PLAN)
    assert r.status_code == 201, r.text
    w.plan = r.json()
    w.fin = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])
    w.db.commit()
    return w


def enroll(client, w, c=None, key="sub-key-0001"):
    c = c or w.c1
    r = client.post(f"{API}/customer/subscriptions", headers=H(c, key), json={"plan_id": w.plan["id"]})
    assert r.status_code in (200, 201), r.text
    return r.json()


def pay(client, w, co, c=None, status=None, amount=None):
    c = c or w.c1
    p = w.rzp.pay(co["provider_order_id"], status=status, amount=amount)
    return client.post(f"{API}/customer/subscriptions/{co['subscription']['id']}/payments/verify", headers=H(c), json={
        "razorpay_order_id": p["order_id"], "razorpay_payment_id": p["id"],
        "razorpay_signature": FakeRazorpay.checkout_signature(p["order_id"], p["id"])}), p


def active(client, w, c=None, key="sub-key-0001"):
    co = enroll(client, w, c, key)
    r, _ = pay(client, w, co, c)
    assert r.json()["status"] == "active", r.text
    return co["subscription"]["id"]


def jobs(now=None):
    with SessionLocal() as s:
        out = subscriptions.run_jobs(s, now)
        s.commit()
    return out


# 1, 2, 3, 18, 19 ------------------------------------------------------------------------------------------------------

def test_plans_durations_editing_snapshot_and_admin_authorization(client, subs, db):
    w = subs
    h = w.h(w.super)
    assert w.plan["amount_minor"] == 29900 and w.plan["tax_minor"] == 4561 and w.plan["purchasable"]     # 18% included
    assert client.post(f"{API}/subscriptions/plans", headers=h, json={**PLAN, "code": "BAD-2", "duration_months": 2}).status_code == 422
    assert client.post(f"{API}/subscriptions/plans", headers=h, json={**PLAN, "code": "BAD-USD", "currency": "USD"}).status_code == 422
    assert client.post(f"{API}/subscriptions/plans", headers=h, json=PLAN).status_code == 409                     # duplicate code
    for months in (1, 6, 12):
        assert client.post(f"{API}/subscriptions/plans", headers=h, json={**PLAN, "code": f"P-{months}", "duration_months": months}).status_code == 201
    sid = active(client, w)
    r = client.patch(f"{API}/subscriptions/plans/{w.plan['id']}", headers=h, json={"price": "499.00", "benefits": []})
    assert r.status_code == 200 and r.json()["amount_minor"] == 49900 and r.json()["live_subscribers"] == 1
    sub = client.get(f"{API}/subscriptions/{sid}", headers=h).json()["subscription"]
    assert sub["price_minor"] == 29900 and len(sub["benefits"]) == 2                                    # original terms kept
    mig = client.post(f"{API}/subscriptions/{sid}/migrate-terms", headers=h, json={"reason": "Customer agreed to new plan terms"})
    assert mig.json()["price_minor"] == 49900 and mig.json()["benefits"] == []
    assert client.post(f"{API}/subscriptions/plans", headers=w.h(w.br_admin), json={**PLAN, "code": "X-1"}).status_code == 403
    assert client.get(f"{API}/subscriptions/plans", headers=w.h(w.br_admin)).status_code == 200            # read only
    assert client.get(f"{API}/subscriptions/plans", headers=w.h(w.hyd_wm)).status_code == 403
    assert client.get(f"{API}/subscriptions/plans", headers=w.h(w.other_super)).json() == []
    assert client.patch(f"{API}/subscriptions/plans/{w.plan['id']}", headers=w.h(w.other_super), json={"name": "Other org edit"}).status_code == 404
    client.patch(f"{API}/subscriptions/plans/{w.plan['id']}", headers=h, json={"status": "inactive"})
    assert client.get(f"{API}/shop/DM/subscription-plans").json() == [p for p in client.get(f"{API}/shop/DM/subscription-plans").json() if p["code"] != "GOLD-3"]


# 4, 5, 6, 7 -----------------------------------------------------------------------------------------------------------

def test_enrollment_needs_verified_payment_and_is_idempotent(client, subs, db):
    w = subs
    co = enroll(client, w)
    assert co["subscription"]["status"] == "pending_payment" and co["amount_minor"] == 29900
    assert "secret" not in str(co).lower()
    assert enroll(client, w)["payment_id"] == co["payment_id"]                                            # idempotency key replay
    r = client.post(f"{API}/customer/subscriptions", headers=H(w.c1, "sub-key-0002"), json={"plan_id": w.plan["id"]})
    assert r.status_code == 409                                                                         # one live membership
    sid = co["subscription"]["id"]
    forged = client.post(f"{API}/customer/subscriptions/{sid}/payments/verify", headers=H(w.c1), json={
        "razorpay_order_id": co["provider_order_id"], "razorpay_payment_id": "pay_fake000000001", "razorpay_signature": "0" * 64})
    assert forged.status_code == 400
    assert client.get(f"{API}/customer/subscriptions/current", headers=H(w.c1)).json()["benefits"] == []   # nothing before payment
    r, p = pay(client, w, co)
    s = r.json()
    assert s["status"] == "active" and s["current_period_end"] > s["current_period_start"]
    again = client.post(f"{API}/customer/subscriptions/{sid}/payments/verify", headers=H(w.c1), json={
        "razorpay_order_id": p["order_id"], "razorpay_payment_id": p["id"], "razorpay_signature": FakeRazorpay.checkout_signature(p["order_id"], p["id"])})
    assert again.status_code == 200
    send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=p, event_id="sub-evt-1"))
    send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=p, event_id="sub-evt-1"))
    outbox.run_until_idle(SessionLocal)
    assert db.scalar(select(func.count(SubscriptionEntitlement.id)).where(SubscriptionEntitlement.subscription_id == sid)) == 2   # granted once
    assert client.get(f"{API}/customer/subscriptions/{sid}", headers=H(w.c1)).json()["subscription"]["renewals"] == 0


def test_unauthorized_activation_attempts(client, subs, db):
    w = subs
    co = enroll(client, w)
    sid = co["subscription"]["id"]
    short = w.rzp.pay(co["provider_order_id"], amount=100)                                               # underpaid
    r = client.post(f"{API}/customer/subscriptions/{sid}/payments/verify", headers=H(w.c1), json={
        "razorpay_order_id": short["order_id"], "razorpay_payment_id": short["id"],
        "razorpay_signature": FakeRazorpay.checkout_signature(short["order_id"], short["id"])})
    assert r.json()["status"] == "pending_payment"
    other = client.post(f"{API}/customer/subscriptions/{sid}/payments/verify", headers=H(w.c2), json={
        "razorpay_order_id": co["provider_order_id"], "razorpay_payment_id": short["id"], "razorpay_signature": "x" * 64})
    assert other.status_code == 404                                                                     # cross-customer
    assert client.get(f"{API}/customer/subscriptions/{sid}", headers=H(w.c2)).status_code == 404
    assert client.get(f"{API}/subscriptions", headers=H(w.c1)).status_code == 401                        # customer token on admin API
    raw, hdr = FakeRazorpay.webhook("payment.captured", payment=w.rzp.pay(co["provider_order_id"]), secret="attacker")
    assert send_webhook(client, raw, hdr).status_code == 400
    assert db.scalar(select(CustomerSubscription.status).where(CustomerSubscription.id == sid)).value == "pending_payment"


# 8, 16 ---------------------------------------------------------------------------------------------------------------

def test_renewal_extends_from_term_end_and_concurrent_renewals_share_one_payment(client, subs, db):
    w = subs
    sid = active(client, w)
    assert client.post(f"{API}/customer/subscriptions/{sid}/renew", headers=H(w.c1, "renew-0001")).status_code == 409   # too early
    end = utcnow() + timedelta(days=5)
    db.execute(update(CustomerSubscription).where(CustomerSubscription.id == sid).values(current_period_end=end))
    db.commit()
    barrier, results = threading.Barrier(3), []

    def go(k):
        barrier.wait()
        results.append(client.post(f"{API}/customer/subscriptions/{sid}/renew", headers=H(w.c1, f"renew-{k:04d}")))

    ts = [threading.Thread(target=go, args=(k,)) for k in (11, 12, 13)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    ok = [r.json() for r in results if r.status_code in (200, 201)]
    assert ok and len({r["payment_id"] for r in ok}) == 1                                               # never two renewal charges
    assert db.scalar(select(func.count(SubscriptionPayment.id)).where(SubscriptionPayment.subscription_id == sid, SubscriptionPayment.kind == "renewal")) == 1
    r, _ = pay(client, w, ok[0])
    s = r.json()
    assert s["status"] == "active" and s["renewals"] == 1
    db.expire_all()
    new_end = db.get(CustomerSubscription, sid).current_period_end
    assert new_end == subscriptions.add_months(end, 3)                                                  # contiguous, no lost days
    assert client.post(f"{API}/customer/subscriptions/{sid}/renew", headers=H(w.c1, "renew-0099")).status_code == 409   # next term paid / not open


# 9, 17 ---------------------------------------------------------------------------------------------------------------

def test_expiry_grace_reminders_and_job_idempotency(client, subs, db):
    w = subs
    sid = active(client, w)
    db.execute(update(CustomerSubscription).where(CustomerSubscription.id == sid).values(current_period_end=utcnow() + timedelta(days=3)))
    db.commit()
    assert jobs()["reminders"] == 1 and jobs()["reminders"] == 0                                         # reminder once per term
    assert client.get(f"{API}/customer/subscriptions/current", headers=H(w.c1)).json()["subscription"]["renewal_due"] is True
    later = utcnow() + timedelta(days=4)
    assert jobs(later)["expired"] == 1 and jobs(later)["expired"] == 0                                   # idempotent
    assert db.scalar(select(CustomerSubscription.status).where(CustomerSubscription.id == sid)).value == "expired"
    assert client.post(f"{API}/customer/subscriptions/{sid}/renew", headers=H(w.c1, "renew-late")).status_code == 409
    # grace period plan: past_due (no benefits), renewal restores; after grace -> expired
    db.execute(update(CustomerSubscription).values(grace_days=3))
    c3 = customer(client, "nila@example.com")
    sid2 = active(client, w, c3, "sub-key-0003")
    db.execute(update(CustomerSubscription).where(CustomerSubscription.id == sid2).values(current_period_end=utcnow() - timedelta(hours=1), grace_days=3))
    db.commit()
    assert jobs()["past_due"] == 1
    assert client.get(f"{API}/customer/subscriptions/current", headers=H(c3)).json()["benefits"] == []
    assert jobs(utcnow() + timedelta(days=4))["expired"] == 1
    # unpaid checkout: payment window closes, membership cancelled
    c4 = customer(client, "omar@example.com")
    co = enroll(client, w, c4, "sub-key-0004")
    assert jobs(utcnow() + timedelta(hours=1))["pending_cancelled"] == 1
    assert db.scalar(select(CustomerSubscription.status).where(CustomerSubscription.id == co["subscription"]["id"])).value == "cancelled"


# 10, 11, 12, 15 ------------------------------------------------------------------------------------------------------------

def test_cancellation_refunds_benefits_and_transitions(client, subs, db):
    w = subs
    sid = active(client, w)
    aid = address(client, w.c1)
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    q = checkout(client, w.c1, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=aid).json()
    assert q["delivery_fee"] == "0.00" and q["membership_benefit"]["applied"] is True and q["membership_benefit"]["amount_waived"] == "40.00"
    o = client.post(f"{API}/customer/orders", headers=H(w.c1, "order-member-01"), json={"fulfillment_type": "delivery",
                    "payment_method": "cash_on_delivery", "address_id": aid, "checkout_token": q["checkout_token"]}).json()
    assert o["delivery_fee"] == "0.00" and o["membership_benefit"]["subscription_id"] == sid           # snapshot on the order
    r = client.post(f"{API}/customer/subscriptions/{sid}/cancel", headers=H(w.c1), json={"mode": "end_of_term", "reason": "Moving away"})
    assert r.json()["cancel_at_period_end"] is True and r.json()["status"] == "active"
    assert client.post(f"{API}/subscriptions/{sid}/reinstate", headers=w.h(w.super), json={"reason": "not suspended"}).status_code == 409
    assert client.post(f"{API}/subscriptions/{sid}/cancel", headers=w.h(w.br_admin), json={"policy": "immediate", "reason": "x" * 5, "refund": True}).status_code == 403
    r = client.post(f"{API}/subscriptions/{sid}/cancel", headers=w.h(w.super), json={"policy": "immediate", "reason": "Customer request", "refund": True})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    detail = client.get(f"{API}/subscriptions/{sid}", headers=w.h(w.super)).json()
    assert detail["refunds"][0]["status"] == "processed" and detail["refunds"][0]["amount_minor"] == 29900 and detail["active_benefits"] == []
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    q2 = checkout(client, w.c1, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=aid).json()
    assert q2["delivery_fee"] == "40.00" and q2["membership_benefit"] is None                          # benefit ended
    assert client.post(f"{API}/subscriptions/{sid}/suspend", headers=w.h(w.super), json={"reason": "invalid"}).status_code == 409
    assert client.post(f"{API}/subscriptions/{sid}/cancel", headers=w.h(w.super), json={"policy": "immediate", "reason": "again"}).status_code == 409
    # outside the refund window: refund refused
    c5 = customer(client, "pia@example.com")
    sid5 = active(client, w, c5, "sub-key-0005")
    db.execute(update(SubscriptionPayment).where(SubscriptionPayment.subscription_id == sid5).values(captured_at=utcnow() - timedelta(days=10)))
    db.commit()
    r = client.post(f"{API}/subscriptions/{sid5}/cancel", headers=w.h(w.super), json={"policy": "immediate", "reason": "late", "refund": True})
    assert r.status_code == 409 and "refund window" in r.json()["detail"]
    assert client.post(f"{API}/subscriptions/{sid5}/suspend", headers=w.h(w.super), json={"reason": "Fraud check"}).json()["status"] == "suspended"
    assert client.get(f"{API}/customer/subscriptions/current", headers=H(c5)).json()["benefits"] == []    # suspended: no benefits
    assert client.post(f"{API}/subscriptions/{sid5}/reinstate", headers=w.h(w.super), json={"reason": "Cleared"}).json()["status"] == "active"


def test_late_capture_after_cancellation_becomes_refund_request(client, subs, db):
    w = subs
    co = enroll(client, w)
    sid = co["subscription"]["id"]
    assert client.post(f"{API}/customer/subscriptions/{sid}/cancel", headers=H(w.c1), json={"mode": "end_of_term", "reason": "Changed mind"}).json()["status"] == "cancelled"
    late = w.rzp.pay(co["provider_order_id"])
    send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=late, event_id="late-sub-1"))
    outbox.run_until_idle(SessionLocal)
    d = client.get(f"{API}/subscriptions/{sid}", headers=w.h(w.super)).json()
    assert d["subscription"]["status"] == "cancelled" and d["active_benefits"] == []
    assert d["refunds"][0]["status"] == "requested"
    r = client.post(f"{API}/subscriptions/refunds/{d['refunds'][0]['id']}/execute", headers=w.h(w.fin))
    assert r.json()["status"] == "processed"


# 13, 14, 20 -----------------------------------------------------------------------------------------------------------------

def test_isolation_reports_and_order_payment_compatibility(client, subs, db):
    w = subs
    sid = active(client, w)
    assert client.get(f"{API}/subscriptions/{sid}", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/subscriptions", headers=w.h(w.other_super)).json() == []
    assert client.get(f"{API}/customer/subscriptions", headers=H(w.c2)).json() == []
    lst = client.get(f"{API}/subscriptions", headers=w.h(w.br_admin)).json()
    assert lst[0]["customer_name"] and lst[0]["customer_email"] is None                                  # e-mail only for managers
    assert client.get(f"{API}/subscriptions", headers=w.h(w.super)).json()[0]["customer_email"]
    s = client.get(f"{API}/subscriptions/summary", headers=w.h(w.super)).json()
    assert s["active"] == 1 and s["verified_revenue"] == [{"currency": "INR", "captured_minor": 29900, "refunded_minor": 0, "net_minor": 29900}]
    assert s["plan_distribution"][0]["active"] == 1
    assert client.get(f"{API}/subscriptions/summary", headers=w.h(w.other_super)).json()["verified_revenue"] == []
    # Phase 7B order payments still route to the order handler through the same webhook endpoint
    from .test_payments import online_order, start
    client.put(f"{API}/orders/settings/{w.hyd_branch.id}", headers=w.h(w.super), json={
        "online_orders_enabled": True, "pickup_enabled": True, "delivery_enabled": True, "delivery_fee": "40",
        "serviceable_postal_codes": ["500001"], "prices_include_tax": False, "online_payments_enabled": True})
    o = online_order(client, w, w.c2, "order-key-0042", qty=1)
    a = start(client, w.c2, o).json()
    send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=w.rzp.pay(a["provider_order_id"]), event_id="order-evt-42"))
    outbox.run_until_idle(SessionLocal)
    assert client.get(f"{API}/customer/orders/{o['id']}", headers=H(w.c2)).json()["payment_status"] == "paid"
