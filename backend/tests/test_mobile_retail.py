"""Phase 3 mobile retail: mobile-store registration (van stock location), loading / unloading through the single ledger
(no unit sellable by two channels), weight capacity, approved merchandise and expiry-dated lots, van counts with a
second-person write-off, zones / stops / runs with recorded (never estimated) arrival and departure, stop capacity,
customer reservations picked up and billed through the Store POS (e-receipt, support), missed stops, reassignment, GPS
positions, offline replay, insights from real data only, and tenant / branch isolation. Real PostgreSQL."""
import threading
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app.core.permissions import Role
from app.main import app
from app.models import DriverProfile, InventoryBalance, Location, Product, Vehicle, VehicleType
from app.models.mobile import VehicleStockLot

from .test_commerce import API, H, address, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_store_pos import cash, open_s, pos, sell  # noqa: F401
from .test_transfers import env  # noqa: F401

IST = ZoneInfo("Asia/Kolkata")
TOMORROW = datetime.now(IST).date() + timedelta(days=1)


def at(h, m=0, d=TOMORROW):
    return datetime.combine(d, time(h, m), IST).isoformat()


def vehicle(db, w, reg="TS09MS0001", max_kg="500", vtype=VehicleType.VAN, insurance=None):
    v = Vehicle(org_id=w.org.id, registration_number=reg, vehicle_type=vtype, make_model="Tata Ace", max_load_kg=Decimal(max_kg),
                insurance_expiry=insurance or date(2030, 1, 1), fitness_expiry=date(2030, 1, 1), home_location_id=w.hyd_branch.id)
    db.add(v)
    db.commit()
    return v


def driver(db, w, code="MS-DRV-1", licence=date(2030, 1, 1), types=("van",)):
    u = w.user(Role.DRIVER, locations=[w.hyd_branch])
    db.add(DriverProfile(org_id=w.org.id, user_id=u.id, driver_code=code, license_number=f"LIC-{code}", license_expiry=licence,
                         authorized_vehicle_types=list(types)))
    db.commit()
    return u


@pytest.fixture
def van(pos, client, db):  # noqa: F811
    """A registered mobile store MS-VAN1 (500 kg van) based at HYD-BR1, with POS enabled at the van, a van register, a
    van cashier, a zone (PIN 500001) with two stops, and a driver."""
    w = pos
    w.hyd_branch.latitude, w.hyd_branch.longitude = Decimal("17.385000"), Decimal("78.486700")
    w.v = vehicle(db, w)
    w.drv = driver(db, w)
    r = client.post(f"{API}/mobile/stores", headers=w.h(w.hyd_admin), json={"vehicle_id": w.v.id, "code": "VAN1", "name": "Groceries on Wheels 1",
                                                                          "base_location_id": w.hyd_branch.id, "classification": "grocery"})
    assert r.status_code == 201, r.text
    w.store = r.json()
    w.van_loc = db.get(Location, w.store["location_id"])
    w.van_cashier = w.user(Role.CASHIER, locations=[w.van_loc])
    db.commit()
    assert client.put(f"{API}/pos/settings/{w.van_loc.id}", headers=w.h(w.hyd_admin), json={"enabled": True, "prices_include_tax": False}).status_code == 200
    w.van_reg = client.post(f"{API}/pos/registers", headers=w.h(w.hyd_admin), json={"location_id": w.van_loc.id, "code": "VAN1-T", "name": "Van till"}).json()["id"]
    z = client.post(f"{API}/mobile/zones", headers=w.h(w.hyd_admin), json={"code": "HYD-JH", "name": "Jubilee Hills", "city": "Hyderabad",
                                                                         "postal_codes": ["500001", "500033"], "base_location_id": w.hyd_branch.id})
    assert z.status_code == 201, z.text
    w.zone = z.json()["id"]
    w.stop1 = stop(client, w, "Lake View Apartments", lat="17.430000", lng="78.410000", cap=1)
    w.stop2 = stop(client, w, "Hill Ridge Community", lat="17.440000", lng="78.400000")
    return w


def stop(client, w, name, lat=None, lng=None, cap=30, pin="500001"):
    r = client.post(f"{API}/mobile/stops", headers=w.h(w.hyd_admin), json={"zone_id": w.zone, "name": name, "kind": "apartment", "address": f"{name}, Road 1",
                                                                         "postal_code": pin, "lat": lat, "lng": lng, "max_bookings_per_visit": cap})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def load(client, w, lines, key=None, user=None, direction="load", other=None):
    return client.post(f"{API}/mobile/loads", headers=w.h(user or w.br_admin, key or f"load-{uuid.uuid4()}"), json={
        "store_id": w.store["id"], "direction": direction, "other_location_id": other or w.hyd_branch.id, "lines": lines})


