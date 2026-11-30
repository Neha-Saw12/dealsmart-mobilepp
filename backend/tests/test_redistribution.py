"""Phase 4: redistribution recommendations. Real PostgreSQL."""
import threading
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.main import app
from app.models import CapacityUnit, StockTransfer
from app.services import outbox

from .test_capacity_alerts import env  # noqa: F401  reuse the Phase 4 fixture
from .test_capacity_alerts import receive, run

API = "/api/v1"


@pytest.fixture
def w(env, db):  # noqa: F811
    """HYD-WH1 and BLR-WH1 both measured in kg (1000 each)."""
    env.blr_wh.capacity_unit, env.blr_wh.capacity_total = CapacityUnit.KILOGRAMS, Decimal(1000)
    db.commit()
    return env


def recs(client, w, user=None, **params):
    r = client.get(f"{API}/redistribution/recommendations", headers=w.h(user or w.super), params=params)
    assert r.status_code == 200, r.text
    return r.json()


def set_level(client, w, loc, reorder, max_level=None, user=None):
    r = client.put(f"{API}/redistribution/stock-levels", headers=w.h(user or w.super),
                   json={"location_id": loc, "sku_id": w.a, "reorder_point": reorder, "max_level": max_level})
    assert r.status_code == 200, r.text
    run()


def accept(client, w, rec_id, user=None, **body):
    return client.post(f"{API}/redistribution/recommendations/{rec_id}/create-transfer",
                       headers=w.h(user or w.hyd_wm), json=body)


def test_capacity_based_recommendation_generation(client, w):
    receive(client, w, 425)
    [r] = recs(client, w)
    assert (r["source_location_id"], r["destination_location_id"], r["sku_id"]) == (w.hyd_wh.id, w.blr_wh.id, w.a)
    # 850 kg must drop strictly below 800 kg: 26 units x 2 kg = 52 kg
    assert (r["basis"], r["suggested_quantity"], r["source_available"]) == ("capacity_based", 26, 425)
    assert r["demand_evidence"] is None and "capacity-based redistribution (no demand data)" in r["reason"]
    imp = r["capacity_impact"]
    assert Decimal(imp["source"]["projected_pct_after"]) == Decimal("79.80")
    assert Decimal(imp["destination"]["projected_pct_after"]) == Decimal("5.20")
    assert Decimal(r["destination_available_capacity"]) == 800 and r["destination_unit"] == "kilograms"
    # no transfer is created automatically
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(StockTransfer)) == 0


def test_configured_demand_and_excess_stock(client, w):
    receive(client, w, 425)
    [cap_rec] = recs(client, w)
    set_level(client, w, w.blr_wh.id, reorder=50, max_level=100, user=w.blr_wm)
    [r] = recs(client, w)
    assert r["id"] == cap_rec["id"]  # same source/destination/SKU: updated in place, not duplicated
    assert (r["basis"], r["suggested_quantity"]) == ("configured_demand", 26)
    assert r["demand_evidence"] == {"type": "configured_reorder_point", "reorder_point": 50, "max_level": 100,
                                    "stock_position": 0, "deficit": 100,
                                    "position_formula": "available + in_transit + approved inbound"}
    set_level(client, w, w.hyd_wh.id, reorder=0, max_level=300)  # 125 units above max at HYD
    [r] = recs(client, w)
    assert (r["basis"], r["suggested_quantity"]) == ("configured_demand", 100)  # capped by BLR's deficit


def test_excess_without_demand_is_not_pushed(client, w):
    receive(client, w, 200)  # 40%: no capacity pressure
    set_level(client, w, w.hyd_wh.id, reorder=0, max_level=100)
    assert recs(client, w) == []
    set_level(client, w, w.blr_wh.id, reorder=30, max_level=60)
    [r] = recs(client, w)
    assert (r["basis"], r["suggested_quantity"]) == ("configured_demand", 60)
    assert "above its configured max level" in r["reason"]


def test_reserved_and_unavailable_stock_is_excluded(client, w):
    receive(client, w, 425)
    rid = recs(client, w)[0]["id"]
    # reserve almost everything: the open recommendation is now stale and acceptance is refused
    r = client.post(f"{API}/inventory/reservations", headers=w.h(w.hyd_wm, "resv-red-000001"),
                    json={"location_id": w.hyd_wh.id, "sku_id": w.a, "quantity": 420})
    assert r.status_code == 201
    resp = accept(client, w, rid)
    assert resp.status_code == 409 and "available stock" in resp.json()["detail"]["message"]
    run()  # regeneration: only 5 units are available now
    [r] = recs(client, w)
    assert r["suggested_quantity"] == 5 and r["source_available"] == 5
    client.post(f"{API}/inventory/reservations", headers=w.h(w.hyd_wm, "resv-red-000002"),
                json={"location_id": w.hyd_wh.id, "sku_id": w.a, "quantity": 5})
    run()
    assert recs(client, w) == []
    assert recs(client, w, status="superseded")[0]["id"] == rid


