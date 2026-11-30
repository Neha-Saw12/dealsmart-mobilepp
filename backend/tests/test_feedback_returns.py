"""Feedback & returns: verified reviews, moderation, order feedback / complaints, return policies and the return workflow.
Real PostgreSQL; online refunds use the deterministic Razorpay stub (no live provider calls)."""
import base64
import io
import threading
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy import select, text, update

from app.core.db import SessionLocal
from app.core.permissions import Role
from app.models import InventoryMovement, ProductReview, Sku
from app.models.common import utcnow
from app.services import media

from .fake_razorpay import FakeRazorpay
from .test_commerce import API, H, address, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_payments import drain, paid_order, pay_shop, rzp, send_webhook  # noqa: F401
from .test_transfers import bal, env  # noqa: F401


@pytest.fixture(autouse=True)
def mem_media(tmp_path):
    media.set_storage(media.LocalMediaStorage(str(tmp_path)))
    yield
    media.set_storage(None)


def png() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 30, 30)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def adv(client, w, o, to, **kw):
    r = client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json={"to": to, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def deliver(client, w, o, picks, cash=None):
    """Runs an order through fulfilment to DELIVERED (pickup: handover; delivery: dispatch + cash on delivery)."""
    adv(client, w, o, "confirmed")
    adv(client, w, o, "picking")
    adv(client, w, o, "packed", picks=[{"sku_id": s, "quantity": q} for s, q in picks])
    adv(client, w, o, "ready_for_dispatch")
    if o["fulfillment_type"] == "delivery":
        adv(client, w, o, "dispatched")
        adv(client, w, o, "out_for_delivery")
    if cash:
        r = client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.br_admin), json={"amount": cash, "reference": "CASH-1"})
        assert r.status_code == 200, r.text
    return adv(client, w, o, "delivered")


def policy(client, w, **body):
    r = client.put(f"{API}/returns/policies", headers=w.h(w.super), json={"returnable": True, "window_days": 7, **body})
    assert r.status_code == 200, r.text
    return r.json()


def product_of(db, sku_id):
    return db.scalar(select(Sku.product_id).where(Sku.id == sku_id))


def ret(client, c, o, items, key="ret-key-0001", **body):
    return client.post(f"{API}/customer/orders/{o['id']}/returns", headers=H(c, key),
                       json={"items": items, "reason": "damaged", **body})


def staff(client, w, rid, path, user=None, **body):
    return client.post(f"{API}/returns/{rid}/{path}", headers=w.h(user or w.br_admin), json=body)


# reviews ------------------------------------------------------------------------------------------------------------------