def complete(client, w, load_id, lines, user=None):
    return client.post(f"{API}/mobile/loads/{load_id}/complete", headers=w.h(user or w.hyd_admin), json={"lines": lines})


def loaded(client, w, qty=6, sku=None):
    sku = sku or w.s1
    ld = load(client, w, [{"sku_id": sku, "quantity": qty}]).json()
    assert complete(client, w, ld["id"], [{"sku_id": sku, "received_quantity": qty}]).status_code == 200
    return ld


def bal(db, loc, sku):
    db.expire_all()
    b = db.scalar(select(InventoryBalance).where(InventoryBalance.location_id == loc, InventoryBalance.sku_id == sku))
    return (b.on_hand, b.reserved) if b else (0, 0)


def run(client, w, stops=None, user=None, drv=None, d=TOMORROW, store=None):
    stops = stops or [{"stop_id": w.stop1, "window_start": at(10, d=d), "window_end": at(11, d=d)},
                      {"stop_id": w.stop2, "window_start": at(11, 30, d=d), "window_end": at(12, 30, d=d)}]
    return client.post(f"{API}/mobile/runs", headers=w.h(user or w.hyd_admin), json={"store_id": store or w.store["id"], "run_date": d.isoformat(),
                                                                                  "driver_user_id": (drv or w.drv).id, "crew_user_ids": [w.van_cashier.id],
                                                                                  "stops": stops})


def act(client, w, run_id, action, key=None, user=None, **body):
    return client.post(f"{API}/driver/mobile-runs/{run_id}/{action}", headers=w.h(user or w.drv, key or f"{action}-{uuid.uuid4()}"), json=body)


def reserve(client, c, rs_id, items, key=None):
    return client.post(f"{API}/customer/mobile/reservations", headers=H(c, key or f"res-{uuid.uuid4()}"), json={"run_stop_id": rs_id, "items": items})


# --- stores and loading -----------------------------------------------------------------------------------------------

