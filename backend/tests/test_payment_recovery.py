"""Interrupted order payments: a new Razorpay order is only created after the attempts it replaces were checked with
the provider (paid-but-unverified money is applied, never charged twice); an unreachable provider stops the retry."""
from datetime import timedelta

from sqlalchemy import text, update

from app.models import PaymentAttempt
from app.models.common import utcnow
from app.services import payment_provider
from app.services.payment_provider import ProviderError

from .test_commerce import API, H, reset_auth_limiter, shop  # noqa: F401
from .test_payments import online_order, pay_shop, rzp, start  # noqa: F401
from .test_transfers import env  # noqa: F401


def _expire_attempts(db):
    """The attempt's own window closed while the order is still reserved (forces a replacement attempt)."""
    db.execute(update(PaymentAttempt).values(expires_at=utcnow() - timedelta(seconds=1)))
    db.commit()


def test_retry_after_paying_applies_the_earlier_payment_instead_of_a_new_charge(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    att = start(client, w.c1, o, "pay-0001").json()
    w.rzp.pay(att["provider_order_id"])                  # money taken; app closed before verify; no webhook yet
    _expire_attempts(db)
    orders_before = len(w.rzp.orders)
    r = start(client, w.c1, o, "pay-0002")
    assert r.status_code == 200 and r.json()["status"] == "captured" and r.json()["provider_order_id"] == att["provider_order_id"]
    assert len(w.rzp.orders) == orders_before                                                  # no second Razorpay order
    pay = client.get(f"{API}/customer/orders/{o['id']}/payment", headers=H(w.c1)).json()
    assert pay["payment_status"] == "paid"
    assert start(client, w.c1, o, "pay-0003").status_code == 409                                # already paid
    assert db.scalar(text("SELECT count(*) FROM payment_attempts WHERE order_id = :o"), {"o": o["id"]}) == 1


def test_retry_after_an_unpaid_expired_attempt_creates_exactly_one_new_order(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    first = start(client, w.c1, o, "pay-0001").json()
    _expire_attempts(db)
    r = start(client, w.c1, o, "pay-0002")
    assert r.status_code == 201 and r.json()["provider_order_id"] != first["provider_order_id"]
    assert start(client, w.c1, o, "pay-0002").json()["provider_order_id"] == r.json()["provider_order_id"]    # idempotent
    statuses = [s for (s,) in db.execute(text("SELECT status FROM payment_attempts WHERE order_id = :o ORDER BY id"), {"o": o["id"]})]
    assert statuses == ["EXPIRED", "CREATED"]


def test_retry_is_refused_while_the_provider_cannot_be_checked(client, pay_shop, db, monkeypatch):
    w = pay_shop
    o = online_order(client, w)
    start(client, w.c1, o, "pay-0001")
    _expire_attempts(db)
    prov = w.rzp.provider()
    monkeypatch.setattr(type(prov), "order_payments", lambda self, oid: (_ for _ in ()).throw(ProviderError("SERVER_ERROR", "down")))
    payment_provider.set_provider(prov)
    r = start(client, w.c1, o, "pay-0002")
    assert r.status_code == 503
    assert db.scalar(text("SELECT count(*) FROM payment_attempts WHERE order_id = :o"), {"o": o["id"]}) == 1
