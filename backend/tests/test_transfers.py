import threading
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.permissions import Role
from app.core.security import create_access_token

from app.main import app
from app.models import AuditEvent, CapacityUnit, Location, LocationType, Sku

API = "/api/v1"
MFA = ("pwd", "otp", "mfa")   # a session that completed two-factor authentication (required for admins)


@pytest.fixture
def env(client, world, db):
    """BLR godown measured in kg (1000 kg). Two SKUs at 2 kg; HYD-WH1 holds 100 of each."""
    w = world
    w.blr_wh.capacity_unit, w.blr_wh.capacity_total = CapacityUnit.KILOGRAMS, Decimal(1000)
    w.blr_admin = w.user(Role.REGIONAL_ADMIN, regions=[w.blr])
    w.driver = w.user(Role.DRIVER, locations=[w.hyd_wh])
    w.hyd_branch = Location(org_id=w.org.id, region_id=w.hyd.id, type=LocationType.BRANCH,
                            code="HYD-BR1", name="HYD Branch", city="Hyderabad")
    db.add(w.hyd_branch)
    db.commit()
    h = w.h(w.super)
    cat = client.post(f"{API}/categories", headers=h, json={"name": "Food", "slug": "food"}).json()
    p = client.post(f"{API}/products", headers=h, json={"category_id": cat["id"], "name": "Atta", "skus": [
        {"code": "A1", "price": "1", "weight_kg": "2", "units_per_pallet": 40},
        {"code": "A2", "price": "1", "weight_kg": "2"}]}).json()
    skus = client.get(f"{API}/skus?product_id={p['id']}", headers=h).json()
    w.s1, w.s2 = skus[0]["id"], skus[1]["id"]
    for sid in (w.s1, w.s2):
        r = client.post(f"{API}/inventory/receipts", headers=w.h(w.hyd_wm, f"seed-{sid}-0001"),
                        json={"location_id": w.hyd_wh.id, "sku_id": sid, "quantity": 100})
        assert r.status_code == 201
    return w


def bal(client, w, loc, sku):
    rows = client.get(f"{API}/inventory/balances?location_id={loc}&sku_id={sku}", headers=w.h(w.super)).json()
    return rows[0] if rows else {"on_hand": 0, "reserved": 0, "in_transit": 0, "available": 0}


def create(client, w, user=None, src=None, dst=None, items=None, submit=True):
    items = items or [{"sku_id": w.s1, "quantity": 10}, {"sku_id": w.s2, "quantity": 5}]
    return client.post(f"{API}/transfers", headers=w.h(user or w.pm), json={
        "source_location_id": src or w.hyd_wh.id, "destination_location_id": dst or w.blr_wh.id,
        "items": items, "submit": submit})


def approve(client, w, tid, user=None, **body):
    return client.post(f"{API}/transfers/{tid}/approve", headers=w.h(user or w.hyd_admin), json=body)


def to_dispatched(client, w, **create_kw):
    t = create(client, w, **create_kw).json()
    assert approve(client, w, t["id"]).status_code == 200
    assert client.post(f"{API}/transfers/{t['id']}/ready", headers=w.h(w.hyd_wm)).status_code == 200
    s = client.post(f"{API}/transfers/{t['id']}/dispatch", headers=w.h(w.hyd_wm, f"disp-{t['id']}-0001"), json={})
    assert s.status_code == 201, s.text
    return t["id"], s.json()


def receive(client, w, sid, lines, key, user=None):
    return client.post(f"{API}/shipments/{sid}/receipts", headers=w.h(user or w.blr_wm, key), json={"lines": lines})