def test_registration_loading_capacity_and_single_ledger(client, van, db):
    w = van
    assert client.post(f"{API}/mobile/stores", headers=w.h(w.cashier), json={"vehicle_id": w.v.id, "code": "X1", "name": "Nope", "base_location_id": w.hyd_branch.id,
                                                                            "classification": "grocery"}).status_code == 403
    assert client.post(f"{API}/mobile/stores", headers=w.h(w.hyd_admin), json={"vehicle_id": w.v.id, "code": "VAN2", "name": "Dup", "base_location_id": w.hyd_branch.id,
                                                                             "classification": "grocery"}).status_code == 409
    assert w.van_loc.type.value == "vehicle" and w.van_loc.capacity_total == Decimal("500.000")
    # the van is not a transfer destination and does not take direct receipts: its stock moves only through loads
    assert client.post(f"{API}/transfers", headers=w.h(w.super), json={"source_location_id": w.hyd_branch.id, "destination_location_id": w.van_loc.id,
                                                                      "items": [{"sku_id": w.s1, "quantity": 1}]}).status_code == 422
    assert client.post(f"{API}/inventory/receipts", headers=w.h(w.super, "van-receipt-01"), json={"location_id": w.van_loc.id, "sku_id": w.s1,
                                                                                                 "quantity": 5}).status_code == 422
    # prepare: the branch units are reserved (not sellable online or at the branch till); replay returns the same load
    r = load(client, w, [{"sku_id": w.s1, "quantity": 5}], key="load-key-0001")
    assert r.status_code == 201, r.text
    ld = r.json()
    assert ld["load_check"]["adding_known_kg"] == "10.0000" and bal(db, w.hyd_branch.id, w.s1) == (10, 5)
    assert load(client, w, [{"sku_id": w.s1, "quantity": 5}], key="load-key-0001").json()["id"] == ld["id"]
    sid = open_s(client, w, w.cashier, w.r1)
    assert sell(client, w, w.cashier, sid, [{"sku_id": w.s1, "quantity": 6}], [cash("630.00")]).status_code == 409   # only 5 left at the branch
    # the person who prepared cannot confirm; 4 of 5 arrive: 4 leave the branch, the 5th stays there, the van gets 4
    assert complete(client, w, ld["id"], [{"sku_id": w.s1, "received_quantity": 4}], user=w.br_admin).status_code == 403
    r = complete(client, w, ld["id"], [{"sku_id": w.s1, "received_quantity": 4}])
    assert r.status_code == 200 and r.json()["status"] == "completed"
    assert bal(db, w.hyd_branch.id, w.s1) == (6, 0) and bal(db, w.van_loc.id, w.s1) == (4, 0)
    assert complete(client, w, ld["id"], [{"sku_id": w.s1, "received_quantity": 4}]).status_code == 200                 # retried
    assert db.scalar(text("SELECT count(*) FROM inventory_movements WHERE reference_type = 'vehicle_load'")) == 3      # reserve, out, in
    # registered load: 4 x 2 kg on board + 250 x 2 kg would exceed 500 kg
    over = load(client, w, [{"sku_id": w.s2, "quantity": 250}])
    assert over.status_code == 409 and "registered load" in over.json()["detail"]["message"]
    # approved merchandise only
    other_cat = client.post(f"{API}/categories", headers=w.h(w.super), json={"name": "Electronics", "slug": "electronics"}).json()["id"]
    client.patch(f"{API}/mobile/stores/{w.store['id']}", headers=w.h(w.hyd_admin), json={"approved_category_ids": [other_cat]})
    assert load(client, w, [{"sku_id": w.s2, "quantity": 1}]).status_code == 422
    client.patch(f"{API}/mobile/stores/{w.store['id']}", headers=w.h(w.hyd_admin), json={"approved_category_ids": []})
    # unloading back to the branch: units arriving damaged are written off, never stocked
    ul = load(client, w, [{"sku_id": w.s1, "quantity": 3}], direction="unload").json()
    assert bal(db, w.van_loc.id, w.s1) == (4, 3)
    assert complete(client, w, ul["id"], [{"sku_id": w.s1, "received_quantity": 3, "damaged_quantity": 1}]).status_code == 200
    assert bal(db, w.van_loc.id, w.s1) == (1, 0) and bal(db, w.hyd_branch.id, w.s1) == (8, 0)
    # cancelled preparation releases the reservation
    c = load(client, w, [{"sku_id": w.s2, "quantity": 2}]).json()
    assert client.post(f"{API}/mobile/loads/{c['id']}/cancel", headers=w.h(w.br_admin), json={"reason": "Van broke down"}).json()["status"] == "cancelled"
    assert bal(db, w.hyd_branch.id, w.s2) == (3, 0)


def test_expiry_tracked_goods_lots_and_sales(client, van, db):
    w = van
    db.execute(update(Product).values(track_batches=True))
    db.commit()
    client.patch(f"{API}/mobile/stores/{w.store['id']}", headers=w.h(w.hyd_admin), json={"min_shelf_life_days": 2})
    soon = (datetime.now(IST).date() + timedelta(days=1)).isoformat()
    later = (datetime.now(IST).date() + timedelta(days=10)).isoformat()
    assert load(client, w, [{"sku_id": w.s1, "quantity": 3}]).status_code == 422                                    # expiry date required
    assert load(client, w, [{"sku_id": w.s1, "quantity": 3, "expiry_date": soon}]).status_code == 422               # too little shelf life
    ld = load(client, w, [{"sku_id": w.s1, "quantity": 3, "expiry_date": later}]).json()
    complete(client, w, ld["id"], [{"sku_id": w.s1, "received_quantity": 3}])
    [line] = client.get(f"{API}/mobile/stores/{w.store['id']}/stock", headers=w.h(w.br_admin)).json()
    assert line["lots"] == [{"expiry_date": later, "quantity": 3}] and line["expiry_tracked"]
    # one lot passes its date: those units cannot be sold on the van
    db.execute(update(VehicleStockLot).values(expiry_date=datetime.now(IST).date() - timedelta(days=1)))
    db.commit()
    sid = open_s(client, w, w.van_cashier, w.van_reg)
    r = sell(client, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")])
    assert r.status_code == 409 and "expired" in r.json()["detail"]
    assert [e["expired"] for e in client.get(f"{API}/mobile/stores/{w.store['id']}/expiring", headers=w.h(w.br_admin)).json()] == [True]
    db.execute(update(VehicleStockLot).values(expiry_date=datetime.now(IST).date() + timedelta(days=5)))
    db.commit()
    assert sell(client, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 2}], [cash("210.00")]).status_code == 201
    db.expire_all()
    assert db.scalar(select(VehicleStockLot.quantity)) == 1                                                       # earliest expiry consumed