def test_reviews_verified_purchase_duplicates_edits_reports_and_moderation(client, shop, db, monkeypatch):
    w = shop
    pid = product_of(db, w.s1)
    review = {"product_id": pid, "rating": 4, "title": "Good", "body": "Fresh and well packed"}
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    assert client.post(f"{API}/customer/reviews", headers=H(w.c1), json=review).status_code == 403      # not delivered yet
    deliver(client, w, o, [(w.s1, 1)])
    assert client.post(f"{API}/customer/reviews", headers=H(w.c2), json=review).status_code == 403      # never bought it
    r = client.post(f"{API}/customer/reviews", headers=H(w.c1), json=review)
    assert r.status_code == 201 and r.json()["status"] == "published", r.text
    rid = r.json()["id"]
    assert client.post(f"{API}/customer/reviews", headers=H(w.c1), json=review).status_code == 409      # one per product
    assert client.post(f"{API}/customer/reviews", headers=H(w.c1), json=dict(review, rating=6)).status_code == 422
    pub = client.get(f"{API}/shop/DM/products/{pid}/reviews").json()
    assert (pub["rating_count"], pub["rating_avg"], pub["distribution"]["4"]) == (1, 4.0, 1)
    assert pub["reviews"][0]["author"] == "Asha" and pub["reviews"][0]["report_count"] is None
    prod = client.get(f"{API}/shop/DM/products/{pid}").json()
    assert (prod["rating_count"], float(prod["rating_avg"])) == (1, 4.0)
    # edits: limited count, limited window, only the author
    assert client.patch(f"{API}/customer/reviews/{rid}", headers=H(w.c2), json={"rating": 1}).status_code == 404
    for n in range(3):
        assert client.patch(f"{API}/customer/reviews/{rid}", headers=H(w.c1), json={"rating": 5 - n % 2}).status_code == 200
    assert client.patch(f"{API}/customer/reviews/{rid}", headers=H(w.c1), json={"rating": 3}).status_code == 409
    monkeypatch.setattr("app.core.config.settings.review_max_edits", 10)
    db.execute(update(ProductReview).values(created_at=utcnow() - timedelta(days=31)))
    db.commit()
    assert "30 days" in client.patch(f"{API}/customer/reviews/{rid}", headers=H(w.c1), json={"rating": 3}).json()["detail"]
    # reports: no self-report, one per reporter, threshold hides the review until moderated
    assert client.post(f"{API}/customer/reviews/{rid}/report", headers=H(w.c1), json={"reason": "spam"}).status_code == 422
    reporters = [w.c2, customer(client, "kiran@example.com"), customer(client, "meena@example.com")]
    assert client.post(f"{API}/customer/reviews/{rid}/report", headers=H(w.c2), json={"reason": "spam"}).status_code == 204
    assert client.post(f"{API}/customer/reviews/{rid}/report", headers=H(w.c2), json={"reason": "fake"}).status_code == 409
    for c in reporters[1:]:
        assert client.post(f"{API}/customer/reviews/{rid}/report", headers=H(c), json={"reason": "offensive"}).status_code == 204
    assert client.get(f"{API}/shop/DM/products/{pid}/reviews").json()["rating_count"] == 0
    # moderation: permission required
    assert client.get(f"{API}/feedback/reviews?reported=true", headers=w.h(w.pm)).status_code == 403
    queue = client.get(f"{API}/feedback/reviews?status=pending", headers=w.h(w.br_admin)).json()
    assert [q["id"] for q in queue] == [rid] and queue[0]["report_count"] == 3
    m = client.post(f"{API}/feedback/reviews/{rid}/moderate", headers=w.h(w.br_admin), json={"action": "approve", "note": "Genuine"})
    assert m.json()["status"] == "published" and m.json()["report_count"] == 0
    resp = client.post(f"{API}/feedback/reviews/{rid}/respond", headers=w.h(w.br_admin), json={"response": "Thank you!"})
    assert resp.json()["admin_response"] == "Thank you!"
    assert client.get(f"{API}/shop/DM/products/{pid}/reviews").json()["reviews"][0]["admin_response"] == "Thank you!"
    assert client.post(f"{API}/feedback/reviews/{rid}/moderate", headers=w.h(w.br_admin), json={"action": "reject"}).json()["status"] == "rejected"
    assert client.get(f"{API}/shop/DM/products/{pid}/reviews").json()["rating_count"] == 0
    assert client.delete(f"{API}/customer/reviews/{rid}", headers=H(w.c1)).json()["status"] == "removed"
    assert client.post(f"{API}/feedback/reviews/{rid}/moderate", headers=w.h(w.br_admin), json={"action": "approve"}).status_code == 409


# order feedback and complaints ----------------------------------------------------------------------------------------------

