"""Customer release readiness: password reset / e-mail verification / session revocation, customer notifications and
FCM push, support tickets (customer + staff, isolation, audit), order history, return-photo evidence, and recovery of
interrupted membership payments (idempotency, provider reconciliation, concurrency)."""
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.permissions import Role
from app.main import app
from app.models import Customer, CustomerAuthCode, CustomerDevice, CustomerNotification, OutboxEvent, SubscriptionPayment, SupportMessage
from app.models.common import utcnow
from app.services import fcm, notify

from .test_commerce import API, PW, H, address, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_feedback_returns import adv, deliver, mem_media, png, policy, product_of, ret, staff  # noqa: F401
from .test_payments import drain, pay_shop, rzp  # noqa: F401
from .test_subscriptions import PLAN, active, enroll, subs  # noqa: F401
from .test_transfers import env  # noqa: F401


class Mailbox:
    name = "capture"

    def __init__(self):
        self.sent: list[notify.Message] = []

    def send(self, msg):
        self.sent.append(msg)
        return notify.Result(status="sent", provider="capture")

    def code(self, i: int = -1) -> str:
        return re.search(r"\b([A-Z2-9]{8})\b", self.sent[i].body).group(1)


@pytest.fixture
def mailbox():
    m = Mailbox()
    notify.set_channel("email", m)
    yield m
    notify.set_channel("email", None)


def reset_request(client, email, ip=None):
    return client.post(f"{API}/customer/auth/password-reset/request", json={"org_code": "DM", "email": email},
                       headers={"x-forwarded-for": ip} if ip else {})


def reset_confirm(client, email, code, pw="new-password-123"):
    return client.post(f"{API}/customer/auth/password-reset/confirm", json={"org_code": "DM", "email": email, "code": code, "new_password": pw})


def login(client, email, pw=PW):
    return client.post(f"{API}/customer/auth/login", json={"org_code": "DM", "email": email, "password": pw})


# --- account security ---------------------------------------------------------------------------------------------------

def test_password_reset_is_single_use_short_lived_and_does_not_enumerate(client, shop, db, mailbox, caplog):
    w = shop
    caplog.set_level(logging.DEBUG)
    known, unknown = reset_request(client, "asha@example.com"), reset_request(client, "nobody@example.com")
    assert known.status_code == unknown.status_code == 202 and known.json() == unknown.json()
    drain()
    assert [m.to for m in mailbox.sent] == ["asha@example.com"]
    code = mailbox.code()
    # the code exists nowhere in clear: not in the DB, the outbox (scrubbed), the audit trail or the logs
    dump = json.dumps([r[0] for r in db.execute(text("SELECT payload FROM event_outbox"))] +
                      [r[0] for r in db.execute(text("SELECT data FROM audit_events"))] + [r[0] for r in db.execute(text("SELECT code_hash FROM customer_auth_codes"))])
    assert code not in dump and code not in caplog.text
    assert not any(json.loads(json.dumps(p)).get("sealed") for (p,) in db.execute(text("SELECT payload FROM event_outbox WHERE topic = 'customer.auth_email'")))

    old_session = H(w.c1)
    assert reset_confirm(client, "nobody@example.com", code).status_code == 400                      # same generic answer
    assert reset_confirm(client, "asha@example.com", "WRONG234").json() == reset_confirm(client, "nobody@example.com", "WRONG234").json()
    assert reset_confirm(client, "asha@example.com", code).status_code == 204
    assert reset_confirm(client, "asha@example.com", code).status_code == 400                        # single use
    assert client.get(f"{API}/customer/me", headers=old_session).status_code == 401                 # sessions ended
    assert login(client, "asha@example.com").status_code == 401
    assert login(client, "asha@example.com", "new-password-123").status_code == 200
    actions = [a for (a,) in db.execute(text("SELECT action FROM audit_events WHERE action LIKE 'customer.%' ORDER BY id"))]
    assert "customer.password_reset" in actions and "customer.password_reset_failed" in actions