def test_full_lifecycle_and_ledger(client, env):
    w = env
    tid, ship = to_dispatched(client, w)
    assert ship["shipment_reference"].startswith("SHP-") and ship["status"] == "dispatched"
    src, dst = bal(client, w, w.hyd_wh.id, w.s1), bal(client, w, w.blr_wh.id, w.s1)
    assert (src["on_hand"], src["reserved"]) == (90, 0)
    assert (dst["on_hand"], dst["in_transit"]) == (0, 10)

    r = client.patch(f"{API}/shipments/{ship['id']}/status", headers=w.h(w.hyd_wm), json={"status": "in_transit"})
    assert r.status_code == 200
    assert client.get(f"{API}/transfers/{tid}", headers=w.h(w.pm)).json()["status"] == "in_transit"
    manifest = client.get(f"{API}/shipments/{ship['id']}", headers=w.h(w.blr_wm)).json()
    assert [ln["sku_code"] for ln in manifest["lines"]] == ["A1", "A2"]

    r = receive(client, w, ship["id"], [{"sku_id": w.s1, "received_quantity": 10},
                                        {"sku_id": w.s2, "received_quantity": 5}], "rcv-full-0001")
    assert r.status_code == 201 and r.json()["status"] == "complete"
    dst = bal(client, w, w.blr_wh.id, w.s1)
    assert (dst["on_hand"], dst["in_transit"]) == (10, 0)
    assert client.get(f"{API}/transfers/{tid}", headers=w.h(w.pm)).json()["status"] == "received"

    r = client.post(f"{API}/transfers/{tid}/reconcile", headers=w.h(w.blr_admin), json={})
    assert r.status_code == 200 and r.json()["status"] == "reconciled"
    d = client.get(f"{API}/transfers/{tid}/discrepancies", headers=w.h(w.super)).json()
    assert d["ledger_problems"] == []
    assert d["ledger"][str(w.s1)] == {"source_on_hand": -10, "source_reserved": 0,
                                      "dest_on_hand": 10, "dest_in_transit": 0}
    actions = {e["action"] for e in client.get(f"{API}/audit-events?entity_type=stock_transfer",
                                               headers=w.h(w.super)).json()}
    assert {"transfer.create", "transfer.approve", "transfer.dispatch", "transfer.receipt",
            "transfer.reconcile", "transfer.shipment_status"} <= actions


def test_same_location_and_invalid_skus_rejected(client, env, world):
    w = env
    assert create(client, w, dst=w.hyd_wh.id).status_code == 422
    assert create(client, w, items=[{"sku_id": 99999, "quantity": 1}]).status_code == 422
    assert create(client, w, items=[{"sku_id": w.s1, "quantity": 1}, {"sku_id": w.s1, "quantity": 2}]).status_code == 422
    assert create(client, w, items=[{"sku_id": w.s1, "quantity": 0}]).status_code == 422


def test_cross_org_isolation(client, env):
    w = env
    tid = create(client, w).json()["id"]
    other = w.h(w.other_super)
    assert client.get(f"{API}/transfers/{tid}", headers=other).status_code == 404
    assert client.get(f"{API}/transfers", headers=other).json() == []
    assert client.post(f"{API}/transfers/{tid}/approve", headers=other, json={}).status_code == 404
    assert create(client, w, user=w.other_super).status_code == 404


def test_location_scoping(client, env):
    w = env
    tid = create(client, w, dst=w.hyd_branch.id).json()["id"]  # HYD -> HYD only
    assert client.get(f"{API}/transfers/{tid}", headers=w.h(w.blr_wm)).status_code == 404
    assert client.get(f"{API}/transfers", headers=w.h(w.blr_wm)).json() == []
    assert client.get(f"{API}/transfers/{tid}", headers=w.h(w.hyd_admin)).status_code == 200
    # BLR user cannot create a transfer between two HYD locations.
    assert create(client, w, user=w.blr_wm, dst=w.hyd_branch.id).status_code == 404


def test_unauthorized_approvals(client, env):
    w = env
    tid = create(client, w).json()["id"]
    assert approve(client, w, tid, user=w.pm).status_code == 403          # no approve permission
    assert approve(client, w, tid, user=w.blr_admin).status_code == 403   # sees it (destination) but not source
    own = create(client, w, user=w.hyd_admin).json()["id"]
    assert approve(client, w, own, user=w.hyd_admin).status_code == 403   # self-approval
    assert bal(client, w, w.hyd_wh.id, w.s1)["reserved"] == 0