def test_order_feedback_and_complaint_workflow(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    url = f"{API}/customer/orders/{o['id']}/feedback"
    fb = {"kind": "feedback", "category": "delivery", "rating": 5, "comment": "Quick and friendly"}
    cp = {"kind": "complaint", "category": "staff", "comment": "Nobody answered the phone"}
    assert client.post(url, headers=H(w.c1), json=fb).status_code == 409              # not delivered
    assert client.post(url, headers=H(w.c1), json=cp).status_code == 409              # placed: cancel instead
    assert client.post(url, headers=H(w.c2), json=cp).status_code == 404              # someone else's order
    adv(client, w, o, "confirmed")
    c1 = client.post(url, headers=H(w.c1), json=cp)
    assert c1.status_code == 201 and c1.json()["status"] == "open"
    assert client.post(url, headers=H(w.c1), json=cp).status_code == 409              # one open complaint
    cid = c1.json()["id"]
    h = lambda **b: client.post(f"{API}/feedback/items/{cid}", headers=w.h(w.br_admin), json=b)  # noqa: E731
    assert client.post(f"{API}/feedback/items/{cid}", headers=w.h(w.blr_wm), json={"status": "in_progress"}).status_code in (403, 404)
    assert h(status="closed").status_code == 409                                     # open -> closed is not allowed
    assert h(status="in_progress", response="Looking into it").json()["admin_response"] == "Looking into it"
    done = h(status="resolved")
    assert done.json()["status"] == "resolved" and done.json()["resolved_at"]
    assert client.post(url, headers=H(w.c1), json=cp).status_code == 201             # a new complaint once resolved
    adv(client, w, o, "picking")
    adv(client, w, o, "packed", picks=[{"sku_id": w.s1, "quantity": 1}])
    adv(client, w, o, "ready_for_dispatch")
    adv(client, w, o, "delivered")
    assert client.post(url, headers=H(w.c1), json=dict(fb, rating=None)).status_code == 422   # rating required
    assert client.post(url, headers=H(w.c1), json=fb).status_code == 201
    assert client.post(url, headers=H(w.c1), json=fb).status_code == 409             # once per order
    assert len(client.get(url, headers=H(w.c1)).json()) == 3
    s = client.get(f"{API}/feedback/summary", headers=w.h(w.br_admin)).json()
    assert (s["feedback_count"], s["feedback_rating_avg"], s["complaints"]) == (1, 5.0, {"resolved": 1, "open": 1})


# returns: cash on delivery, partial + full, shipping, restock, permissions --------------------------------------------------

def test_cash_returns_partial_then_full_with_shipping_and_restock(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 3)])
    o = place(client, w.c1, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=address(client, w.c1)).json()
    line = o["items"][0]["id"]
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 1}]).status_code == 409   # not delivered
    deliver(client, w, o, [(w.s1, 3)], cash="43.15")
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 1}]).status_code == 409   # no policy = not returnable
    policy(client, w, refund_shipping="full_return_only")
    el = client.get(f"{API}/customer/orders/{o['id']}/return-eligibility", headers=H(w.c1)).json()
    assert el[0]["eligible"] and el[0]["returnable_quantity"] == 3
    assert client.get(f"{API}/customer/orders/{o['id']}/return-eligibility", headers=H(w.c2)).status_code == 404
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 4}]).status_code == 422
    r1 = ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}], comment="Two packets torn")
    assert r1.status_code == 201, r1.text
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}]).json()["id"] == r1.json()["id"]   # idempotent replay
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}], key="ret-key-0002").status_code == 422  # only 1 left
    rid = r1.json()["id"]
    assert client.get(f"{API}/customer/returns/{rid}", headers=H(w.c2)).status_code == 404
    # authorization and invalid transitions
    assert staff(client, w, rid, "decision", w.pm, approve=True, note="ok").status_code == 403
    assert staff(client, w, rid, "decision", w.blr_wm, approve=True, note="ok").status_code in (403, 404)
    assert staff(client, w, rid, "inspect", items=[]).status_code == 422
    assert staff(client, w, rid, "logistics", step="received").status_code == 409            # not approved yet
    assert staff(client, w, rid, "decision", approve=True, note="Photos confirm damage").json()["status"] == "approved"
    assert staff(client, w, rid, "decision", approve=False, note="changed mind").status_code == 409
    assert client.post(f"{API}/customer/returns/{rid}/cancel", headers=H(w.c1)).status_code == 200
    # a cancelled return frees the quantity again
    r1 = ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}], key="ret-key-0003")
    rid = r1.json()["id"]
    staff(client, w, rid, "decision", approve=True, note="Approved")
    assert staff(client, w, rid, "logistics", step="pickup_scheduled", carrier="Own van", tracking_ref="VAN-7").json()["pickup_tracking_ref"] == "VAN-7"
    assert staff(client, w, rid, "inspect", items=[]).status_code == 422
    staff(client, w, rid, "logistics", step="in_transit")
    staff(client, w, rid, "logistics", step="received")
    item = client.get(f"{API}/returns/{rid}", headers=w.h(w.br_admin)).json()["items"][0]["id"]
    assert staff(client, w, rid, "inspect", items=[{"return_item_id": item, "accepted_quantity": 2, "restock_quantity": 3,
                                                    "condition": "resellable"}]).status_code == 422
    before = bal(client, w, w.hyd_branch.id, w.s1)["on_hand"]
    ins = staff(client, w, rid, "inspect", items=[{"return_item_id": item, "accepted_quantity": 2, "restock_quantity": 1, "condition": "damaged"}]).json()
    assert (ins["status"], ins["items_refund_minor"], ins["shipping_refund_minor"]) == ("inspected", 210, 0)   # partial: no shipping
    assert bal(client, w, w.hyd_branch.id, w.s1)["on_hand"] == before + 1
    mv = db.scalars(select(InventoryMovement).where(InventoryMovement.reference_type == "customer_return")).all()
    assert [(m.type.value, m.on_hand_delta) for m in mv] == [("return_restock", 1)]
    # refunds need refunds:initiate; cash needs a cash-book reference; retries are idempotent
    assert staff(client, w, rid, "refund").status_code == 403                                      # branch admin
    w.fin = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])
    db.commit()
    assert staff(client, w, rid, "refund", w.fin).status_code == 422
    done = staff(client, w, rid, "refund", w.fin, offline_reference="CB-2026-118").json()
    assert (done["status"], done["refund_method"]) == ("refunded", "cash_offline")
    assert staff(client, w, rid, "refund", w.fin, offline_reference="CB-other").json()["offline_refund_reference"] == "CB-2026-118"
    assert bal(client, w, w.hyd_branch.id, w.s1)["on_hand"] == before + 1                         # no second restock
    # the remaining unit completes the order: rounding remainder + delivery fee are refunded
    r2 = ret(client, w.c1, o, [{"order_item_id": line, "quantity": 1}], key="ret-key-0004").json()
    staff(client, w, r2["id"], "decision", approve=True, note="Approved")
    staff(client, w, r2["id"], "logistics", step="received")
    it2 = client.get(f"{API}/returns/{r2['id']}", headers=w.h(w.br_admin)).json()["items"][0]["id"]
    ins2 = staff(client, w, r2["id"], "inspect", items=[{"return_item_id": it2, "accepted_quantity": 1, "restock_quantity": 1, "condition": "resellable"}]).json()
    assert (ins2["items_refund_minor"], ins2["shipping_refund_minor"]) == (105, 4000)
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 1}], key="ret-key-0005").status_code == 409   # nothing left
    # history is append-only
    events = client.get(f"{API}/returns/{rid}", headers=w.h(w.br_admin)).json()["events"]
    assert [e["event"] for e in events] == ["requested", "approved", "pickup_scheduled", "in_transit", "received", "inspected", "refunded"]
    with pytest.raises(Exception):
        db.execute(text("UPDATE return_events SET event = 'x'"))
    db.rollback()
    s = client.get(f"{API}/feedback/summary", headers=w.h(w.br_admin)).json()
    assert s["restocked_units"] == 2 and s["refunded"] == [{"currency": "INR", "method": "cash_offline", "amount_minor": 210, "count": 1}]


