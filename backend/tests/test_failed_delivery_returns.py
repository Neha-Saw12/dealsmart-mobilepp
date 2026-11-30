"""Failed home delivery: redelivery or final return to the branch. Driver handover, staff inspection (sellable restocked
exactly once, damaged / missing recorded, never restocked), order closed as undeliverable, refunds through the existing
workflows (online provider refund, recorded cash only; uncollected cash on delivery never refunded), concurrency,
idempotency, permissions and tenant isolation, and the customer / driver views. Real PostgreSQL."""
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.permissions import Role
from app.main import app
from app.models import InventoryBalance, Order
from tests.fake_razorpay import FakeRazorpay

from .test_commerce import API, H, address, place, reset_auth_limiter, shop  # noqa: F401
from .test_customer_delivery import POD, act, assign, dl, driver_profile, order  # noqa: F401
from .test_payments import drain, rzp, send_webhook, start, verify  # noqa: F401
from .test_transfers import env  # noqa: F401


def failed(client, w, oid, driver=None):
    """Assign, hand over, start, fail: the order is on hold with the goods in the driver's van."""
    driver = driver or w.d1
    did = assign(client, w, oid, driver).json()["id"]
    act(client, w, did, "pickup", user=driver)
    act(client, w, did, "start", user=driver)
    r = act(client, w, did, "fail", user=driver, reason="customer_unavailable", note="Nobody home, phone off")
    assert r.status_code == 200 and r.json()["order_status"] == "exception", r.text
    return did


def decide(client, w, oid, decision, user=None, key=None):
    return client.post(f"{API}/orders/{oid}/delivery/decision", headers=w.h(user or w.br_admin, key),
                       json={"decision": decision, "note": "Customer asked to cancel" if decision == "return" else "Try again tomorrow"})


def driver_return(client, w, did, user=None, key="ret-key-0001"):
    return client.post(f"{API}/driver/deliveries/{did}/return", headers=w.h(user or w.d1, key))


def inspect(client, w, oid, lines, user=None, key="insp-key-0001"):
    return client.post(f"{API}/orders/{oid}/delivery/return/inspect", headers=w.h(user or w.br_admin, key), json={"lines": lines, "note": "Counted"})


def on_hand(db, w, sku):
    db.expire_all()
    return db.scalar(select(InventoryBalance.on_hand).where(InventoryBalance.location_id == w.hyd_branch.id, InventoryBalance.sku_id == sku))


def restock_moves(db, oid_return):
    return db.scalar(text("SELECT count(*) FROM inventory_movements WHERE type = 'RETURN_RESTOCK' AND reference_type = 'failed_delivery_return' "
                          f"AND reference_id = '{oid_return}'"))


def test_redelivery_resolves_the_hold_and_a_new_attempt_delivers(client, dl):
    w = dl
    oid = w.order["id"]
    failed(client, w, oid)
    assert decide(client, w, oid, "redeliver", user=w.pm).status_code == 403
    r = decide(client, w, oid, "redeliver", key="dec-key-0001")
    assert r.status_code == 200 and r.json() is None
    assert decide(client, w, oid, "redeliver", key="dec-key-0001").status_code == 200        # replay
    assert decide(client, w, oid, "return").status_code == 409                               # the order is no longer on hold
    assert client.get(f"{API}/orders/{oid}", headers=w.h(w.br_admin)).json()["status"] == "out_for_delivery"
    d2 = assign(client, w, oid, w.d2).json()["id"]
    act(client, w, d2, "pickup", user=w.d2)
    act(client, w, d2, "start", user=w.d2)
    assert act(client, w, d2, "deliver", user=w.d2, **{**POD, "cod_collected_amount": w.order["grand_total"]}).json()["order_status"] == "delivered"


