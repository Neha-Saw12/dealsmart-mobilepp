"""Customer home delivery by drivers: assignment (eligibility, branch scope, one live attempt, concurrency), driver
handover / departure / delivery with proof and cash on delivery, failure and re-attempt, reassignment and release,
idempotent replays, COD custody and settlement through the existing payment rules, customer tracking (recorded events,
safe live location), ownership and tenant isolation."""
import base64
import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app.core.permissions import Role
from app.main import app
from app.models import CustomerDelivery, DriverLocationEvent, InventoryBalance, Order, OrderStatusEvent
from app.models.common import utcnow

from .test_commerce import API, H, address, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_fleet import FUTURE
from .test_transfers import env  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
POD = {"recipient_name": "Asha (customer)", "photo_base64": base64.b64encode(PNG).decode(), "photo_content_type": "image/png"}


def driver_profile(client, w, user, code):
    r = client.post(f"{API}/drivers", headers=w.h(w.super), json={"user_id": user.id, "driver_code": code, "license_number": f"LIC{code}",
                                                                   "license_expiry": FUTURE, "authorized_vehicle_types": ["lcv"]})
    assert r.status_code == 201, r.text


@pytest.fixture
def dl(shop, client, db):  # noqa: F811
    """Two branch drivers with profiles, a driver of another branch, a COD delivery order packed and ready for dispatch."""
    w = shop
    w.d1 = w.user(Role.DRIVER, locations=[w.hyd_branch])
    w.d2 = w.user(Role.DRIVER, locations=[w.hyd_branch])
    w.far = w.user(Role.DRIVER, locations=[w.blr_wh])
    db.commit()
    for u, code in ((w.d1, "CD-01"), (w.d2, "CD-02"), (w.far, "CD-09")):
        driver_profile(client, w, u, code)
    w.order = order(client, w, w.c1, "dl-order-0001", to="ready_for_dispatch")
    return w


def order(client, w, c, key, method="cash_on_delivery", to="ready_for_dispatch"):
    fill_cart(client, w, c, [(w.s1, 2)])
    o = place(client, c, key, fulfillment_type="delivery", payment_method=method, address_id=address(client, c)).json()
    for step in ("confirmed", "picking", "packed", "ready_for_dispatch"):
        body = {"to": step, **({"picks": [{"sku_id": w.s1, "quantity": 2}]} if step == "packed" else {})}
        r = client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json=body)
        assert r.status_code == 200, r.text
        if step == to:
            break
    return o


def assign(client, w, oid, driver, user=None, key=None):
    return client.post(f"{API}/orders/{oid}/delivery/assign", headers=w.h(user or w.br_admin, key), json={"driver_user_id": driver.id})


def act(client, w, did, action, user=None, key=None, **body):
    return client.post(f"{API}/driver/deliveries/{did}/{action}", headers=w.h(user or w.d1, key or f"{action}-key-{did}-0001"),
                       json=body or None)


def test_assignment_rules_and_driver_view_shows_only_what_is_needed(client, dl, db):
    w = dl
    oid = w.order["id"]
    assert assign(client, w, oid, w.far).status_code == 422                          # not a driver of this branch
    assert assign(client, w, oid, w.hyd_wm).status_code == 404                       # not a driver at all
    assert assign(client, w, oid, w.d1, user=w.pm).status_code == 403                # no orders:fulfill
    r = assign(client, w, oid, w.d1, key="assign-key-0001")
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["status"], d["cod_status"], d["cod_amount"], d["attempt"]) == ("assigned", "due", w.order["grand_total"], 1)
    assert assign(client, w, oid, w.d1, key="assign-key-0001").json()["id"] == d["id"]   # replay
    assert assign(client, w, oid, w.d2).status_code == 409                           # one live driver per order: reassign instead
    # eligible-driver list for the branch excludes the other branch's driver
    names = {x["driver_code"] for x in client.get(f"{API}/deliveries/drivers?location_id={w.hyd_branch.id}", headers=w.h(w.br_admin)).json()}
    assert names == {"CD-01", "CD-02"}
    # the driver sees the delivery with the address and phone needed, nothing else about the customer
    [mine] = client.get(f"{API}/driver/deliveries", headers=w.h(w.d1)).json()
    assert (mine["recipient_phone"], mine["address"]["line1"], mine["cod_amount"]) == ("+91 90000 00000", "1 MG Road", w.order["grand_total"])
    assert "customer_email" not in mine and "customer_id" not in mine
    assert client.get(f"{API}/driver/deliveries", headers=w.h(w.d2)).json() == []
    assert client.get(f"{API}/driver/deliveries/{d['id']}", headers=w.h(w.d2)).status_code == 404
    titles = [n["title"] for n in client.get(f"{API}/notifications", headers=w.h(w.d1)).json()]
    assert "New customer delivery" in titles