def test_return_window_and_non_returnable_categories(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    deliver(client, w, o, [(w.s1, 1)], cash="1.05")
    cat = db.scalar(text("SELECT p.category_id FROM skus s JOIN products p ON p.id = s.product_id WHERE s.id = :s"), {"s": w.s1})
    policy(client, w)
    policy(client, w, category_id=cat, returnable=False)
    el = client.get(f"{API}/customer/orders/{o['id']}/return-eligibility", headers=H(w.c1)).json()[0]
    assert not el["eligible"] and "cannot be returned" in el["reason"]
    policy(client, w, category_id=cat, window_days=0)
    el = client.get(f"{API}/customer/orders/{o['id']}/return-eligibility", headers=H(w.c1)).json()[0]
    assert not el["eligible"] and "window has closed" in el["reason"]
    assert client.put(f"{API}/returns/policies", headers=w.h(w.br_admin), json={"window_days": 5}).status_code == 403
    assert len(client.get(f"{API}/returns/policies", headers=w.h(w.br_admin)).json()) == 2


def test_concurrent_return_requests_never_over_claim(client, shop, db):
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 2)])
    o = place(client, w.c1).json()
    deliver(client, w, o, [(w.s1, 2)], cash="2.10")
    policy(client, w)
    line = o["items"][0]["id"]
    codes = []

    def go(i):
        codes.append(ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}], key=f"ret-conc-{i:04d}").status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes)[0] == 201 and codes.count(201) == 1, codes