def test_reset_code_attempt_limit_expiry_and_request_quotas(client, shop, db, mailbox):
    reset_request(client, "asha@example.com")
    drain()
    code = mailbox.code()
    for _ in range(settings.customer_code_max_attempts):
        assert reset_confirm(client, "asha@example.com", "WRONG234").status_code == 400
    assert reset_confirm(client, "asha@example.com", code).status_code == 400                         # voided after the limit
    reset_request(client, "asha@example.com")
    drain()
    code2 = mailbox.code()
    db.execute(update(CustomerAuthCode).where(CustomerAuthCode.used_at.is_(None)).values(expires_at=utcnow() - timedelta(seconds=1)))
    db.commit()
    assert reset_confirm(client, "asha@example.com", code2).status_code == 400                        # expired
    drain()
    sent = len(mailbox.sent)
    for _ in range(3):                                                                                # 2 already sent; quota 3 / hour
        assert reset_request(client, "asha@example.com").status_code == 202
    drain()
    assert len(mailbox.sent) == sent + 1                                                              # the rest: accepted, not sent
    for i in range(settings.customer_code_requests_per_ip_per_hour - 5):
        reset_request(client, f"x{i}@example.com")
    assert reset_request(client, "y@example.com").status_code == 429                                  # per-client limit


def test_email_verification_password_change_and_sign_out_everywhere(client, shop, db, mailbox):
    w = shop
    db.execute(update(Customer).where(Customer.email == "asha@example.com").values(email_verified=False))   # an account from before
    db.commit()                                                                                      # code-confirmed sign-up
    assert client.post(f"{API}/customer/account/verify-email/request", headers=H(w.c1)).status_code == 202
    drain()
    assert client.post(f"{API}/customer/account/verify-email/confirm", headers=H(w.c1), json={"code": "WRONG234"}).status_code == 400
    r = client.post(f"{API}/customer/account/verify-email/confirm", headers=H(w.c1), json={"code": mailbox.code()})
    assert r.status_code == 200 and r.json()["email_verified"] is True
    assert client.post(f"{API}/customer/account/verify-email/request", headers=H(w.c1)).status_code == 409
    # password change: current password required, other sessions end, this device gets a fresh token
    other_device = {"Authorization": f"Bearer {login(client, 'asha@example.com').json()['access_token']}"}
    assert client.post(f"{API}/customer/account/password", headers=H(w.c1), json={"current_password": "nope", "new_password": "another-pass-12"}).status_code == 400
    r = client.post(f"{API}/customer/account/password", headers=H(w.c1), json={"current_password": PW, "new_password": "another-pass-12"})
    assert r.status_code == 200
    fresh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get(f"{API}/customer/me", headers=other_device).status_code == 401
    assert client.get(f"{API}/customer/me", headers=fresh).status_code == 200
    assert client.post(f"{API}/customer/account/sessions/revoke", headers=fresh).status_code == 204
    assert client.get(f"{API}/customer/me", headers=fresh).status_code == 401
    # staff tokens and MFA are untouched: a staff token is still refused on customer routes
    assert client.get(f"{API}/customer/me", headers=w.h(w.super)).status_code == 401


def register(client, email, pw=PW, name="New Shopper"):
    return client.post(f"{API}/customer/auth/register", json={"org_code": "DM", "full_name": name, "email": email, "password": pw})


def register_confirm(client, email, code, pw=PW):
    return client.post(f"{API}/customer/auth/register/confirm", json={"org_code": "DM", "email": email, "code": code, "password": pw})