def test_insufficient_destination_capacity(client, w):
    receive(client, w, 395, loc=w.blr_wh.id)  # BLR at 790 kg: only < 10 kg of room below its 80% line
    receive(client, w, 425)
    [r] = recs(client, w)
    assert r["suggested_quantity"] == 4  # 4 x 2 kg = 8 kg < 10 kg; 5 would reach exactly 80%
    assert Decimal(r["capacity_impact"]["destination"]["projected_pct_after"]) < 80
    # BLR now 796 kg; the worker has not refreshed the recommendation yet -> acceptance revalidates and refuses
    assert client.post(f"{API}/inventory/receipts", headers=w.h(w.super, "rcv-stale-00001"),
                       json={"location_id": w.blr_wh.id, "sku_id": w.a, "quantity": 3}).status_code == 201
    stale = accept(client, w, r["id"])
    assert stale.status_code == 409 and "Stale recommendation" in stale.json()["detail"]["message"]
    run()  # the destination change cascades to the source: same recommendation, refreshed quantity
    [r2] = recs(client, w)
    assert (r2["id"], r2["suggested_quantity"]) == (r["id"], 1)  # 2 kg < 4 kg of room
    receive(client, w, 2, loc=w.blr_wh.id)  # BLR at 80%: never a destination
    assert recs(client, w) == []


def test_unmeasurable_destination_and_branches_are_skipped(client, w, db):
    w.blr_wh.capacity_unit = CapacityUnit.CUBIC_METERS  # A is measurable in m3, B is not
    w.blr_wh.capacity_total = Decimal(10)
    db.commit()
    receive(client, w, 170, sku=w.b)  # 850 kg of B at HYD; B has no volume -> BLR cannot be checked
    assert recs(client, w) == []


def test_acceptance_creates_transfer_request_once(client, w):
    receive(client, w, 425)
    [r] = recs(client, w)
    token_user = w.hyd_wm

    def go(_):
        with TestClient(app) as c:
            return c.post(f"{API}/redistribution/recommendations/{r['id']}/create-transfer",
                          headers=w.h(token_user), json={}).status_code
    results, threads = [], []
    for i in range(5):
        threads.append(threading.Thread(target=lambda i=i: results.append(go(i))))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(201) == 1 and results.count(409) == 4
    with SessionLocal() as s:
        [t] = s.scalars(select(StockTransfer)).all()
        assert (t.status.value, t.source_location_id, t.destination_location_id, t.requested_by) == (
            "requested", w.hyd_wh.id, w.blr_wh.id, w.hyd_wm.id)
        assert [(i.sku_id, i.requested_quantity) for i in t.items] == [(w.a, 26)]
    rec = client.get(f"{API}/redistribution/recommendations/{r['id']}", headers=w.h(w.hyd_wm)).json()
    assert (rec["status"], rec["transfer_id"], rec["accepted_by"]) == ("accepted", t.id, w.hyd_wm.id)
    again = accept(client, w, r["id"])
    assert again.status_code == 409 and again.json()["detail"]["transfer_id"] == t.id
    bal = client.get(f"{API}/inventory/balances?location_id={w.hyd_wh.id}", headers=w.h(w.super)).json()[0]
    assert (bal["on_hand"], bal["reserved"]) == (425, 0)  # a request reserves nothing until approved


def test_accepted_transfer_keeps_phase3_approval_rules(client, w):
    receive(client, w, 425)
    [r] = recs(client, w)
    assert accept(client, w, r["id"], user=w.hyd_lm).status_code == 403  # no transfers:request
    assert accept(client, w, r["id"], quantity=27).status_code == 422  # never more than suggested
    resp = accept(client, w, r["id"], user=w.hyd_admin, quantity=20)
    assert resp.status_code == 201, resp.text
    tid = resp.json()["transfer"]["id"]
    assert resp.json()["transfer"]["status"] == "requested"
    # requester cannot approve their own transfer; a role without approval rights cannot either
    assert client.post(f"{API}/transfers/{tid}/approve", headers=w.h(w.hyd_admin), json={}).status_code == 403
    assert client.post(f"{API}/transfers/{tid}/approve", headers=w.h(w.hyd_wm), json={}).status_code == 403
    assert client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, "disp-red-000001"),
                       json={}).status_code == 409  # cannot skip approval
    # destination capacity is checked again at approval
    receive(client, w, 490, loc=w.blr_wh.id)  # 980 kg at BLR
    r2 = client.post(f"{API}/transfers/{tid}/approve", headers=w.h(w.super), json={})
    assert r2.status_code == 409 and r2.json()["detail"]["capacity"]["status"] == "insufficient"


def test_recommendation_scope_and_isolation(client, w):
    receive(client, w, 425)
    [r] = recs(client, w)
    assert recs(client, w, user=w.blr_admin)[0]["id"] == r["id"]  # destination side can see it
    assert recs(client, w, user=w.other_super) == []
    assert client.get(f"{API}/redistribution/recommendations/{r['id']}",
                      headers=w.h(w.other_super)).status_code == 404
    assert accept(client, w, r["id"], user=w.other_super).status_code == 404
    hyd2 = client.post(f"{API}/locations", headers=w.h(w.super), json={
        "region_id": w.blr.id, "type": "branch", "code": "BLR-BR9", "name": "x", "city": "y"}).json()
    assert client.put(f"{API}/redistribution/stock-levels", headers=w.h(w.hyd_wm),
                      json={"location_id": hyd2["id"], "sku_id": w.a, "reorder_point": 1}).status_code == 404
    assert client.put(f"{API}/redistribution/stock-levels", headers=w.h(w.super),
                      json={"location_id": hyd2["id"], "sku_id": w.a, "reorder_point": 5,
                            "max_level": 2}).status_code == 422


def test_repeated_evaluations_do_not_duplicate_recommendations(client, w):
    receive(client, w, 425)
    for _ in range(3):
        with SessionLocal() as s:
            outbox.enqueue_capacity(s, w.org.id, w.hyd_wh.id, {"type": "replay"})
            s.commit()
        run()
    assert len(recs(client, w)) == 1
    assert recs(client, w, status="superseded") == []