# returns: online payment refunds only complete on provider confirmation -------------------------------------------------

def test_online_return_refund_waits_for_provider_confirmation(client, pay_shop, db):
    w = pay_shop
    o = paid_order(client, w)                       # 2 x A1, pickup, 210 paise captured
    deliver(client, w, o, [(w.s1, 2)])
    policy(client, w, requires_images=True)
    line = o["items"][0]["id"]
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}]).status_code == 422          # photos required
    assert ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}], images_base64=["bm90IGFuIGltYWdl"]).status_code == 422
    r = ret(client, w.c1, o, [{"order_item_id": line, "quantity": 2}], images_base64=[png()])
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    det = client.get(f"{API}/returns/{rid}", headers=w.h(w.fin)).json()
    img = client.get(f"{API}/returns/{rid}/images/{det['image_ids'][0]}?thumb=true", headers=w.h(w.fin))
    assert img.status_code == 200 and img.headers["content-type"] == "image/webp"
    assert client.get(f"{API}/returns/{rid}/images/{det['image_ids'][0]}", headers=H(w.c1)).status_code == 401
    staff(client, w, rid, "decision", approve=True, note="Approved")
    staff(client, w, rid, "logistics", step="received")
    staff(client, w, rid, "inspect", items=[{"return_item_id": det["items"][0]["id"], "accepted_quantity": 2, "restock_quantity": 0, "condition": "damaged"}])
    w.rzp.refund_mode = "pending"
    p = staff(client, w, rid, "refund", w.fin).json()
    assert (p["status"], p["refund_status"], p["refund_method"]) == ("refund_pending", "pending", "online_provider")
    assert staff(client, w, rid, "refund", w.fin).json()["refund_request_id"] == p["refund_request_id"]   # no second refund
    assert len(w.rzp.refunds) == 1
    assert client.get(f"{API}/customer/returns/{rid}", headers=H(w.c1)).json()["status"] == "refund_pending"
    prov = next(iter(w.rzp.refunds.values()))
    assert prov["amount"] == 210
    send_webhook(client, *FakeRazorpay.webhook("refund.processed", refund=w.rzp.set_refund_status(prov["id"], "processed"), event_id="rf_ret_1"))
    drain()
    done = client.get(f"{API}/returns/{rid}", headers=w.h(w.fin)).json()
    assert (done["status"], done["refund_status"]) == ("refunded", "processed") and done["refunded_at"]
    assert done["events"][-1]["details"]["source"] == "provider"


def test_online_refund_decline_keeps_return_open(client, pay_shop, db):
    w = pay_shop
    o = paid_order(client, w)
    deliver(client, w, o, [(w.s1, 2)])
    policy(client, w)
    rid = ret(client, w.c1, o, [{"order_item_id": o["items"][0]["id"], "quantity": 1}]).json()["id"]
    staff(client, w, rid, "decision", approve=True, note="Approved")
    staff(client, w, rid, "logistics", step="received")
    item = client.get(f"{API}/returns/{rid}", headers=w.h(w.fin)).json()["items"][0]["id"]
    staff(client, w, rid, "inspect", items=[{"return_item_id": item, "accepted_quantity": 1, "restock_quantity": 1, "condition": "resellable"}])
    w.rzp.refund_mode = "fail"
    bad = staff(client, w, rid, "refund", w.fin)
    assert bad.status_code == 409 and "declined" in bad.text.lower()
    assert client.get(f"{API}/returns/{rid}", headers=w.h(w.fin)).json()["status"] == "inspected"
    with SessionLocal() as s:
        assert s.scalar(text("SELECT count(*) FROM refund_requests")) == 0      # the failed attempt rolled back with the request