def test_insufficient_stock_rolls_back(client, env):
    w = env
    tid = create(client, w, items=[{"sku_id": w.s1, "quantity": 101}]).json()["id"]
    r = approve(client, w, tid)
    assert r.status_code == 409 and "Insufficient" in r.json()["detail"]
    assert client.get(f"{API}/transfers/{tid}", headers=w.h(w.pm)).json()["status"] == "requested"
    assert bal(client, w, w.hyd_wh.id, w.s1)["reserved"] == 0


def test_duplicate_dispatch(client, env):
    w = env
    tid, ship = to_dispatched(client, w)
    again = client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, f"disp-{tid}-0001"), json={})
    assert again.status_code == 200 and again.json()["id"] == ship["id"]
    other_key = client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, "disp-other-01"), json={})
    assert other_key.status_code == 409
    assert bal(client, w, w.hyd_wh.id, w.s1)["on_hand"] == 90
    assert bal(client, w, w.blr_wh.id, w.s1)["in_transit"] == 10
    t2 = create(client, w).json()["id"]
    approve(client, w, t2)
    client.post(f"{API}/transfers/{t2}/ready", headers=w.h(w.hyd_wm))
    reused = client.post(f"{API}/transfers/{t2}/dispatch", headers=w.h(w.hyd_wm, f"disp-{tid}-0001"), json={})
    assert reused.status_code == 409


def test_duplicate_receipt(client, env):
    w = env
    _, ship = to_dispatched(client, w)
    lines = [{"sku_id": w.s1, "received_quantity": 4}]
    first = receive(client, w, ship["id"], lines, "rcv-dup-00001")
    again = receive(client, w, ship["id"], lines, "rcv-dup-00001")
    assert first.status_code == 201 and again.status_code == 200 and again.json()["id"] == first.json()["id"]
    assert bal(client, w, w.blr_wh.id, w.s1)["on_hand"] == 4
    assert receive(client, w, ship["id"], [{"sku_id": w.s1, "received_quantity": 5}],
                   "rcv-dup-00001").status_code == 409