def test_concurrent_assignments_create_one_live_delivery(client, dl, db):
    w = dl
    oid, codes, barrier = w.order["id"], [], threading.Barrier(2)

    def go(driver):
        barrier.wait()
        with TestClient(app) as c:
            codes.append(assign(c, w, oid, driver).status_code)
    ts = [threading.Thread(target=go, args=(x,)) for x in (w.d1, w.d2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [200, 409]
    assert db.scalar(select(text("count(*)")).select_from(CustomerDelivery).where(CustomerDelivery.order_id == oid)) == 1


def test_full_delivery_with_cod_moves_the_order_and_stock_once(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = assign(client, w, oid, w.d1).json()["id"]
    before = db.scalar(select(InventoryBalance.on_hand).where(InventoryBalance.location_id == w.hyd_branch.id, InventoryBalance.sku_id == w.s1))
    assert act(client, w, did, "start").status_code == 409                          # pickup first
    r = act(client, w, did, "pickup")
    assert r.status_code == 200 and r.json()["order_status"] == "dispatched"
    assert act(client, w, did, "pickup").json()["status"] == "picked_up"            # replay with the same key
    assert act(client, w, did, "pickup", key="pickup-other-0001").status_code == 409
    db.expire_all()
    after = db.scalar(select(InventoryBalance.on_hand).where(InventoryBalance.location_id == w.hyd_branch.id, InventoryBalance.sku_id == w.s1))
    assert before - after == 2                                                        # stock left the branch exactly once
    assert act(client, w, did, "start").json()["order_status"] == "out_for_delivery"
    # location only while out for delivery; the customer sees the latest fresh fix, never history
    pts = [{"event_id": f"cd-{i}", "lat": round(17.38 + i / 1000, 6), "lng": 78.48, "recorded_at": (utcnow() + timedelta(seconds=i)).isoformat()}
           for i in range(3)]
    loc = client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": pts}).json()
    assert (loc["accepted"], loc["duplicates"]) == (3, 0)
    assert client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": pts}).json()["duplicates"] == 3
    assert client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d2), json={"events": pts}).status_code == 409
    track = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert (track["status"], track["location_status"], track["driver_first_name"]) == ("out_for_delivery", "live", track["driver_first_name"])
    assert track["location"]["lat"] == "17.382000"
    assert client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c2)).status_code == 404       # someone else's order
    # COD must be the exact total; proof needs a photo or signature
    assert act(client, w, did, "deliver", recipient_name="Asha").status_code == 422
    assert act(client, w, did, "deliver", key="deliver-key-short-1", **{**POD, "cod_collected_amount": "1.00"}).status_code == 422
    r = act(client, w, did, "deliver", **{**POD, "cod_collected_amount": w.order["grand_total"]})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["order_status"], r.json()["cod_status"]) == ("delivered", "delivered", "collected")
    o = client.get(f"{API}/orders/{oid}", headers=w.h(w.br_admin)).json()
    assert (o["status"], o["payment_status"]) == ("delivered", "pending")               # cash with the driver, not yet booked
    assert client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()["location"] is None   # no tracking after delivery
    history = [h["status"] for h in client.get(f"{API}/customer/orders/{oid}/history", headers=H(w.c1)).json()]
    assert history[-3:] == ["dispatched", "out_for_delivery", "delivered"]                # the customer's own recorded events
    # custody -> settlement through the existing cash rules (payments:record, exact total)
    [cash] = client.get(f"{API}/deliveries/cod", headers=w.h(w.br_admin)).json()
    assert (cash["delivery_id"], cash["amount"]) == (did, w.order["grand_total"])
    assert client.post(f"{API}/deliveries/{did}/cod/settle", headers=w.h(w.d1), json={"reference": "CASH-0001"}).status_code == 403
    s = client.post(f"{API}/deliveries/{did}/cod/settle", headers=w.h(w.br_admin), json={"reference": "CASH-0001"})
    assert s.status_code == 200 and s.json()["cod_status"] == "settled"
    assert client.post(f"{API}/deliveries/{did}/cod/settle", headers=w.h(w.br_admin), json={"reference": "CASH-0001"}).status_code == 200
    assert client.get(f"{API}/orders/{oid}", headers=w.h(w.br_admin)).json()["payment_status"] == "paid"
    assert client.get(f"{API}/deliveries/cod", headers=w.h(w.br_admin)).json() == []
    # proof for staff of the branch only; the event history is append-only
    assert client.get(f"{API}/deliveries/{did}/proof/photo", headers=w.h(w.br_admin)).content == PNG
    assert client.get(f"{API}/deliveries/{did}/proof/photo", headers=w.h(w.blr_wm)).status_code in (403, 404)
    actions = [e["action"] for e in client.get(f"{API}/orders/{oid}/deliveries", headers=w.h(w.br_admin)).json()[0]["events"]]
    assert actions == ["assigned", "picked_up", "out_for_delivery", "delivered", "cod_settled"]
    with pytest.raises(Exception):
        db.execute(text("UPDATE customer_delivery_events SET action = 'x'"))
    db.rollback()