def test_final_return_restocks_sellable_once_records_damage_and_never_refunds_uncollected_cod(client, fin, db):
    w = fin
    oid = w.order["id"]
    did = failed(client, w, oid)
    before = on_hand(db, w, w.s1)                                                    # after dispatch: the 2 units already left
    # the driver still holds the goods: the failed attempt stays in their active list, awaiting the store's decision
    [mine] = client.get(f"{API}/driver/deliveries", headers=w.h(w.d1)).json()
    assert (mine["id"], mine["awaiting_decision"], mine["return_status"]) == (did, True, None)
    assert driver_return(client, w, did).status_code == 404                          # no return decided yet
    r = decide(client, w, oid, "return", key="dec-key-0002")
    assert r.status_code == 200 and r.json()["status"] == "awaiting_driver"
    rid = r.json()["id"]
    assert [ln["expected_quantity"] for ln in r.json()["lines"]] == [2]
    assert decide(client, w, oid, "return", key="dec-key-0002").json()["id"] == rid  # replay
    assert decide(client, w, oid, "return", key="dec-key-0003").status_code == 409  # already decided
    # while the return is open: no redelivery through the back door, no new driver
    [exc] = client.get(f"{API}/orders/{oid}/exceptions", headers=w.h(w.br_admin)).json()
    assert client.post(f"{API}/orders/exceptions/{exc['id']}/resolve", headers=w.h(w.br_admin), json={"resolution": "sneaky"}).status_code == 409
    assert assign(client, w, oid, w.d2).status_code == 409
    assert "Bring an order back to the store" in [n["title"] for n in client.get(f"{API}/notifications", headers=w.h(w.d1)).json()]
    [mine] = client.get(f"{API}/driver/deliveries", headers=w.h(w.d1)).json()
    assert (mine["awaiting_decision"], mine["return_status"]) == (False, "awaiting_driver")
    # inspection waits for the driver's handover; only the holding driver can confirm it, once
    line = r.json()["lines"][0]["order_item_id"]
    assert inspect(client, w, oid, [{"order_item_id": line, "sellable_quantity": 2, "damaged_quantity": 0, "missing_quantity": 0}]).status_code == 409
    assert driver_return(client, w, did, user=w.d2).status_code == 404
    assert driver_return(client, w, did).status_code == 200
    assert driver_return(client, w, did).status_code == 200                           # replay (same key)
    assert driver_return(client, w, did, key="ret-key-0002").status_code == 409       # duplicate confirmation
    assert client.get(f"{API}/driver/deliveries", headers=w.h(w.d1)).json() == []     # handed back: no longer the driver's
    # counts must add up; staff need returns:manage
    bad = [{"order_item_id": line, "sellable_quantity": 2, "damaged_quantity": 1, "missing_quantity": 0}]
    assert inspect(client, w, oid, bad).status_code == 422
    ok = [{"order_item_id": line, "sellable_quantity": 1, "damaged_quantity": 1, "missing_quantity": 0}]
    assert inspect(client, w, oid, ok, user=w.hyd_wm).status_code in (403, 404)
    res = inspect(client, w, oid, ok)
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["status"], body["lines"][0]["restocked_quantity"], body["lines"][0]["damaged_quantity"]) == ("closed", 1, 1)
    assert on_hand(db, w, w.s1) == before + 1                                          # sellable only; the damaged unit stays out
    assert inspect(client, w, oid, ok).json()["id"] == rid                            # replay: no second movement
    assert inspect(client, w, oid, ok, key="insp-key-0002").status_code == 409
    assert restock_moves(db, rid) == 1 and on_hand(db, w, w.s1) == before + 1
    # order closed as undeliverable; the uncollected cash on delivery is cancelled, never refunded
    o = client.get(f"{API}/orders/{oid}", headers=w.h(w.br_admin)).json()
    assert (o["status"], o["payment_status"], o["refund_required"]) == ("cancelled", "cancelled", False)
    assert "Undeliverable" in o["cancel_reason"]
    assert client.post(f"{API}/orders/{oid}/delivery/return/refund", headers=w.h(w.fin), json={}).status_code == 409
    deliveries = client.get(f"{API}/orders/{oid}/deliveries", headers=w.h(w.br_admin)).json()
    assert deliveries[-1]["cod_status"] == "not_applicable"
    assert [e["action"] for e in deliveries[-1]["events"]][-3:] == ["return_decided", "returned_to_branch", "return_inspected"]
    # the customer sees it through the existing APIs
    track = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert (track["status"], track["return_status"]) == ("failed", "no_refund_due")
    assert client.get(f"{API}/customer/orders/{oid}", headers=H(w.c1)).json()["status"] == "cancelled"
    assert client.get(f"{API}/customer/orders/{oid}/history", headers=H(w.c1)).json()[-1]["status"] == "cancelled"
    # history is immutable
    with pytest.raises(Exception):
        db.execute(text("UPDATE customer_delivery_events SET action = 'x' WHERE action = 'return_inspected'"))
    db.rollback()