def test_van_count_writes_off_damaged_and_missing_after_second_person(client, van, db):
    w = van
    loaded(client, w, 6)
    r = client.post(f"{API}/mobile/counts", headers=w.h(w.br_admin), json={"store_id": w.store["id"], "note": "End of day",
                                                                          "lines": [{"sku_id": w.s1, "counted_quantity": 4, "damaged_quantity": 1}]})
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["lines"][0] | {} == {**c["lines"][0], "expected_quantity": 6, "missing_quantity": 1, "surplus_quantity": 0}
    assert bal(db, w.van_loc.id, w.s1) == (6, 0)                                                                   # nothing written off yet
    assert client.post(f"{API}/mobile/counts/{c['id']}/decide", headers=w.h(w.br_admin), json={"approve": True, "note": "ok"}).status_code == 403  # no approval perm
    w2 = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd])
    db.commit()
    r = client.post(f"{API}/mobile/counts/{c['id']}/decide", headers=w.h(w2), json={"approve": True, "note": "Crushed crate; one missing"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert bal(db, w.van_loc.id, w.s1) == (4, 0)
    assert client.post(f"{API}/mobile/counts/{c['id']}/decide", headers=w.h(w2), json={"approve": True, "note": "again"}).status_code == 200
    assert db.scalar(text("SELECT count(*) FROM inventory_movements WHERE type IN ('VEHICLE_DAMAGED', 'VEHICLE_MISSING')")) == 2
    # a count's counter cannot approve it; surpluses are reported only
    c2 = client.post(f"{API}/mobile/counts", headers=w.h(w2), json={"store_id": w.store["id"], "lines": [{"sku_id": w.s1, "counted_quantity": 5}]}).json()
    assert c2["lines"][0]["surplus_quantity"] == 1
    assert client.post(f"{API}/mobile/counts/{c2['id']}/decide", headers=w.h(w2), json={"approve": True, "note": "self"}).status_code == 403


# --- runs, reservations, pickup -------------------------------------------------------------------------------------

def test_visit_reservation_pickup_through_pos_receipt_and_support(client, van, db):
    w = van
    loaded(client, w, 6)
    r = run(client, w)
    assert r.status_code == 201, r.text
    rn = r.json()
    rs1, rs2 = rn["stops"][0]["id"], rn["stops"][1]["id"]
    visits = client.get(f"{API}/shop/DM/mobile/visits", params={"postal_code": "500001"}).json()
    assert [v["run_stop_id"] for v in visits] == [rs1, rs2] and visits[0]["arrived_at"] is None and visits[0]["reservations_open"]
    assert client.get(f"{API}/shop/DM/mobile/visits", params={"postal_code": "999999"}).json() == []
    items = client.get(f"{API}/shop/DM/mobile/visits/{rs1}/items").json()
    assert [(i["sku_id"], i["availability"], i["unit_price"]) for i in items["items"]] == [(w.s1, "available", "105.00")]   # label only, no count
    c1, c2 = customer(client, "res1@example.com"), customer(client, "res2@example.com")
    assert reserve(client, c1, rs1, [{"sku_id": w.s1, "quantity": 7}]).status_code == 409                       # more than the van has
    r = reserve(client, c1, rs1, [{"sku_id": w.s1, "quantity": 2}], key="res-key-0001")
    assert r.status_code == 201, r.text
    res = r.json()
    assert res["status"] == "reserved" and res["estimated_total"] == "210.00" and bal(db, w.van_loc.id, w.s1) == (6, 2)
    assert reserve(client, c1, rs1, [{"sku_id": w.s1, "quantity": 2}], key="res-key-0001").json()["replayed"]
    assert reserve(client, c2, rs1, [{"sku_id": w.s1, "quantity": 1}]).status_code == 409                       # stop capacity 1
    assert not client.get(f"{API}/shop/DM/mobile/visits", params={"postal_code": "500001"}).json()[0]["reservations_open"]
    # the reserved units are not sellable to walk-ins on the van
    sid = open_s(client, w, w.van_cashier, w.van_reg)
    assert sell(client, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 5}], [cash("525.00")]).status_code == 409
    # handover only while the van is at the customer's stop
    pickup = {"reservation_reference": res["reference"]}
    assert sell(client, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 2}], [cash("210.00")], **pickup).status_code == 409
    assert act(client, w, rn["id"], "arrive", run_stop_id=rs1).status_code == 409                               # not started
    assert act(client, w, rn["id"], "start").json()["status"] == "in_progress"
    arr = act(client, w, rn["id"], "arrive", key="arr-key-0001", run_stop_id=rs1, lat="17.430100", lng="78.410200")
    assert arr.status_code == 200 and arr.json()["stops"][0]["arrived_at"] is not None
    assert client.get(f"{API}/shop/DM/mobile/visits", params={"postal_code": "500001"}).json()[0]["status"] == "arrived"
    # the customer takes 1 of the 2 reserved units: billed at the van to the customer, the other unit is released
    q = client.post(f"{API}/pos/quote", headers=w.h(w.van_cashier), json={"session_id": sid, "lines": [{"sku_id": w.s1, "quantity": 1}], **pickup}).json()
    assert q["issues"] == [] and q["grand_total"] == "105.00"
    sale = sell(client, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")], **pickup)
    assert sale.status_code == 201, sale.text
    assert sale.json()["customer_id"] == c1["id"] and bal(db, w.van_loc.id, w.s1) == (5, 0)
    mine = client.get(f"{API}/customer/mobile/reservations", headers=H(c1)).json()[0]
    assert (mine["status"], mine["receipt_number"]) == ("collected", sale.json()["number"])
    assert sell(client, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")], **pickup).status_code == 409   # collected
    # e-receipt and support for that purchase
    [rcpt] = client.get(f"{API}/customer/store-receipts", headers=H(c1)).json()
    detail = client.get(f"{API}/customer/store-receipts/{rcpt['id']}", headers=H(c1)).json()
    assert detail["number"] == rcpt["number"] and detail["cashier"] is None and detail["branch"]["code"] == "MS-VAN1"
    assert client.get(f"{API}/customer/store-receipts/{rcpt['id']}", headers=H(c2)).status_code == 404
    assert db.scalar(text("SELECT count(*) FROM customer_notifications WHERE kind = 'store_receipt'")) == 1
    t = client.post(f"{API}/customer/support/tickets", headers=H(c1, "sup-key-0001"), json={"category": "return_refund", "subject": "Torn pack",
                                                                                           "message": "One pack was torn", "pos_sale_id": rcpt["id"]})
    assert t.status_code in (200, 201), t.text
    assert t.json()["receipt_number"] == rcpt["number"]
    assert client.post(f"{API}/customer/support/tickets", headers=H(c2, "sup-key-0002"), json={"category": "return_refund", "subject": "x x",
                                                                                               "message": "not mine", "pos_sale_id": rcpt["id"]}).status_code == 404
    # stop 2: a reservation not collected before departure expires and its unit is released
    r2 = reserve(client, c2, rs2, [{"sku_id": w.s1, "quantity": 1}]).json()
    assert act(client, w, rn["id"], "arrive", run_stop_id=rs2).status_code == 409                               # still at stop 1
    act(client, w, rn["id"], "depart", run_stop_id=rs1)
    act(client, w, rn["id"], "arrive", run_stop_id=rs2)
    act(client, w, rn["id"], "depart", run_stop_id=rs2)
    assert client.get(f"{API}/customer/mobile/reservations", headers=H(c2)).json()[0]["status"] == "expired" and bal(db, w.van_loc.id, w.s1) == (5, 0)
    assert r2["status"] == "reserved"
    done = act(client, w, rn["id"], "complete").json()
    assert done["status"] == "completed" and [s["status"] for s in done["stops"]] == ["departed", "departed"]


def test_missed_stop_cancellation_reassignment_and_moves(client, van, db):
    w = van
    loaded(client, w, 6)
    rn = run(client, w).json()
    rs1, rs2 = rn["stops"][0]["id"], rn["stops"][1]["id"]
    c1 = customer(client, "miss@example.com")
    reserve(client, c1, rs2, [{"sku_id": w.s1, "quantity": 3}])
    act(client, w, rn["id"], "start")
    assert act(client, w, rn["id"], "missed", run_stop_id=rs1).status_code == 422                               # reason needed
    assert act(client, w, rn["id"], "missed", run_stop_id=rs1, reason="Gate closed, no access").json()["stops"][0]["status"] == "missed"
    # complete without visiting stop 2: it is missed, the reservation released and the customer told
    done = act(client, w, rn["id"], "complete").json()
    assert [s["status"] for s in done["stops"]] == ["missed", "missed"]
    assert client.get(f"{API}/customer/mobile/reservations", headers=H(c1)).json()[0]["status"] == "missed" and bal(db, w.van_loc.id, w.s1) == (6, 0)
    assert db.scalar(text("SELECT count(*) FROM customer_notifications WHERE kind = 'mobile_reservation'")) == 1
    # a second store; a planned run on each; moving a stop with its reservation re-reserves on the other van, all or nothing
    v2 = vehicle(db, w, reg="TS09MS0002")
    s2 = client.post(f"{API}/mobile/stores", headers=w.h(w.hyd_admin), json={"vehicle_id": v2.id, "code": "VAN2", "name": "Deals on Wheels 2",
                                                                            "base_location_id": w.hyd_branch.id, "classification": "general"}).json()
    d2 = driver(db, w, code="MS-DRV-2")
    day = TOMORROW + timedelta(days=1)
    a = run(client, w, d=day).json()
    b = run(client, w, d=day, drv=d2, store=s2["id"], stops=[{"stop_id": w.stop2, "window_start": at(15, d=day), "window_end": at(16, d=day)}])
    assert b.status_code == 422                                                                                 # crew not assigned to that van
    w.van_cashier.locations.append(db.get(Location, s2["location_id"]))
    db.commit()
    b = run(client, w, d=day, drv=d2, store=s2["id"], stops=[{"stop_id": w.stop2, "window_start": at(15, d=day), "window_end": at(16, d=day)}]).json()
    assert reserve(client, c1, a["stops"][0]["id"], [{"sku_id": w.s1, "quantity": 2}]).status_code == 201
    mv = {"target_run_id": b["id"], "window_start": at(13, d=day), "window_end": at(14, d=day), "reason": "Van 1 needs service"}
    r = client.post(f"{API}/mobile/run-stops/{a['stops'][0]['id']}/move", headers=w.h(w.hyd_admin), json=mv)
    assert r.status_code == 409 and bal(db, w.van_loc.id, w.s1) == (6, 2)                                       # van 2 has nothing: nothing moved
    w.store2 = s2
    ld = client.post(f"{API}/mobile/loads", headers=w.h(w.br_admin, "load-van2-01"), json={"store_id": s2["id"], "direction": "load",
                                                                                          "other_location_id": w.hyd_branch.id, "lines": [{"sku_id": w.s1, "quantity": 2}]}).json()
    complete(client, w, ld["id"], [{"sku_id": w.s1, "received_quantity": 2}])
    r = client.post(f"{API}/mobile/run-stops/{a['stops'][0]['id']}/move", headers=w.h(w.hyd_admin), json=mv)
    assert r.status_code == 200, r.text
    assert bal(db, w.van_loc.id, w.s1) == (6, 0) and bal(db, s2["location_id"], w.s1) == (2, 2)
    assert client.get(f"{API}/customer/mobile/reservations", headers=H(c1)).json()[0]["store_name"] == "Deals on Wheels 2"
    assert client.get(f"{API}/mobile/runs/{a['id']}", headers=w.h(w.br_admin)).json()["stops"][0]["status"] == "moved"
    # reassigning the driver, and cancelling a planned run (its remaining reservations are released as missed)
    d3 = driver(db, w, code="MS-DRV-3")
    assert client.post(f"{API}/mobile/runs/{a['id']}/reassign", headers=w.h(w.hyd_admin), json={"driver_user_id": d3.id, "reason": "Shift swap"}).json()["driver_user_id"] == d3.id
    assert act(client, w, a["id"], "start").status_code == 404                                                  # the old driver no longer has it
    c2 = customer(client, "cancel@example.com")
    reserve(client, c2, a["stops"][1]["id"], [{"sku_id": w.s1, "quantity": 1}])
    assert client.post(f"{API}/mobile/runs/{a['id']}/cancel", headers=w.h(w.hyd_admin), json={"reason": "Rain"}).json()["status"] == "cancelled"
    assert bal(db, w.van_loc.id, w.s1) == (6, 0)


def test_run_planning_rules(client, van, db):
    w = van
    assert run(client, w, user=w.cashier).status_code == 403
    expired = driver(db, w, code="MS-OLD", licence=TOMORROW - timedelta(days=1))
    assert run(client, w, drv=expired).status_code == 409
    truck_only = driver(db, w, code="MS-HCV", types=("hcv",))
    assert run(client, w, drv=truck_only).status_code == 409
    overlap = [{"stop_id": w.stop1, "window_start": at(10), "window_end": at(12)}, {"stop_id": w.stop2, "window_start": at(11), "window_end": at(13)}]
    assert run(client, w, stops=overlap).status_code == 422
    other_day = [{"stop_id": w.stop1, "window_start": at(10, d=TOMORROW + timedelta(days=1)), "window_end": at(11, d=TOMORROW + timedelta(days=1))}]
    assert run(client, w, stops=other_day).status_code == 422
    assert run(client, w).status_code == 201
    assert run(client, w).status_code == 409                                                                    # same store, same day
    db.execute(update(Vehicle).where(Vehicle.id == w.v.id).values(insurance_expiry=TOMORROW - timedelta(days=1)))
    db.commit()
    assert run(client, w, d=TOMORROW + timedelta(days=2)).status_code == 409


def test_gps_positions_offline_replay_and_append_only_history(client, van, db):
    w = van
    rn = run(client, w).json()
    pts = {"points": [{"event_id": "pt-000001", "lat": "17.400000", "lng": "78.450000", "recorded_at": datetime.now(UTC).isoformat()}]}
    assert client.post(f"{API}/driver/mobile-runs/{rn['id']}/positions", headers=w.h(w.drv), json=pts).status_code == 409   # not in progress
    act(client, w, rn["id"], "start")
    assert client.post(f"{API}/driver/mobile-runs/{rn['id']}/positions", headers=w.h(w.drv), json=pts).json() == {"accepted": 1}
    assert client.post(f"{API}/driver/mobile-runs/{rn['id']}/positions", headers=w.h(w.drv), json=pts).json() == {"accepted": 0}   # re-sent
    # an arrival queued offline is replayed after a lost response: recorded once, at the device time
    then = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
    body = {"run_stop_id": rn["stops"][0]["id"], "recorded_at": then, "lat": "17.430000", "lng": "78.410000"}
    a1 = act(client, w, rn["id"], "arrive", key="offline-arr-0001", **body)
    a2 = act(client, w, rn["id"], "arrive", key="offline-arr-0001", **body)
    assert a1.status_code == a2.status_code == 200 and a1.json()["stops"][0]["arrived_at"] == a2.json()["stops"][0]["arrived_at"]
    assert act(client, w, rn["id"], "depart", key="offline-arr-0001", run_stop_id=rn["stops"][0]["id"]).status_code == 409    # key reused
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert act(client, w, rn["id"], "depart", run_stop_id=rn["stops"][0]["id"], recorded_at=future).status_code == 422
    ev = [e["event"] for e in client.get(f"{API}/mobile/runs/{rn['id']}/events", headers=w.h(w.br_admin)).json()]
    assert ev == ["planned", "start", "position", "arrive"]
    # other drivers, staff tokens and other organizations cannot drive this run
    other = driver(db, w, code="MS-DRV-9")
    assert act(client, w, rn["id"], "depart", user=other, run_stop_id=rn["stops"][0]["id"]).status_code == 404
    assert act(client, w, rn["id"], "depart", user=w.br_admin, run_stop_id=rn["stops"][0]["id"]).status_code == 403
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("UPDATE mobile_run_events SET event = 'tampered'"))
    db.rollback()


def test_concurrent_reservation_and_van_sale_never_double_sell(client, van, db):
    w = van
    loaded(client, w, 2)
    rn = run(client, w, stops=[{"stop_id": w.stop2, "window_start": at(10), "window_end": at(11)}]).json()
    sid = open_s(client, w, w.van_cashier, w.van_reg)
    c = customer(client, "race@example.com")
    codes, barrier = {}, threading.Barrier(2)

    def walk_in():
        barrier.wait()
        with TestClient(app) as tc:
            codes["sale"] = sell(tc, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 2}], [cash("210.00")]).status_code

    def booking():
        barrier.wait()
        with TestClient(app) as tc:
            codes["res"] = reserve(tc, c, rn["stops"][0]["id"], [{"sku_id": w.s1, "quantity": 2}]).status_code
    ts = [threading.Thread(target=walk_in), threading.Thread(target=booking)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes.values()) == [201, 409]
    on_hand, reserved = bal(db, w.van_loc.id, w.s1)
    assert (on_hand, reserved) in ((0, 0), (2, 2))