def test_failed_attempt_puts_the_order_on_hold_then_a_new_attempt_delivers(client, dl, db):
    w = dl
    oid = w.order["id"]
    d1 = assign(client, w, oid, w.d1).json()["id"]
    act(client, w, d1, "pickup")
    act(client, w, d1, "start")
    f = act(client, w, d1, "fail", reason="customer_unavailable", note="Nobody at the door, phone off")
    assert f.status_code == 200 and (f.json()["status"], f.json()["order_status"]) == ("failed", "exception")
    assert act(client, w, d1, "fail", reason="customer_unavailable", note="Nobody at the door, phone off").status_code == 200   # replay
    assert assign(client, w, oid, w.d2).status_code == 409                           # on hold: the branch resolves first
    [exc] = client.get(f"{API}/orders/{oid}/exceptions", headers=w.h(w.br_admin)).json()
    assert exc["kind"] == "delivery_failed"
    assert client.post(f"{API}/orders/exceptions/{exc['id']}/resolve", headers=w.h(w.br_admin), json={"resolution": "Customer called, deliver tomorrow"}).status_code == 200
    d2 = assign(client, w, oid, w.d2).json()
    assert (d2["attempt"], d2["cod_status"]) == (2, "due")
    act(client, w, d2["id"], "pickup", user=w.d2)
    act(client, w, d2["id"], "start", user=w.d2)
    r = act(client, w, d2["id"], "deliver", user=w.d2, **{**POD, "cod_collected_amount": w.order["grand_total"]})
    assert r.status_code == 200 and r.json()["order_status"] == "delivered"
    # stock left the branch once, at the first handover
    n = db.scalar(select(text("count(*)")).select_from(text("inventory_movements")).where(text(f"reference_id = '{oid}' AND type = 'ORDER_FULFILLED'")))
    assert n == 1
    track = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert (track["attempt"], track["status"], track["received_by"]) == (2, "delivered", "Asha (customer)")


