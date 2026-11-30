"""Phase 7B.1 regression tests: domain errors outside `_tx`, webhook secret rotation, capture amount guard,
concurrent workers on one financial event. Real PostgreSQL + deterministic Razorpay stub."""
import threading

from sqlalchemy import func, select

from app.models import PaymentEvent, PaymentTransaction
from app.services import payment_provider

from .fake_razorpay import KEY_ID, KEY_SECRET, WEBHOOK_SECRET, FakeRazorpay
from .test_commerce import H, reset_auth_limiter, shop  # noqa: F401
from .test_payments import API, drain, online_order, order, pay_shop, rzp, send_webhook, start, verify  # noqa: F401
from .test_transfers import env  # noqa: F401


def test_out_of_scope_trip_reads_return_404_not_500(client, env):  # noqa: F811
    w = env
    for path in ("milestones", "delivery", "exceptions"):
        r = client.get(f"{API}/trips/999999/{path}", headers=w.h(w.super))
        assert r.status_code == 404 and r.json() == {"detail": "Trip not found"}


def test_webhook_secret_rotation_accepts_previous_secret_only_while_configured(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    p = w.rzp.pay(a["provider_order_id"])
    old_signed = FakeRazorpay.webhook("payment.captured", payment=p, event_id="evt_rot_1", secret="old-rotated-secret")
    assert send_webhook(client, *old_signed).status_code == 400              # unknown secret: rejected
    import httpx
    rotating = payment_provider.RazorpayProvider(KEY_ID, KEY_SECRET, WEBHOOK_SECRET, "https://api.razorpay.test/v1", 5,
                                                 transport=httpx.MockTransport(w.rzp.handle), previous_webhook_secret="old-rotated-secret")
    payment_provider.set_provider(rotating)
    assert send_webhook(client, *old_signed).json() == {"status": "accepted"}   # Razorpay retry signed with the old secret
    assert send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=p, event_id="evt_rot_2", secret="attacker")).status_code == 400
    drain()
    assert order(db, o["id"]).payment_status.value == "paid"


def test_authorized_amount_mismatch_is_never_captured(client, pay_shop, db):
    w = pay_shop
    w.rzp.auto_capture = False
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    wrong = w.rzp.pay(a["provider_order_id"], status="authorized", amount=100)
    assert verify(client, w.c1, o, wrong).status_code == 200
    assert not any(path.endswith("/capture") for _, path in w.rzp.calls)
    assert db.scalar(select(func.count()).select_from(PaymentEvent).where(PaymentEvent.event == "capture_refused")) == 1
    assert order(db, o["id"]).payment_status.value == "authorized"           # never PAID; reconciliation flags it
    right = w.rzp.pay(a["provider_order_id"], status="authorized")
    assert verify(client, w.c1, o, right).json()["payment_status"] == "paid"  # exact amount: captured via the API


def test_two_workers_never_process_one_webhook_twice(client, pay_shop, db):
    w = pay_shop
    o = online_order(client, w)
    a = start(client, w.c1, o).json()
    p = w.rzp.pay(a["provider_order_id"])
    send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=p, event_id="evt_workers"))
    barrier = threading.Barrier(3)

    def worker():
        barrier.wait()
        drain()

    ts = [threading.Thread(target=worker) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert db.scalar(select(func.count()).select_from(PaymentTransaction)) == 1
    assert db.scalar(select(func.count()).select_from(PaymentEvent).where(PaymentEvent.event == "payment_captured")) == 1
    assert order(db, o["id"]).payment_status.value == "paid"