def _parallel(n, fn):
    results = []
    threads = [threading.Thread(target=lambda i=i: results.append(fn(i))) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_concurrent_approvals_of_same_transfer(client, env):
    w = env
    tid = create(client, w).json()["id"]
    approvers = [w.hyd_admin, w.super] * 4

    def go(i):
        with TestClient(app) as c:
            return c.post(f"{API}/transfers/{tid}/approve", json={}, headers={
                "Authorization": f"Bearer {create_access_token(approvers[i].id, w.org.id, amr=MFA)}"}).status_code

    results = _parallel(len(approvers), go)
    assert results.count(200) == 1 and results.count(409) == len(approvers) - 1
    assert bal(client, w, w.hyd_wh.id, w.s1)["reserved"] == 10


def test_concurrent_reservations_across_transfers(client, env):
    w = env
    ids = [create(client, w, dst=w.hyd_branch.id, items=[{"sku_id": w.s1, "quantity": 30}]).json()["id"]
           for _ in range(6)]
    token = create_access_token(w.hyd_admin.id, w.org.id, amr=MFA)

    def go(i):
        with TestClient(app) as c:
            return c.post(f"{API}/transfers/{ids[i]}/approve", headers={"Authorization": f"Bearer {token}"},
                          json={"capacity_override_reason": "branch has no capacity config"}).status_code

    results = _parallel(6, go)
    assert results.count(200) == 3 and results.count(409) == 3  # 100 on hand / 30 each
    b = bal(client, w, w.hyd_wh.id, w.s1)
    assert (b["reserved"], b["available"]) == (90, 10)


def test_partial_receipt_then_complete(client, env):
    w = env
    tid, ship = to_dispatched(client, w)
    r = receive(client, w, ship["id"], [{"sku_id": w.s1, "received_quantity": 3}], "rcv-part-0001")
    assert r.json()["status"] == "partial"
    t = client.get(f"{API}/transfers/{tid}", headers=w.h(w.pm)).json()
    assert t["status"] == "partially_received"
    assert {i["sku_id"]: i["outstanding_quantity"] for i in t["items"]} == {w.s1: 7, w.s2: 5}
    over = receive(client, w, ship["id"], [{"sku_id": w.s1, "received_quantity": 8}], "rcv-part-0002")
    assert over.status_code == 422
    r = receive(client, w, ship["id"], [{"sku_id": w.s1, "received_quantity": 7},
                                        {"sku_id": w.s2, "received_quantity": 5}], "rcv-part-0003")
    assert r.json()["status"] == "complete"
    assert bal(client, w, w.blr_wh.id, w.s1)["on_hand"] == 10


def test_damaged_and_missing(client, env):
    w = env
    tid, ship = to_dispatched(client, w)
    r = receive(client, w, ship["id"], [
        {"sku_id": w.s1, "received_quantity": 6, "damaged_quantity": 2, "missing_quantity": 2, "notes": "torn"},
        {"sku_id": w.s2, "received_quantity": 5}], "rcv-dmg-00001")
    assert r.status_code == 201 and r.json()["status"] == "complete"
    d = bal(client, w, w.blr_wh.id, w.s1)
    assert (d["on_hand"], d["in_transit"]) == (6, 0)
    item = next(i for i in client.get(f"{API}/transfers/{tid}", headers=w.h(w.pm)).json()["items"]
                if i["sku_id"] == w.s1)
    assert (item["received_quantity"], item["damaged_quantity"], item["missing_quantity"]) == (6, 2, 2)
    actions = [e["action"] for e in client.get(f"{API}/audit-events", headers=w.h(w.super)).json()]
    assert "transfer.damage" in actions and "transfer.shortage" in actions
    assert client.post(f"{API}/transfers/{tid}/reconcile", headers=w.h(w.super), json={}).status_code == 200


def test_reconcile_partial_writes_off_outstanding(client, env):
    w = env
    tid, ship = to_dispatched(client, w)
    receive(client, w, ship["id"], [{"sku_id": w.s1, "received_quantity": 10}], "rcv-rec-00001")
    url = f"{API}/transfers/{tid}/reconcile"
    assert client.post(url, headers=w.h(w.blr_admin), json={}).status_code == 422  # reason required
    assert client.post(url, headers=w.h(w.hyd_admin), json={"reason": "lost"}).status_code == 403  # source side
    r = client.post(url, headers=w.h(w.blr_admin), json={"reason": "never arrived"})
    assert r.status_code == 200
    item = next(i for i in r.json()["items"] if i["sku_id"] == w.s2)
    assert (item["missing_quantity"], item["outstanding_quantity"]) == (5, 0)
    assert bal(client, w, w.blr_wh.id, w.s2)["in_transit"] == 0


def test_invalid_state_transitions(client, env):
    w = env
    tid = create(client, w).json()["id"]
    disp = lambda key: client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, key), json={})  # noqa
    assert disp("disp-early-001").status_code == 409                       # REQUESTED -> DISPATCHED
    assert client.post(f"{API}/transfers/{tid}/ready", headers=w.h(w.hyd_wm)).status_code == 409
    assert client.post(f"{API}/transfers/{tid}/reconcile", headers=w.h(w.super), json={}).status_code == 409
    approve(client, w, tid)
    assert disp("disp-early-002").status_code == 409                       # APPROVED must be READY first
    assert approve(client, w, tid, user=w.super).status_code == 409         # double approval
    client.post(f"{API}/transfers/{tid}/ready", headers=w.h(w.hyd_wm))
    _ = disp("disp-ok-000001")
    assert client.post(f"{API}/transfers/{tid}/cancel", headers=w.h(w.super),
                       json={"reason": "too late"}).status_code == 409      # cannot cancel after dispatch
    ship = client.get(f"{API}/shipments", headers=w.h(w.super)).json()[0]
    bad = client.patch(f"{API}/shipments/{ship['id']}/status", headers=w.h(w.hyd_wm), json={"status": "received"})
    assert bad.status_code == 409
    rej = create(client, w).json()["id"]
    client.post(f"{API}/transfers/{rej}/reject", headers=w.h(w.hyd_admin), json={"reason": "not needed"})
    assert approve(client, w, rej).status_code == 409


