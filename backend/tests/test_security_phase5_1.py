"""Phase 5.1: redistribution data exposure (F1) and permission-safe transfer destination discovery. Real PostgreSQL."""
import json
from decimal import Decimal

import pytest

from app.core.permissions import Role
from app.models import CapacityUnit, Location, LocationType

from .test_capacity_alerts import env  # noqa: F401  reuse the Phase 4 fixture
from .test_capacity_alerts import receive, run

API = "/api/v1"
SUMMARY_KEYS = {"id", "code", "name", "type", "region_id", "region_name"}
DEST_KEYS = SUMMARY_KEYS | {"transfer_eligible", "in_your_scope"}


@pytest.fixture
def w(env, client, db):  # noqa: F811
    """HYD-WH1 at 85% (425 x 2 kg of 1000 kg); BLR-WH1 1000 kg with a configured demand for SKU A."""
    env.blr_wh.capacity_unit, env.blr_wh.capacity_total = CapacityUnit.KILOGRAMS, Decimal(1000)
    env.hyd_branch = Location(org_id=env.org.id, region_id=env.hyd.id, type=LocationType.BRANCH, code="HYD-BR1",
                              name="HYD Branch", city="Hyderabad")
    env.closed = Location(org_id=env.org.id, region_id=env.blr.id, type=LocationType.BRANCH, code="BLR-OLD",
                          name="Closed branch", city="Bengaluru", is_active=False)
    env.other_wh = Location(org_id=env.other_org.id, region_id=_other_region(db, env).id,
                            type=LocationType.WAREHOUSE, code="OT-WH1", name="Other org godown", city="Pune")
    db.add_all([env.hyd_branch, env.closed, env.other_wh])
    db.commit()
    r = client.put(f"{API}/redistribution/stock-levels", headers=env.h(env.super),
                   json={"location_id": env.blr_wh.id, "sku_id": env.a, "reorder_point": 50, "max_level": 100})
    assert r.status_code == 200
    receive(client, env, 425)
    run()
    return env


def _other_region(db, w):
    from app.models import Region
    reg = Region(org_id=w.other_org.id, code="PNQ", name="Pune", country="IN")
    db.add(reg)
    db.flush()
    return reg


def recs(client, w, user):
    r = client.get(f"{API}/redistribution/recommendations", headers=w.h(user))
    assert r.status_code == 200, r.text
    return r.json()


def _assert_destination_redacted(r):
    assert r["access"]["destination"] == "summary"
    assert r["destination_available_capacity"] is None and r["destination_unit"] is None
    assert r["demand_evidence"] is None and "destination" not in r["capacity_impact"]
    assert set(r["destination"]) == SUMMARY_KEYS
    assert {"destination_available_capacity", "demand_evidence", "capacity_impact.destination"} <= set(
        r["redacted_fields"])
    blob = json.dumps(r)
    for secret in ("stock_position", "reorder_point", "800", "5.20", "0 < 50", "warning threshold\""):
        assert secret not in blob, secret
    assert r["reason"].endswith("BLR-WH1 is below its configured reorder point")


def _assert_source_redacted(r):
    assert r["access"]["source"] == "summary"
    assert r["source_available"] is None and "source" not in r["capacity_impact"]
    assert "source_available" in r["redacted_fields"]
    blob = json.dumps(r)
    assert "85.00" not in blob and "425" not in blob and "79.80" not in blob
    assert r["reason"].startswith("HYD-WH1 is above its capacity warning threshold")


# --- F1: recommendation field access --------------------------------------------------------------------

def test_super_admin_sees_full_detail(client, w):
    [r] = recs(client, w, w.super)
    assert r["access"] == {"source": "full", "destination": "full"} and r["redacted_fields"] == []
    assert (r["basis"], r["source_available"], r["destination_unit"]) == ("configured_demand", 425, "kilograms")
    assert r["demand_evidence"]["reorder_point"] == 50
    assert {"source", "destination"} <= set(r["capacity_impact"]) and "explanation" not in r["capacity_impact"]
    assert "85.00%" in r["reason"] and "(0 < 50)" in r["reason"]
    assert r["source"]["code"] == "HYD-WH1" and r["destination"]["region_name"] == "Bengaluru"