def test_registration_does_not_reveal_existing_accounts_or_duplicate_them(client, shop, db, mailbox):
    from .test_commerce import registration_code
    new = register(client, "new.shopper@example.com")
    drain()                                                                               # first code e-mailed
    existing = register(client, "asha@example.com", pw="someone-elses-pw")
    again = register(client, "new.shopper@example.com")                                  # a still-pending sign-up
    assert new.status_code == existing.status_code == again.status_code == 202
    assert new.json() == existing.json() == again.json()
    assert db.scalar(select(func.count()).select_from(Customer).where(Customer.email == "asha@example.com")) == 1
    # the existing account is untouched (its password still works, the attempted one does not) and gets a notice, no code
    assert login(client, "asha@example.com").status_code == 200
    assert login(client, "asha@example.com", "someone-elses-pw").status_code == 401
    drain()
    notice = [m for m in mailbox.sent if m.to == "asha@example.com"]
    assert len(notice) == 1 and "already has an account" in notice[0].body and not re.search(r"\b[A-Z2-9]{8}\b", notice[0].body)
    register(client, "asha@example.com")
    drain()
    assert len([m for m in mailbox.sent if m.to == "asha@example.com"]) == 1                     # at most one notice an hour
    # a pending account cannot sign in: the same 401 as a wrong password; reset does not reach it either
    assert login(client, "new.shopper@example.com").json() == login(client, "asha@example.com", "wrong-password-1").json()
    # the second sign-up voided the first code; wrong codes are one generic error, also for active / unknown e-mails
    codes = [m for m in mailbox.sent if m.to == "new.shopper@example.com"]
    assert len(codes) == 2
    first = re.search(r"\b([A-Z2-9]{8})\b", codes[0].body).group(1)
    assert register_confirm(client, "new.shopper@example.com", first).status_code == 400
    assert register_confirm(client, "asha@example.com", "ABCD2345").json() == register_confirm(client, "nobody@example.com", "ABCD2345").json() \
        == register_confirm(client, "new.shopper@example.com", "ABCD2345").json() == {"detail": "The code is invalid or has expired. Request a new one."}
    # the code holder chooses the password: whoever started the sign-up cannot sign in with theirs afterwards
    code = re.search(r"\b([A-Z2-9]{8})\b", codes[1].body).group(1)
    r = register_confirm(client, "new.shopper@example.com", code, pw="mailbox-owner-pw")
    assert r.status_code == 200
    me = client.get(f"{API}/customer/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["email_verified"] is True and me["full_name"] == "New Shopper"
    assert login(client, "new.shopper@example.com").status_code == 401 and login(client, "new.shopper@example.com", "mailbox-owner-pw").status_code == 200
    assert register_confirm(client, "new.shopper@example.com", code).status_code == 400                     # single use
    # attempt limit: the code dies after CUSTOMER_CODE_MAX_ATTEMPTS misses
    register(client, "late@example.com")
    good = registration_code("late@example.com")
    for _ in range(settings.customer_code_max_attempts):
        register_confirm(client, "late@example.com", "WRONG234")
    assert register_confirm(client, "late@example.com", good).status_code in (400, 429)
    actions = {a for (a,) in db.execute(text("SELECT action FROM audit_events WHERE action LIKE 'customer.regist%'"))}
    assert {"customer.registration_requested", "customer.register", "customer.registration_failed"} <= actions


def test_unconfirmed_sign_ups_are_purged_after_the_retention_period(client, shop, db):
    from app.services import customer_account
    register(client, "never.confirmed@example.com")
    register(client, "recent@example.com")
    db.execute(update(Customer).where(Customer.email == "never.confirmed@example.com")
               .values(created_at=utcnow() - timedelta(days=settings.customer_pending_days + 1)))
    db.commit()
    assert customer_account.purge_pending(db) == 1
    db.commit()
    emails = set(db.scalars(select(Customer.email)))
    assert "never.confirmed@example.com" not in emails and {"recent@example.com", "asha@example.com", "ravi@example.com"} <= emails
    assert register(client, "never.confirmed@example.com").status_code == 202                          # free to sign up again


def test_concurrent_registrations_create_one_account(client, shop, db):
    def go(i):
        with TestClient(app) as c:
            return register(c, "race@example.com", name=f"Racer {i}").status_code
    with ThreadPoolExecutor(6) as ex:
        assert set(ex.map(go, range(6))) == {202}
    assert db.scalar(select(func.count()).select_from(Customer).where(Customer.email == "race@example.com")) == 1


def test_customer_auth_limits_per_address_and_per_account(client, shop, monkeypatch):
    monkeypatch.setattr(settings, "customer_auth_attempts_per_ip_per_minute", 3)
    codes = [login(client, f"stuff{i}@example.com", "x" * 10).status_code for i in range(4)]
    assert codes == [401, 401, 401, 429]                                        # credential stuffing across e-mails
    monkeypatch.setattr(settings, "customer_auth_attempts_per_ip_per_minute", 60)
    monkeypatch.setattr(settings, "customer_auth_attempts_per_account_per_minute", 2)
    proxied = TestClient(app, client=("127.0.0.1", 50000))                       # behind the trusted proxy / BFF
    hit = lambda ip: proxied.post(f"{API}/customer/auth/login", json={"org_code": "DM", "email": "ravi@example.com", "password": "x" * 10},  # noqa: E731
                                  headers={"x-forwarded-for": ip}).status_code
    assert [hit("198.51.100.1"), hit("198.51.100.2"), hit("198.51.100.3")] == [401, 401, 429]   # rotating addresses do not help
    monkeypatch.setattr(settings, "customer_auth_attempts_per_account_per_minute", 20)
    monkeypatch.setattr(settings, "customer_auth_attempts_per_ip_per_minute", 2)
    other = lambda ip, e: proxied.post(f"{API}/customer/auth/login", json={"org_code": "DM", "email": e, "password": "x" * 10},  # noqa: E731
                                       headers={"x-forwarded-for": ip}).status_code
    # the client address is the forwarded one: two shoppers behind the same proxy do not share a budget
    assert [other("198.51.100.7", "a7@example.com"), other("198.51.100.7", "b7@example.com"), other("198.51.100.8", "a8@example.com")] == [401, 401, 401]


def test_email_not_configured_is_reported_not_faked(client, shop, db, caplog):
    caplog.set_level(logging.INFO)
    reset_request(client, "asha@example.com")
    assert drain()["failed"] == 0
    assert "no provider configured" in caplog.text


# --- notifications ------------------------------------------------------------------------------------------------------

def inbox(client, c, **q):
    r = client.get(f"{API}/customer/notifications", headers=H(c), params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_order_lifecycle_notifications_inbox_and_isolation(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    deliver(client, w, o, [(w.s1, 1)])
    kinds = [(n["kind"], n["title"]) for n in reversed(inbox(client, w.c1)["items"])]
    assert kinds == [("order.placed", "Order placed"), ("order.status", "Order confirmed"), ("order.status", "Ready for pickup"),
                     ("order.status", "Order delivered")]
    page = inbox(client, w.c1)
    assert page["unread"] == 4 and all(n["data"] == {"order_id": o["id"], **({"status": n["data"]["status"]} if "status" in n["data"] else {})} for n in page["items"])
    first = page["items"][0]["id"]
    assert client.post(f"{API}/customer/notifications/{first}/read", headers=H(w.c2)).status_code == 404     # not theirs
    assert inbox(client, w.c2)["items"] == []
    assert client.post(f"{API}/customer/notifications/{first}/read", headers=H(w.c1)).status_code == 204
    assert inbox(client, w.c1)["unread"] == 3
    assert client.post(f"{API}/customer/notifications/read-all", headers=H(w.c1)).status_code == 204
    assert inbox(client, w.c1, unread=True)["items"] == []
    # no PII in notification payloads
    assert "asha@example.com" not in json.dumps(page)


def test_payment_refund_return_complaint_and_membership_notifications(client, subs, db):
    w = subs
    sid = active(client, w)
    assert ("membership.activated", "Membership active") in [(n["kind"], n["title"]) for n in inbox(client, w.c1)["items"]]
    # return approved / rejected, complaint updated
    policy(client, w)
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    o = place(client, w.c1).json()
    deliver(client, w, o, [(w.s1, 2)], cash=o["grand_total"])
    rid = ret(client, w.c1, o, [{"order_item_id": o["items"][0]["id"], "quantity": 1}], images_base64=[png()]).json()["id"]
    assert staff(client, w, rid, "decision", approve=True, note="Damage visible in photo").status_code == 200
    cp = client.post(f"{API}/customer/orders/{o['id']}/feedback", headers=H(w.c1),
                     json={"kind": "complaint", "category": "packaging", "comment": "Torn bag"}).json()
    r = client.post(f"{API}/feedback/items/{cp['id']}", headers=w.h(w.br_admin), json={"status": "in_progress", "response": "Looking into it"})
    assert r.status_code == 200, r.text
    kinds = {n["kind"] for n in inbox(client, w.c1, limit=100)["items"]}
    assert {"return.approved", "complaint.updated", "membership.activated", "order.placed"} <= kinds
    # membership expiry reminder (subscription job) notifies once per term
    from app.services import subscriptions as subs_svc
    db.execute(text("UPDATE customer_subscriptions SET current_period_end = now() + interval '2 days' WHERE id = :i"), {"i": sid})
    db.commit()
    with SessionLocal() as s:
        subs_svc.run_jobs(s)
        s.commit()
        subs_svc.run_jobs(s)
        s.commit()
    reminders = [n for n in inbox(client, w.c1, limit=100)["items"] if n["kind"] == "membership.expiry_reminder"]
    assert len(reminders) == 1


def test_online_payment_and_refund_notifications(client, pay_shop, db):
    from .test_payments import paid_order
    w = pay_shop
    paid_order(client, w)
    titles = [n["title"] for n in inbox(client, w.c1)["items"]]
    assert "Payment confirmed" in titles and titles.count("Payment confirmed") == 1


# --- push (FCM) ---------------------------------------------------------------------------------------------------------

def fake_fcm(statuses: dict[str, int]):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    sa = json.dumps({"client_email": "push@dealsmart-test.iam.gserviceaccount.com", "private_key": pem, "token_uri": "https://oauth2.test/token"})
    calls = []

    def handler(req: httpx.Request):
        if req.url.host == "oauth2.test":
            assertion = dict(x.split("=", 1) for x in req.content.decode().split("&"))["assertion"]
            import jwt as pyjwt
            claims = pyjwt.decode(assertion, key.public_key(), algorithms=["RS256"], audience="https://oauth2.test/token")
            assert claims["scope"].endswith("firebase.messaging")
            return httpx.Response(200, json={"access_token": "ya29.test", "expires_in": 3600})
        body = json.loads(req.content)
        calls.append(body["message"])
        assert req.headers["authorization"] == "Bearer ya29.test"
        st = statuses.get(body["message"]["token"], 200)
        return httpx.Response(st, json={"error": {"status": "UNREGISTERED"}} if st == 404 else {"name": "projects/x/messages/1"})

    return fcm.FcmClient("dealsmart-test", sa, transport=httpx.MockTransport(handler)), calls


def test_device_registration_and_fcm_push_delivery(client, shop, db):
    w = shop
    good, stale = "fcm_" + "a" * 40, "fcm_" + "b" * 40
    for tok in (good, stale):
        assert client.post(f"{API}/customer/devices", headers=H(w.c1), json={"token": tok, "platform": "android"}).status_code == 204
    assert client.post(f"{API}/customer/devices", headers=H(w.c1), json={"token": "bad token!", "platform": "android"}).status_code == 422
    # not configured: inbox only, push reported as not_configured
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    place(client, w.c1)
    drain()
    assert db.scalar(select(CustomerNotification.push_status)) == "not_configured"
    client_, calls = fake_fcm({stale: 404})
    fcm.set_client(client_)
    try:
        fill_cart(client, w, w.c1, [(w.s1, 1)])
        o = place(client, w.c1, key="order-key-0002")
        assert o.status_code in (200, 201)
        db.execute(update(CustomerNotification).values(push_status="pending"))
        db.execute(update(OutboxEvent).where(OutboxEvent.topic == "customer.push").values(status="PENDING"))
        db.commit()
        drain()
    finally:
        fcm.set_client(None)
    db.expire_all()
    assert db.scalar(select(CustomerNotification.push_status).order_by(CustomerNotification.id.desc()).limit(1)) == "sent"
    assert {c["token"] for c in calls} == {good, stale}
    assert calls[0]["notification"]["title"] == "Order placed" and set(calls[0]["data"]) == {"notification_id", "kind", "order_id"}
    assert calls[0]["android"]["notification"]["channel_id"] == "dealsmart_updates"          # the app's notification channel
    assert db.scalar(select(CustomerDevice.active).where(CustomerDevice.token == stale)) is False      # unregistered token retired
    # a token re-registered by another customer moves to them (one device, one account)
    assert client.post(f"{API}/customer/devices", headers=H(w.c2), json={"token": good, "platform": "android"}).status_code == 204
    assert db.scalar(select(CustomerDevice.customer_id).where(CustomerDevice.token == good)) == w.c2["id"]
    assert client.post(f"{API}/customer/devices/unregister", headers=H(w.c2), json={"token": good}).status_code == 204


# --- support ------------------------------------------------------------------------------------------------------------

def new_ticket(client, c, key="tkt-key-0001", **body):
    return client.post(f"{API}/customer/support/tickets", headers=H(c, key),
                       json={"category": "order", "subject": "Wrong item", "message": "I received the wrong size.", **body})


def test_support_ticket_lifecycle_isolation_assignment_and_audit(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    assert new_ticket(client, w.c2, order_id=o["id"]).status_code == 404                     # not their order
    r = new_ticket(client, w.c1, order_id=o["id"])
    assert r.status_code == 201
    t = r.json()
    assert new_ticket(client, w.c1, order_id=o["id"]).json()["id"] == t["id"]                 # idempotent
    assert t["reference"].startswith("SUP-") and t["order_reference"] == o["reference"] and t["status"] == "open"
    assert client.get(f"{API}/customer/support/tickets/{t['id']}", headers=H(w.c2)).status_code == 404
    url = f"{API}/support/tickets/{t['id']}"
    # staff scope: same-store branch admin and super admin yes; another org, a store outside scope, no permission: no
    assert client.get(url, headers=w.h(w.br_admin)).status_code == 200
    assert client.get(url, headers=w.h(w.other_super)).status_code == 404
    assert client.get(url, headers=w.h(w.blr_admin)).status_code == 404
    assert client.get(url, headers=w.h(w.hyd_wm)).status_code == 403
    # internal note invisible to the customer; staff reply notifies and awaits the customer
    assert client.post(f"{url}/messages", headers=w.h(w.br_admin), json={"body": "Check CCTV first", "internal": True}).status_code == 200
    assert client.post(f"{url}/messages", headers=w.h(w.br_admin), json={"body": "Sorry! We will exchange it."}).status_code == 200
    mine = client.get(f"{API}/customer/support/tickets/{t['id']}", headers=H(w.c1)).json()
    assert [m["body"] for m in mine["messages"]] == ["I received the wrong size.", "Sorry! We will exchange it."]
    assert mine["status"] == "awaiting_customer" and mine["messages"][1]["author_name"] == "DealsMart support"
    assert "support.updated" in {n["kind"] for n in inbox(client, w.c1)["items"]}
    # assignment: only colleagues with support:manage who can see the ticket
    assert client.patch(url, headers=w.h(w.super), json={"assign": True, "assigned_user_id": w.hyd_wm.id}).status_code == 422
    assert client.patch(url, headers=w.h(w.super), json={"assign": True, "assigned_user_id": w.blr_admin.id}).status_code == 422
    r = client.patch(url, headers=w.h(w.super), json={"assign": True, "assigned_user_id": w.br_admin.id})
    assert r.status_code == 200 and r.json()["assigned_name"] == w.br_admin.full_name
    assert client.get(f"{API}/support/tickets?assigned=me", headers=w.h(w.br_admin)).json()[0]["id"] == t["id"]
    # customer reply reopens; staff resolves; invalid transition refused; customer closes
    assert client.post(f"{API}/customer/support/tickets/{t['id']}/messages", headers=H(w.c1), json={"body": "Thanks, size M please"}).json()["status"] == "in_progress"
    assert client.patch(url, headers=w.h(w.br_admin), json={"status": "resolved"}).json()["status"] == "resolved"
    assert client.post(f"{API}/customer/support/tickets/{t['id']}/close", headers=H(w.c1)).json()["status"] == "closed"
    assert client.patch(url, headers=w.h(w.br_admin), json={"status": "open"}).status_code == 409
    assert client.post(f"{API}/customer/support/tickets/{t['id']}/messages", headers=H(w.c1), json={"body": "one more"}).status_code == 409
    # conversation is append-only; staff actions audited
    with pytest.raises(Exception, match="append-only"):
        db.execute(update(SupportMessage).values(body="tampered"))
    db.rollback()
    actions = [a for (a,) in db.execute(text("SELECT action FROM audit_events WHERE entity_type = 'support_ticket' ORDER BY id"))]
    assert {"support.ticket_created", "support.internal_note", "support.staff_reply", "support.updated", "support.customer_reply",
            "support.closed_by_customer"} <= set(actions)
    # general tickets (no order) are handled by regional / super admins, not store-scoped staff
    g = new_ticket(client, w.c2, key="tkt-key-0002", category="account", order_id=None).json()
    assert client.get(f"{API}/support/tickets/{g['id']}", headers=w.h(w.hyd_admin)).status_code == 200
    assert client.get(f"{API}/support/tickets/{g['id']}", headers=w.h(w.br_admin)).status_code == 404


# --- order history and return evidence -----------------------------------------------------------------------------------

def test_order_history_exposes_recorded_statuses_only(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    adv(client, w, o, "confirmed")
    r = client.get(f"{API}/customer/orders/{o['id']}/history", headers=H(w.c1))
    assert [h["status"] for h in r.json()] == ["placed", "confirmed"]
    assert set(r.json()[0]) == {"status", "event", "at"}                                       # no staff identities / notes
    assert client.get(f"{API}/customer/orders/{o['id']}/history", headers=H(w.c2)).status_code == 404


def test_return_photos_only_for_the_owner(client, shop, db):
    w = shop
    policy(client, w)
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    deliver(client, w, o, [(w.s1, 1)], cash=o["grand_total"])
    rr = ret(client, w.c1, o, [{"order_item_id": o["items"][0]["id"], "quantity": 1}], images_base64=[png()]).json()
    url = f"{API}/customer/returns/{rr['id']}/images/{rr['image_ids'][0]}"
    r = client.get(url, headers=H(w.c1))
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and "private" in r.headers["cache-control"]
    assert client.get(url + "?thumb=true", headers=H(w.c1)).status_code == 200
    assert client.get(url, headers=H(w.c2)).status_code == 404
    assert client.get(url).status_code == 401
    assert client.get(url, headers=w.h(w.super)).status_code == 401                            # staff use their own route


# --- membership payment recovery -----------------------------------------------------------------------------------------

def resume(client, c, sid, key):
    return client.post(f"{API}/customer/subscriptions/{sid}/payments/resume", headers=H(c, key))


def test_resume_reuses_the_live_attempt_and_replaces_an_expired_one(client, subs, db):
    w = subs
    co = enroll(client, w)
    sid = co["subscription"]["id"]
    orders_before = len(w.rzp.orders)
    r = resume(client, w.c1, sid, "resume-0001")
    assert r.status_code == 200 and r.json()["provider_order_id"] == co["provider_order_id"] and len(w.rzp.orders) == orders_before
    db.execute(update(SubscriptionPayment).values(expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    r2 = resume(client, w.c1, sid, "resume-0002")
    assert r2.json()["provider_order_id"] != co["provider_order_id"] and len(w.rzp.orders) == orders_before + 1
    assert resume(client, w.c1, sid, "resume-0002").json()["provider_order_id"] == r2.json()["provider_order_id"]   # same key: same attempt
    assert resume(client, w.c2, sid, "resume-0003").status_code == 404                          # not their membership


def test_resume_after_paying_applies_the_payment_instead_of_charging_again(client, subs, db):
    w = subs
    co = enroll(client, w)
    sid = co["subscription"]["id"]
    w.rzp.pay(co["provider_order_id"])          # the customer paid; the app died before verify, no webhook yet
    db.execute(update(SubscriptionPayment).values(expires_at=utcnow() - timedelta(minutes=1)))   # and the attempt has since expired
    db.commit()
    orders_before = len(w.rzp.orders)
    r = resume(client, w.c1, sid, "resume-0001")
    assert r.status_code == 200 and r.json()["payment_status"] == "captured" and r.json()["subscription"]["status"] == "active"
    assert len(w.rzp.orders) == orders_before                                                   # no new provider order
    assert db.scalar(text("SELECT count(*) FROM subscription_payments WHERE subscription_id = :i"), {"i": sid}) == 1
    again = resume(client, w.c1, sid, "resume-0002")                                            # nothing left to pay
    assert again.json()["payment_status"] == "captured" and len(w.rzp.orders) == orders_before


def test_resume_refuses_when_the_provider_cannot_be_checked(client, subs, db, monkeypatch):
    w = subs
    co = enroll(client, w)
    from app.services.payment_provider import ProviderError
    monkeypatch.setattr(type(w.rzp.provider()), "order_payments", lambda self, oid: (_ for _ in ()).throw(ProviderError("SERVER_ERROR", "down")))
    from app.services import payment_provider
    payment_provider.set_provider(w.rzp.provider())
    r = resume(client, w.c1, co["subscription"]["id"], "resume-0001")
    assert r.status_code == 503
    assert db.scalar(text("SELECT count(*) FROM subscription_payments")) == 1


def test_concurrent_resumes_create_at_most_one_new_attempt(client, subs, db):
    w = subs
    co = enroll(client, w)
    sid = co["subscription"]["id"]
    db.execute(update(SubscriptionPayment).values(expires_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    orders_before = len(w.rzp.orders)
    barrier = threading.Barrier(8)

    def go(i):
        barrier.wait()
        with TestClient(app) as c:
            return c.post(f"{API}/customer/subscriptions/{sid}/payments/resume", headers=H(w.c1, f"resume-c{i:04d}"))
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(go, range(8)))
    ok = [r for r in results if r.status_code == 200]
    assert ok and all(r.status_code in (200, 429) for r in results)
    assert len({r.json()["provider_order_id"] for r in ok}) == 1                                 # everyone got the same attempt
    assert len(w.rzp.orders) == orders_before + 1
    live = db.scalar(text("SELECT count(*) FROM subscription_payments WHERE subscription_id = :i AND status = 'CREATED'"), {"i": sid})
    assert live == 1


def test_staff_cannot_use_customer_care_routes_and_customers_cannot_use_staff_support(client, shop):
    w = shop
    assert client.get(f"{API}/customer/notifications", headers=w.h(w.super)).status_code == 401
    assert client.get(f"{API}/support/tickets", headers=H(w.c1)).status_code == 401
    assert Role.BRANCH_ADMIN and client.get(f"{API}/support/tickets", headers=w.h(w.pm)).status_code == 403