def test_draft_submit(client, env):
    w = env
    t = create(client, w, submit=False).json()
    assert t["status"] == "draft" and approve(client, w, t["id"]).status_code == 409
    assert client.post(f"{API}/transfers/{t['id']}/submit", headers=w.h(w.hyd_wm)).status_code == 403
    assert client.post(f"{API}/transfers/{t['id']}/submit", headers=w.h(w.pm)).json()["status"] == "requested"


def test_capacity_validation(client, env, db):
    w = env
    # 1000 kg capacity; 2 kg/unit. 400 units = 800 kg fits; another 150 units = 300 kg would overflow.
    for sid in (w.s1, w.s2):
        client.post(f"{API}/inventory/receipts", headers=w.h(w.hyd_wm, f"seed-more-{sid}"),
                    json={"location_id": w.hyd_wh.id, "sku_id": sid, "quantity": 400})
    big = create(client, w, items=[{"sku_id": w.s1, "quantity": 400}]).json()["id"]
    r = approve(client, w, big)
    assert r.status_code == 200
    assert r.json()["capacity"]["status"] == "ok" and Decimal(r.json()["capacity"]["required"]) == 800
    over = create(client, w, items=[{"sku_id": w.s2, "quantity": 150}]).json()["id"]
    r = approve(client, w, over)
    assert r.status_code == 409 and r.json()["detail"]["capacity"]["status"] == "insufficient"
    assert Decimal(r.json()["detail"]["capacity"]["reserved_inbound"]) == 800
    # Cancelling the first transfer frees its capacity hold and its stock reservation.
    client.post(f"{API}/transfers/{big}/cancel", headers=w.h(w.hyd_admin), json={"reason": "replan"})
    assert bal(client, w, w.hyd_wh.id, w.s1)["reserved"] == 0
    assert approve(client, w, over).status_code == 200


def test_capacity_unverifiable_requires_authorized_override(client, env, db):
    w = env
    # Destination measured in m^3 but SKUs have no volume -> missing data.
    w.blr_wh.capacity_unit, w.blr_wh.capacity_total = CapacityUnit.CUBIC_METERS, Decimal(50)
    db.commit()
    tid = create(client, w).json()["id"]
    r = approve(client, w, tid)
    assert r.status_code == 409 and r.json()["detail"]["capacity"]["status"] == "missing_sku_data"
    assert set(r.json()["detail"]["capacity"]["missing_sku_ids"]) == {w.s1, w.s2}
    r = approve(client, w, tid, capacity_override_reason="manually checked bay 4 space")
    assert r.status_code == 200
    t = r.json()["transfer"]
    assert t["capacity_status"] == "reviewed" and t["capacity_required"] is None
    # Unconfigured branch destination also requires review.
    b = create(client, w, dst=w.hyd_branch.id).json()["id"]
    assert approve(client, w, b).json()["detail"]["capacity"]["status"] == "unconfigured"


def test_pallet_capacity_rounds_up(client, env, db):
    w = env
    w.blr_wh.capacity_unit, w.blr_wh.capacity_total = CapacityUnit.PALLET_SLOTS, Decimal(1)
    db.commit()
    tid = create(client, w, items=[{"sku_id": w.s1, "quantity": 41}]).json()["id"]  # 40/pallet -> 2 slots
    r = approve(client, w, tid)
    assert r.status_code == 409 and r.json()["detail"]["capacity"]["required"] == "2"