def test_location_staff_only_see_their_side(client, w):
    [src_view] = recs(client, w, w.hyd_wm)   # HYD-WH1 only
    assert src_view["access"] == {"source": "full", "destination": "summary"}
    assert src_view["source_available"] == 425 and "85.00%" in src_view["reason"]
    _assert_destination_redacted(src_view)
    [dst_view] = recs(client, w, w.blr_pm)   # BLR-WH1 only
    assert dst_view["access"] == {"source": "summary", "destination": "full"}
    assert dst_view["demand_evidence"]["stock_position"] == 0
    _assert_source_redacted(dst_view)


def test_regional_boundaries(client, w, db):
    [hyd] = recs(client, w, w.hyd_admin)     # HYD region: source detail only
    assert hyd["access"] == {"source": "full", "destination": "summary"}
    _assert_destination_redacted(hyd)
    [blr] = recs(client, w, w.blr_admin)     # BLR region: destination detail only
    _assert_source_redacted(blr)
    both = w.user(Role.REGIONAL_ADMIN, regions=[w.hyd, w.blr])
    db.commit()
    assert recs(client, w, both)[0]["access"] == {"source": "full", "destination": "full"}


def test_direct_api_requests_cannot_bypass(client, w):
    [r] = recs(client, w, w.super)
    one = client.get(f"{API}/redistribution/recommendations/{r['id']}", headers=w.h(w.hyd_wm))
    assert one.status_code == 200
    _assert_destination_redacted(one.json())
    # other query shapes cannot widen access
    assert client.get(f"{API}/redistribution/recommendations?location_id={w.blr_wh.id}",
                      headers=w.h(w.hyd_wm)).status_code == 404
    for status in ("open", "accepted", "superseded"):
        for x in client.get(f"{API}/redistribution/recommendations?status={status}", headers=w.h(w.hyd_wm)).json():
            assert x["destination_available_capacity"] is None
    # the destination's own endpoints stay closed
    for path in (f"/warehouses/{w.blr_wh.id}/capacity", f"/locations/{w.blr_wh.id}"):
        assert client.get(f"{API}{path}", headers=w.h(w.hyd_wm)).status_code == 404
    assert client.get(f"{API}/inventory/balances?location_id={w.blr_wh.id}", headers=w.h(w.hyd_wm)).status_code == 404
    assert client.get(f"{API}/redistribution/stock-levels?location_id={w.blr_wh.id}",
                      headers=w.h(w.hyd_wm)).status_code == 404
    # the accept response is serialized for the caller too
    acc = client.post(f"{API}/redistribution/recommendations/{r['id']}/create-transfer", headers=w.h(w.hyd_wm),
                      json={})
    assert acc.status_code == 201
    _assert_destination_redacted(acc.json()["recommendation"])


def test_cross_organization_isolation(client, w):
    [r] = recs(client, w, w.super)
    assert recs(client, w, w.other_super) == []
    assert client.get(f"{API}/redistribution/recommendations/{r['id']}", headers=w.h(w.other_super)).status_code == 404
    assert client.post(f"{API}/redistribution/recommendations/{r['id']}/create-transfer", headers=w.h(w.other_super),
                       json={}).status_code == 404
    assert client.get(f"{API}/transfers/destinations?source_location_id={w.hyd_wh.id}",
                      headers=w.h(w.other_super)).status_code == 404
    other = client.get(f"{API}/transfers/destinations?source_location_id={w.other_wh.id}",
                       headers=w.h(w.other_super)).json()
    assert other == []  # its only other location is none: DealsMart locations never appear
    mine = client.get(f"{API}/transfers/destinations?source_location_id={w.hyd_wh.id}", headers=w.h(w.super)).json()
    assert "OT-WH1" not in {d["code"] for d in mine}


# --- safe destination discovery ------------------------------------------------------------------------