def test_reassign_release_and_cancellation_before_pickup(client, dl, db):
    w = dl
    oid = w.order["id"]
    d1 = assign(client, w, oid, w.d1).json()["id"]
    r = client.post(f"{API}/orders/{oid}/delivery/reassign", headers=w.h(w.br_admin), json={"driver_user_id": w.d2.id, "reason": "D1 off sick"})
    assert r.status_code == 200 and r.json()["driver_user_id"] == w.d2.id
    assert act(client, w, d1, "pickup").status_code == 409                          # the old attempt is released
    assert "Customer delivery reassigned" in [n["title"] for n in client.get(f"{API}/notifications", headers=w.h(w.d1)).json()]
    assert client.post(f"{API}/orders/{oid}/delivery/release", headers=w.h(w.br_admin), json={"reason": "Customer asked to wait"}).status_code == 200
    d3 = assign(client, w, oid, w.d1).json()["id"]
    assert client.post(f"{API}/orders/{oid}/cancel", headers=w.h(w.br_admin), json={"reason": "Customer cancelled by phone"}).status_code == 200
    assert db.get(CustomerDelivery, d3).status.value == "released"
    db.expire_all()
    # after pickup, reassignment needs a failed attempt first
    o2 = order(client, w, w.c2, "dl-order-0002")
    d4 = assign(client, w, o2["id"], w.d1).json()["id"]
    act(client, w, d4, "pickup")
    assert client.post(f"{API}/orders/{o2['id']}/delivery/reassign", headers=w.h(w.br_admin),
                       json={"driver_user_id": w.d2.id, "reason": "swap"}).status_code == 409


def test_prepaid_and_pickup_orders_and_early_steps(client, dl, db):
    w = dl
    pre = order(client, w, w.c2, "dl-order-0003", method="cash_on_delivery", to="packed")
    d = assign(client, w, pre["id"], w.d1).json()
    assert act(client, w, d["id"], "pickup").status_code == 409                     # not yet ready for dispatch
    # paid at the store before the door: nothing left to collect
    client.post(f"{API}/orders/{pre['id']}/advance", headers=w.h(w.br_admin), json={"to": "ready_for_dispatch"})
    act(client, w, d["id"], "pickup")
    act(client, w, d["id"], "start")
    assert client.post(f"{API}/orders/{pre['id']}/payment", headers=w.h(w.br_admin), json={"amount": pre["grand_total"], "reference": "PAID-EARLY"}).status_code == 200
    r = act(client, w, d["id"], "deliver", **POD)
    assert r.status_code == 200 and r.json()["cod_status"] == "not_applicable"
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    pick = place(client, w.c1, "dl-pickup-0001").json()
    assert assign(client, w, pick["id"], w.d1).status_code == 409                    # store pickup: not a delivery


def test_tenant_and_role_isolation(client, dl, db):
    w = dl
    did = assign(client, w, w.order["id"], w.d1).json()["id"]
    other = w.user(Role.DRIVER, org=w.other_org)
    db.commit()
    assert client.get(f"{API}/driver/deliveries/{did}", headers=w.h(other)).status_code == 404
    assert act(client, w, did, "pickup", user=other).status_code == 404
    assert assign(client, w, w.order["id"], w.d1, user=w.other_super).status_code == 404
    assert client.get(f"{API}/driver/deliveries", headers=w.h(w.br_admin)).status_code == 403    # staff are not drivers
    assert client.get(f"{API}/deliveries", headers=w.h(w.d1)).status_code == 403                  # drivers are not staff
    assert client.get(f"{API}/deliveries/cod", headers=w.h(w.d1)).status_code == 403
    # a stale location (older than GPS_STALE_SECONDS) is not presented as live
    act(client, w, did, "pickup")
    act(client, w, did, "start")
    db.execute(update(CustomerDelivery).where(CustomerDelivery.id == did).values(out_for_delivery_at=utcnow() - timedelta(hours=1)))
    db.add(DriverLocationEvent(org_id=w.org.id, driver_user_id=w.d1.id, lat=Decimal("17.4"), lng=Decimal("78.4"),
                               recorded_at=utcnow() - timedelta(minutes=30), event_id="old-1"))
    db.commit()
    t = client.get(f"{API}/customer/orders/{w.order['id']}/delivery", headers=H(w.c1)).json()
    assert (t["location_status"], t["location"]) == ("stale", None)
    assert db.scalar(select(OrderStatusEvent.actor_user_id).where(OrderStatusEvent.order_id == w.order["id"], OrderStatusEvent.to_status == "dispatched")) == w.d1.id
    assert db.get(Order, w.order["id"]).status.value == "out_for_delivery"