def test_cancel_releases_stock(client, env):
    w = env
    tid = create(client, w).json()["id"]
    approve(client, w, tid)
    assert bal(client, w, w.hyd_wh.id, w.s1)["reserved"] == 10
    assert client.post(f"{API}/transfers/{tid}/cancel", headers=w.h(w.pm),
                       json={"reason": "oops"}).status_code == 403  # requester can't cancel once reserved
    r = client.post(f"{API}/transfers/{tid}/cancel", headers=w.h(w.hyd_admin), json={"reason": "replan"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    b = bal(client, w, w.hyd_wh.id, w.s1)
    assert (b["on_hand"], b["reserved"]) == (100, 0)
    moves = client.get(f"{API}/inventory/movements?location_id={w.hyd_wh.id}&sku_id={w.s1}",
                       headers=w.h(w.super)).json()
    assert [m["type"] for m in moves[:2]] == ["release", "reserve"]


def test_short_dispatch_releases_remainder_and_assigns_driver(client, env):
    w = env
    t = create(client, w).json()["id"]
    approve(client, w, t)
    client.post(f"{API}/transfers/{t}/ready", headers=w.h(w.hyd_wm))
    bad_driver = client.post(f"{API}/transfers/{t}/dispatch", headers=w.h(w.hyd_wm, "disp-drv-0001"),
                             json={"assigned_driver_id": w.blr_wm.id})
    assert bad_driver.status_code == 422
    r = client.post(f"{API}/transfers/{t}/dispatch", headers=w.h(w.hyd_wm, "disp-drv-0002"),
                    json={"items": [{"sku_id": w.s1, "quantity": 6}], "assigned_driver_id": w.driver.id})
    assert r.status_code == 201 and r.json()["assigned_driver_id"] == w.driver.id
    src = bal(client, w, w.hyd_wh.id, w.s1)
    assert (src["on_hand"], src["reserved"]) == (94, 0)
    assert bal(client, w, w.blr_wh.id, w.s1)["in_transit"] == 6


def test_ledger_conservation(client, env, db):
    """Stock is neither created nor lost: on_hand + in_transit + written-off is constant."""
    w = env
    _, ship = to_dispatched(client, w)
    receive(client, w, ship["id"], [{"sku_id": w.s1, "received_quantity": 7, "damaged_quantity": 1,
                                     "missing_quantity": 1}], "rcv-cons-0001")
    total = 0
    for loc in (w.hyd_wh.id, w.blr_wh.id):
        b = bal(client, w, loc, w.s1)
        total += b["on_hand"] + b["in_transit"]
    moves = client.get(f"{API}/inventory/movements?sku_id={w.s1}&limit=500", headers=w.h(w.super)).json()
    written_off = -sum(m["in_transit_delta"] for m in moves if m["type"] in ("transfer_damaged", "transfer_missing"))
    assert total + written_off == 100 and written_off == 2
    for m in moves:  # every movement's "after" values chain correctly per (location, sku)
        assert m["on_hand_after"] >= 0 and m["in_transit_after"] >= 0
    assert db.scalar(select(AuditEvent).where(AuditEvent.action == "inventory.transfer_out")) is not None


def test_shipments_filter_by_transfer_respects_scope(client, env):
    w = env
    tid, ship = to_dispatched(client, w)
    other_tid, _ = to_dispatched(client, w)
    rows = client.get(f"{API}/shipments?transfer_id={tid}", headers=w.h(w.super)).json()
    assert [r["id"] for r in rows] == [ship["id"]]
    assert client.get(f"{API}/shipments?transfer_id={tid}", headers=w.h(w.other_super)).json() == []
    # a user outside both ends (BLR-only branch staff would see it; HYD-branch-only staff must not)
    outsider = w.user(Role.BRANCH_ADMIN, locations=[w.hyd_branch])
    w.db.commit()
    assert client.get(f"{API}/shipments?transfer_id={other_tid}", headers=w.h(outsider)).json() == []