def test_destination_discovery_is_minimal_and_scoped(client, w):
    r = client.get(f"{API}/transfers/destinations?source_location_id={w.hyd_wh.id}", headers=w.h(w.pm))
    assert r.status_code == 200, r.text
    rows = r.json()
    assert {d["code"] for d in rows} == {"BLR-WH1", "HYD-BR1"}  # excludes the source, inactive and other-org
    for d in rows:
        assert set(d) == DEST_KEYS and d["transfer_eligible"] is True
    by = {d["code"]: d for d in rows}
    assert by["BLR-WH1"]["in_your_scope"] is False and by["BLR-WH1"]["region_name"] == "Bengaluru"
    assert by["HYD-BR1"]["in_your_scope"] is False  # pm is assigned to HYD-WH1 only
    assert by["HYD-BR1"]["in_your_scope"] is not None
    admin = {d["code"]: d for d in client.get(f"{API}/transfers/destinations?source_location_id={w.hyd_wh.id}",
                                              headers=w.h(w.hyd_admin)).json()}
    assert admin["HYD-BR1"]["in_your_scope"] is True and admin["BLR-WH1"]["in_your_scope"] is False


def test_destination_discovery_rejects_invalid_requests(client, w, db):
    h = w.h(w.pm)
    url = f"{API}/transfers/destinations"
    assert client.get(f"{url}?source_location_id={w.blr_wh.id}", headers=h).status_code == 404  # source not in scope
    assert client.get(f"{url}?source_location_id={w.other_wh.id}", headers=h).status_code == 404  # other org
    assert client.get(f"{url}?source_location_id=999999", headers=h).status_code == 404
    assert client.get(url, headers=h).status_code == 422  # source is required
    driver = w.user(Role.DRIVER, locations=[w.hyd_wh])
    logistics = w.user(Role.LOGISTICS_MANAGER, locations=[w.hyd_wh])  # cannot request transfers
    db.commit()
    for u in (driver, logistics):
        assert client.get(f"{url}?source_location_id={w.hyd_wh.id}", headers=w.h(u)).status_code == 403
    assert client.get(f"{url}?source_location_id={w.hyd_wh.id}").status_code == 401
    w.hyd_wh.is_active = False
    db.commit()
    assert client.get(f"{url}?source_location_id={w.hyd_wh.id}", headers=w.h(w.super)).status_code == 422


def test_invalid_destinations_rejected_on_create(client, w):
    def create(dest):
        return client.post(f"{API}/transfers", headers=w.h(w.pm), json={
            "source_location_id": w.hyd_wh.id, "destination_location_id": dest,
            "items": [{"sku_id": w.a, "quantity": 1}], "submit": True})
    assert create(w.other_wh.id).status_code == 404   # another organization
    assert create(999999).status_code == 404
    assert create(w.closed.id).status_code == 422     # inactive
    assert create(w.hyd_wh.id).status_code == 422     # same as source


def test_discovered_destination_transfer_keeps_approval_and_dispatch_rules(client, w):
    dests = client.get(f"{API}/transfers/destinations?source_location_id={w.hyd_wh.id}", headers=w.h(w.pm)).json()
    blr = next(d for d in dests if d["code"] == "BLR-WH1")
    t = client.post(f"{API}/transfers", headers=w.h(w.pm), json={
        "source_location_id": w.hyd_wh.id, "destination_location_id": blr["id"],
        "items": [{"sku_id": w.a, "quantity": 10}], "submit": True})
    assert t.status_code == 201, t.text
    tid = t.json()["id"]
    # discovering BLR gave the requester no rights over it
    assert client.get(f"{API}/locations/{blr['id']}", headers=w.h(w.pm)).status_code == 404
    assert client.get(f"{API}/warehouses/{blr['id']}/capacity", headers=w.h(w.pm)).status_code == 404
    # approval: no self-approval, approver needs source scope
    assert client.post(f"{API}/transfers/{tid}/approve", headers=w.h(w.pm), json={}).status_code == 403
    assert client.post(f"{API}/transfers/{tid}/approve", headers=w.h(w.blr_admin), json={}).status_code == 403
    assert client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, "disp-sec-000001"),
                       json={}).status_code == 409  # not approved
    ok = client.post(f"{API}/transfers/{tid}/approve", headers=w.h(w.hyd_admin), json={})
    assert ok.status_code == 200 and ok.json()["transfer"]["capacity_status"] == "ok"
    # dispatch: only from ready, only by source-side staff
    assert client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, "disp-sec-000002"),
                       json={}).status_code == 409
    assert client.post(f"{API}/transfers/{tid}/ready", headers=w.h(w.hyd_wm)).status_code == 200
    assert client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.blr_wm, "disp-sec-000003"),
                       json={}).status_code == 403
    assert client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, "disp-sec-000004"),
                       json={}).status_code == 201