def test_missing_goods_restock_nothing(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = failed(client, w, oid)
    before = on_hand(db, w, w.s1)
    ret = decide(client, w, oid, "return").json()
    driver_return(client, w, did)
    line = ret["lines"][0]["order_item_id"]
    r = inspect(client, w, oid, [{"order_item_id": line, "sellable_quantity": 0, "damaged_quantity": 0, "missing_quantity": 2}])
    assert r.status_code == 200 and r.json()["lines"][0]["missing_quantity"] == 2
    assert on_hand(db, w, w.s1) == before and restock_moves(db, ret["id"]) == 0


def test_concurrent_inspections_restock_exactly_once(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = failed(client, w, oid)
    before = on_hand(db, w, w.s1)
    ret = decide(client, w, oid, "return").json()
    driver_return(client, w, did)
    line = ret["lines"][0]["order_item_id"]
    lines = [{"order_item_id": line, "sellable_quantity": 2, "damaged_quantity": 0, "missing_quantity": 0}]
    codes, barrier = [], threading.Barrier(3)

    def go(i):
        barrier.wait()
        with TestClient(app) as c:
            codes.append(inspect(c, w, oid, lines, key=f"race-insp-{i:04d}").status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [200, 409, 409]
    assert restock_moves(db, ret["id"]) == 1 and on_hand(db, w, w.s1) == before + 2


def test_concurrent_decisions_open_one_return(client, dl, db):
    w = dl
    oid = w.order["id"]
    failed(client, w, oid)
    codes, barrier = [], threading.Barrier(3)

    def go(i):
        barrier.wait()
        with TestClient(app) as c:
            codes.append(decide(c, w, oid, "return", key=f"race-dec-{i:04d}").status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [200, 409, 409]
    assert db.scalar(text(f"SELECT count(*) FROM failed_delivery_returns WHERE order_id = {oid}")) == 1


@pytest.fixture
def fin(dl, db):
    w = dl
    w.fin = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])            # refunds:initiate
    db.commit()
    return w


def test_cash_recorded_before_the_attempt_is_refunded_in_cash_once(client, fin, db):
    w = fin
    oid = w.order["id"]
    did = assign(client, w, oid, w.d1).json()["id"]
    act(client, w, did, "pickup")
    act(client, w, did, "start")
    # the customer paid at the store while the order was out: nothing is due at the door any more
    assert client.post(f"{API}/orders/{oid}/payment", headers=w.h(w.br_admin), json={"amount": w.order["grand_total"], "reference": "STORE-PAID-1"}).status_code == 200
    act(client, w, did, "fail", reason="refused", note="Customer no longer wants it")
    ret = decide(client, w, oid, "return").json()
    driver_return(client, w, did)
    line = ret["lines"][0]["order_item_id"]
    r = inspect(client, w, oid, [{"order_item_id": line, "sellable_quantity": 2, "damaged_quantity": 0, "missing_quantity": 0}])
    assert (r.json()["status"], r.json()["refund_method"], r.json()["refund_amount_minor"]) == ("refund_pending", "cash_offline",
                                                                                                 int(float(w.order["grand_total"]) * 100))
    url = f"{API}/orders/{oid}/delivery/return/refund"
    assert client.post(url, headers=w.h(w.br_admin), json={"offline_reference": "CB-100"}).status_code == 403    # no refunds:initiate
    assert client.post(url, headers=w.h(w.fin), json={}).status_code == 422                                  # cash needs a reference
    r = client.post(url, headers=w.h(w.fin), json={"offline_reference": "CB-REFUND-1"})
    assert r.status_code == 200 and (r.json()["status"], r.json()["offline_refund_reference"]) == ("refunded", "CB-REFUND-1")
    assert client.post(url, headers=w.h(w.fin), json={"offline_reference": "CB-REFUND-2"}).json()["offline_refund_reference"] == "CB-REFUND-1"
    o = client.get(f"{API}/orders/{oid}", headers=w.h(w.br_admin)).json()
    assert (o["status"], o["payment_status"], o["refund_required"]) == ("cancelled", "paid", False)
    assert client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()["return_status"] == "refunded"


@pytest.fixture
def online(fin, rzp, client):  # noqa: F811
    w = fin
    r = client.put(f"{API}/orders/settings/{w.hyd_branch.id}", headers=w.h(w.super), json={
        "online_orders_enabled": True, "pickup_enabled": True, "delivery_enabled": True, "delivery_fee": "40",
        "serviceable_postal_codes": ["500001"], "prices_include_tax": False, "online_payments_enabled": True})
    assert r.status_code == 200, r.text
    w.rzp = rzp
    return w


def test_online_payment_is_refunded_through_the_provider_and_completes_on_confirmation(client, online, db):
    w = online
    from .test_commerce import fill_cart
    fill_cart(client, w, w.c2, [(w.s1, 2)])
    o = place(client, w.c2, "dl-online-0001", fulfillment_type="delivery", payment_method="online", address_id=address(client, w.c2)).json()
    att = start(client, w.c2, o, "pay-dl-online-1").json()
    assert verify(client, w.c2, o, w.rzp.pay(att["provider_order_id"])).status_code == 200
    for step in ("confirmed", "picking", "packed", "ready_for_dispatch"):
        body = {"to": step, **({"picks": [{"sku_id": w.s1, "quantity": 2}]} if step == "packed" else {})}
        assert client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json=body).status_code == 200
    did = failed(client, w, o["id"])
    assert client.get(f"{API}/orders/{o['id']}/deliveries", headers=w.h(w.br_admin)).json()[-1]["cod_status"] == "not_applicable"
    ret = decide(client, w, o["id"], "return").json()
    driver_return(client, w, did)
    line = ret["lines"][0]["order_item_id"]
    r = inspect(client, w, o["id"], [{"order_item_id": line, "sellable_quantity": 2, "damaged_quantity": 0, "missing_quantity": 0}]).json()
    assert (r["status"], r["refund_method"], r["refund_amount_minor"]) == ("refund_pending", "online_provider", int(float(o["grand_total"]) * 100))
    assert db.get(Order, o["id"]).refund_required is True
    w.rzp.refund_mode = "pending"
    sent = client.post(f"{API}/orders/{o['id']}/delivery/return/refund", headers=w.h(w.fin), json={}).json()
    assert sent["status"] == "refund_pending"                                         # sent, not yet confirmed: never reported early
    assert client.post(f"{API}/orders/{o['id']}/delivery/return/refund", headers=w.h(w.fin), json={}).json()["status"] == "refund_pending"
    assert len(w.rzp.refunds) == 1                                                     # the retry did not refund twice
    prov = w.rzp.set_refund_status(next(iter(w.rzp.refunds)), "processed")
    send_webhook(client, *FakeRazorpay.webhook("refund.processed", refund=prov, event_id="fd_rf_evt_1"))
    drain()
    got = client.get(f"{API}/orders/{o['id']}/delivery/return", headers=w.h(w.br_admin)).json()
    assert got["status"] == "refunded"
    db.expire_all()
    assert db.get(Order, o["id"]).payment_status.value == "refunded"
    assert client.get(f"{API}/customer/orders/{o['id']}/delivery", headers=H(w.c2)).json()["return_status"] == "refunded"


def test_isolation_between_organizations_branches_and_drivers(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = failed(client, w, oid)
    assert decide(client, w, oid, "return", user=w.other_super).status_code == 404     # another organization
    assert decide(client, w, oid, "return", user=w.blr_wm).status_code in (403, 404)    # another branch / no permission
    decide(client, w, oid, "return")
    other_driver = w.user(Role.DRIVER, org=w.other_org)
    db.commit()
    assert driver_return(client, w, did, user=other_driver).status_code == 404
    assert driver_return(client, w, did, user=w.br_admin).status_code == 403           # staff are not drivers
    assert client.get(f"{API}/orders/{oid}/delivery/return", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c2)).status_code == 404
    listing = client.get(f"{API}/deliveries/returns", headers=w.h(w.br_admin)).json()
    assert [x["order_id"] for x in listing] == [oid]
    assert client.get(f"{API}/deliveries/returns", headers=w.h(w.other_super)).json() == []