def test_insights_use_recorded_data_only(client, van, db):
    w = van
    assert client.get(f"{API}/mobile/insights/allocation", headers=w.h(w.hyd_admin), params={"store_id": w.store["id"]}).json()["suggestions"] == []
    loaded(client, w, 6)
    rn = run(client, w).json()
    # an open home-delivery order in the zone's postal code is a consolidation candidate for the visit
    from .test_customer_delivery import order
    oc = customer(client, "consol@example.com")
    o = order(client, w, oc, "consol-key-0001", to="confirmed")
    # straight-line plan from the base branch through both stops
    act(client, w, rn["id"], "start")
    sid = open_s(client, w, w.van_cashier, w.van_reg)
    for rs in rn["stops"]:
        act(client, w, rn["id"], "arrive", run_stop_id=rs["id"], lat=str(17.43 if rs["sequence"] == 1 else 17.44), lng=str(78.41 if rs["sequence"] == 1 else 78.40))
        assert sell(client, w, w.van_cashier, sid, [{"sku_id": w.s1, "quantity": 1}], [cash("105.00")]).status_code == 201
        act(client, w, rn["id"], "depart", run_stop_id=rs["id"])
    act(client, w, rn["id"], "complete")
    a = client.get(f"{API}/mobile/insights/runs/{rn['id']}", headers=w.h(w.hyd_admin)).json()
    assert a["planned_straight_line_km"] > 0 and a["recorded_gps_km"] is not None and a["stops_visited"] == 2
    assert (a["sales_count"], a["sales_total"]) == (2, "210.00")
    assert a["verified_cost_total"] is None and a["cost_per_visited_stop"] is None                             # no verified cost: no figure
    cost = client.post(f"{API}/mobile/runs/{rn['id']}/costs", headers=w.h(w.hyd_admin), json={"kind": "fuel", "amount": "800.00", "reference": "HPCL-INV-77"}).json()
    assert client.post(f"{API}/mobile/costs/{cost['id']}/verify", headers=w.h(w.hyd_admin)).status_code == 403
    assert client.post(f"{API}/mobile/costs/{cost['id']}/verify", headers=w.h(w.br_admin)).json()["verified_by"] == w.br_admin.id
    a = client.get(f"{API}/mobile/insights/runs/{rn['id']}", headers=w.h(w.hyd_admin)).json()
    assert (a["verified_cost_total"], a["cost_per_visited_stop"]) == ("800.00", "400.00")
    sug = client.get(f"{API}/mobile/insights/allocation", headers=w.h(w.hyd_admin), params={"store_id": w.store["id"]}).json()
    assert [(s["sku_id"], s["sold_in_runs"], s["avg_per_run"], s["available_on_van"], s["suggested_load"]) for s in sug["suggestions"]] == [(w.s1, 2, 2.0, 4, 0)]
    util = client.get(f"{API}/mobile/insights/utilization", headers=w.h(w.hyd_admin), params={"store_id": w.store["id"],
                                                                                          "date_from": TOMORROW.isoformat(), "date_to": TOMORROW.isoformat()}).json()
    assert (util["runs_completed"], util["stops_visited"], util["sales_count"]) == (1, 2, 2)
    dem = client.get(f"{API}/mobile/insights/demand", headers=w.h(w.hyd_admin)).json()
    assert {s["stop_name"]: s["visits"] for s in dem["stops"]} == {"Lake View Apartments": 1, "Hill Ridge Community": 1}
    rn2 = run(client, w, d=TOMORROW + timedelta(days=1)).json()
    cons = client.get(f"{API}/mobile/insights/consolidation", headers=w.h(w.hyd_admin), params={"days": 3}).json()
    assert [(x["order_id"], x["run_id"]) for x in cons] == [(o["id"], rn2["id"])]


def test_isolation(client, van, db):
    w = van
    rn = run(client, w).json()
    for u in (w.other_super, w.blr_cashier):
        assert client.get(f"{API}/mobile/runs/{rn['id']}", headers=w.h(u)).status_code in (403, 404)
        assert client.get(f"{API}/mobile/stores/{w.store['id']}/stock", headers=w.h(u)).status_code in (403, 404)
    assert client.get(f"{API}/mobile/stores", headers=w.h(w.other_super)).json() == []
    assert client.post(f"{API}/pos/sessions", headers=w.h(w.blr_cashier), json={"register_id": w.van_reg, "opening_float": "0"}).status_code == 404
    assert client.get(f"{API}/shop/OTHER/mobile/visits").json() == []
    assert client.get(f"{API}/driver/mobile-runs", headers=w.h(w.drv)).json()[0]["id"] == rn["id"]
    assert client.get(f"{API}/driver/mobile-runs", headers=w.h(w.br_admin)).status_code == 403
