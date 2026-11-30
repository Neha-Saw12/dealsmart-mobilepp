"""Phase 6A: vehicles, drivers and shipment assignment. Real PostgreSQL."""
import threading
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.permissions import Role
from app.main import app
from app.models import AuditEvent, FleetAssignmentEvent, Location, LocationType

from .test_transfers import approve, bal, create, env  # noqa: F401  reuse the Phase 3 fixture (30 kg default load)

API = "/api/v1"
FUTURE = (date.today() + timedelta(days=365)).isoformat()
PAST = (date.today() - timedelta(days=1)).isoformat()


@pytest.fixture
def f(env, client, db):  # noqa: F811
    """HYD logistics manager, two driver users, BLR-homed vehicle for scope checks."""
    w = env
    w.lm = w.user(Role.LOGISTICS_MANAGER, regions=[w.hyd])
    w.d1 = w.user(Role.DRIVER, locations=[w.hyd_wh])
    w.d2 = w.user(Role.DRIVER, locations=[w.hyd_wh])
    db.commit()
    return w


def vehicle(client, w, user=None, **over):
    body = {"registration_number": over.pop("reg", "TS 09 AB 1234"), "vehicle_type": "lcv", "make_model": "Tata Ace",
            "max_load_kg": "1000", "insurance_expiry": FUTURE, "fitness_expiry": FUTURE, "home_location_id": w.hyd_wh.id,
            **over}
    return client.post(f"{API}/vehicles", headers=w.h(user or w.lm), json=body)


def driver(client, w, user_id, code="DRV-001", lic="TS0920190001234", user=None, **over):
    body = {"user_id": user_id, "driver_code": code, "license_number": lic, "license_expiry": FUTURE,
            "authorized_vehicle_types": ["lcv", "van"], "home_location_id": w.hyd_wh.id, "contact_phone": "+919800000001", **over}
    return client.post(f"{API}/drivers", headers=w.h(user or w.lm), json=body)


def approved(client, w, **kw):
    t = create(client, w, **kw).json()
    assert approve(client, w, t["id"]).status_code == 200
    return t["id"]


def assign_v(client, w, tid, vid, user=None, key=None, **body):
    return client.post(f"{API}/transfers/{tid}/assign-vehicle", headers=w.h(user or w.lm, key), json={"vehicle_id": vid, **body})


def assign_d(client, w, tid, did, user=None, key=None):
    return client.post(f"{API}/transfers/{tid}/assign-driver", headers=w.h(user or w.lm, key), json={"driver_id": did})


def get_v(client, w, vid):
    return client.get(f"{API}/vehicles/{vid}", headers=w.h(w.super)).json()


def get_d(client, w, did):
    return client.get(f"{API}/drivers/{did}", headers=w.h(w.super)).json()


# --- vehicles ----------------------------------------------------------------------------------------

def test_vehicle_create_update_and_duplicates(client, f):
    w = f
    r = vehicle(client, w)
    assert r.status_code == 201, r.text
    v = r.json()
    assert (v["registration_number"], v["status"], v["compliance"]) == ("TS09AB1234", "available", [])
    assert vehicle(client, w, reg="ts-09-ab-1234").status_code == 409            # same plate, other spelling
    assert vehicle(client, w, reg="TS09AB1234", registration_jurisdiction="NP").status_code == 201  # other jurisdiction
    other = client.post(f"{API}/vehicles", headers=w.h(w.other_super), json={
        "registration_number": "TS09AB1234", "vehicle_type": "lcv", "make_model": "Ashok Leyland Dost", "max_load_kg": "500",
        "insurance_expiry": FUTURE, "fitness_expiry": FUTURE})
    assert other.status_code == 201                                               # other organization: independent
    assert vehicle(client, w, reg="TS09ZZ0001", max_load_kg="0").status_code == 422
    assert vehicle(client, w, reg="TS09ZZ0002", user=w.hyd_wm).status_code == 403  # warehouse managers can't register
    assert vehicle(client, w, reg="TS09ZZ0003", home_location_id=w.blr_wh.id).status_code == 422  # out of LM's scope

    upd = client.patch(f"{API}/vehicles/{v['id']}", headers=w.h(w.lm), json={"max_load_kg": "1500", "status": "under_maintenance"})
    assert upd.status_code == 200 and (float(upd.json()["max_load_kg"]), upd.json()["status"]) == (1500, "under_maintenance")
    assert client.patch(f"{API}/vehicles/{v['id']}", headers=w.h(w.lm), json={"status": "in_transit"}).status_code == 422
    soon = (date.today() + timedelta(days=10)).isoformat()
    upd = client.patch(f"{API}/vehicles/{v['id']}", headers=w.h(w.lm), json={"insurance_expiry": soon}).json()
    assert [c["code"] for c in upd["compliance"]] == ["insurance_expiring"]
    lst = client.get(f"{API}/vehicles?q=ab 1234&status=under_maintenance", headers=w.h(w.hyd_wm)).json()
    assert [x["id"] for x in lst] == [v["id"]]


def test_vehicle_scope_and_isolation(client, f):
    w = f
    blr_v = client.post(f"{API}/vehicles", headers=w.h(w.super), json={
        "registration_number": "KA01CD5678", "vehicle_type": "mcv", "make_model": "Eicher", "max_load_kg": "4000",
        "insurance_expiry": FUTURE, "fitness_expiry": FUTURE, "home_location_id": w.blr_wh.id}).json()
    pool = client.post(f"{API}/vehicles", headers=w.h(w.super), json={
        "registration_number": "TS07EF0001", "vehicle_type": "van", "make_model": "Maruti Eeco", "max_load_kg": "600",
        "insurance_expiry": FUTURE, "fitness_expiry": FUTURE}).json()     # no home location: org-wide pool
    regs = {x["registration_number"] for x in client.get(f"{API}/vehicles", headers=w.h(w.hyd_wm)).json()}
    assert regs == {"TS07EF0001"}
    assert client.get(f"{API}/vehicles/{blr_v['id']}", headers=w.h(w.hyd_wm)).status_code == 404
    assert client.get(f"{API}/vehicles/{pool['id']}", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/vehicles", headers=w.h(w.other_super)).json() == []
    assert client.get(f"{API}/vehicles", headers=w.h(w.pm)).status_code == 403   # no fleet:read
    tid = approved(client, w)
    assert assign_v(client, w, tid, blr_v["id"]).status_code == 404               # cannot book what you cannot see


# --- drivers -----------------------------------------------------------------------------------------

def test_driver_registration_rules_and_pii(client, f):
    w = f
    r = driver(client, w, w.d1.id)
    assert r.status_code == 201, r.text
    d = r.json()
    assert (d["license_number"], d["license_status"], d["availability"], d["restricted"]) == ("TS0920190001234", "valid", "available", False)
    assert driver(client, w, w.d1.id, code="DRV-002", lic="X1234567").status_code == 409    # one profile per user
    assert driver(client, w, w.d2.id, code="DRV-003").status_code == 409                   # licence already registered
    assert driver(client, w, w.d2.id, code="DRV-001", lic="Y1234567").status_code == 409    # driver ID taken
    assert driver(client, w, w.pm.id, code="DRV-004", lic="Z1234567").status_code == 422    # not a driver user
    assert driver(client, w, w.d2.id, code="DRV-005", lic="Z7654321", authorized_vehicle_types=[]).status_code == 422
    # PII: warehouse manager sees status but not licence number / phone
    seen = client.get(f"{API}/drivers/{d['id']}", headers=w.h(w.hyd_wm)).json()
    assert seen["restricted"] and seen["license_number"] is None and seen["contact_phone"] is None and seen["license_expiry"] is None
    assert seen["license_status"] == "valid" and seen["display_name"] == "driver"
    assert client.get(f"{API}/drivers/{d['id']}", headers=w.h(w.other_super)).status_code == 404
    blob = str(client.get(f"{API}/drivers", headers=w.h(w.hyd_wm)).json())
    assert "TS0920190001234" not in blob and "9800000001" not in blob
    # expired licence is visible as a status everywhere
    upd = client.patch(f"{API}/drivers/{d['id']}", headers=w.h(w.lm), json={"license_expiry": PAST}).json()
    assert upd["license_status"] == "expired"
    assert client.patch(f"{API}/drivers/{d['id']}", headers=w.h(w.lm), json={"availability": "on_trip"}).status_code == 422
    audit = client.get(f"{API}/audit-events?entity_type=driver_profile", headers=w.h(w.super)).json()
    assert audit and "TS0920190001234" not in str(audit)                        # licence number never logged


# --- assignment lifecycle ------------------------------------------------------------------------------

def test_full_assignment_lifecycle_and_history(client, f, db):
    w = f
    vid = vehicle(client, w).json()["id"]
    did = driver(client, w, w.d1.id).json()["id"]
    tid = approved(client, w)
    a = assign_v(client, w, tid, vid)
    assert a.status_code == 200, a.text
    a = a.json()
    assert a["load"]["kg"] == "30.0000" and a["load"]["capacity"]["status"] == "ok"
    assert get_v(client, w, vid)["status"] == "assigned"
    a = assign_d(client, w, tid, did).json()
    assert a["driver_user_id"] == w.d1.id and get_d(client, w, did)["availability"] == "assigned"
    checks = {c["key"]: c["ok"] for c in a["readiness"]["checks"]}
    assert checks == {"transfer_ready": False, "vehicle_assigned": True, "vehicle_documents": True, "capacity": True,
                      "driver_assigned": True, "driver_license": True}
    assert client.post(f"{API}/transfers/{tid}/ready", headers=w.h(w.hyd_wm)).status_code == 200
    cur = client.get(f"{API}/transfers/{tid}/assignment", headers=w.h(w.hyd_wm)).json()
    assert cur["readiness"]["ready"] is True
    s = client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, "disp-fleet-00001"), json={})
    assert s.status_code == 201, s.text
    s = s.json()
    assert (s["assigned_vehicle_id"], s["assigned_driver_id"]) == (vid, w.d1.id)
    assert get_v(client, w, vid)["status"] == "in_transit" and get_d(client, w, did)["availability"] == "on_trip"
    # cannot reassign after dispatch (shipment-addressed route resolves to the same rule)
    assert client.post(f"{API}/shipments/{s['id']}/assign-vehicle", headers=w.h(w.lm), json={"vehicle_id": vid}).status_code == 409
    assert client.patch(f"{API}/vehicles/{vid}", headers=w.h(w.lm), json={"status": "under_maintenance"}).status_code == 409
    r = client.post(f"{API}/shipments/{s['id']}/receipts", headers=w.h(w.blr_wm, "rcv-fleet-00001"),
                    json={"lines": [{"sku_id": w.s1, "received_quantity": 10}, {"sku_id": w.s2, "received_quantity": 5}]})
    assert r.status_code == 201
    assert get_v(client, w, vid)["status"] == "available" and get_d(client, w, did)["availability"] == "available"
    hist = client.get(f"{API}/shipments/{s['id']}/assignment-history", headers=w.h(w.lm)).json()
    assert [e["action"] for e in hist] == ["vehicle_assigned", "driver_assigned", "dispatched", "completed"]
    assert [e["action"] for e in client.get(f"{API}/vehicles/{vid}/history", headers=w.h(w.lm)).json()][0] == "completed"
    assert len(client.get(f"{API}/drivers/{did}/history", headers=w.h(w.lm)).json()) == 3   # driver joined after vehicle
    actions = set(db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("fleet.%"))))
    assert actions == {"fleet.vehicle_assigned", "fleet.driver_assigned", "fleet.dispatched", "fleet.completed"}


def test_capacity_validation(client, f):
    w = f
    small = vehicle(client, w, reg="TS01SM0001", max_load_kg="20").json()["id"]
    tid = approved(client, w)  # 30 kg
    r = assign_v(client, w, tid, small)
    assert r.status_code == 409 and r.json()["detail"]["capacity"]["status"] == "insufficient"
    # known overload can never be overridden
    assert assign_v(client, w, tid, small, user=w.hyd_admin, override_reason="urgent run").status_code == 409
    # pallet limit configured but SKU A2 has no units_per_pallet -> load unknown
    pal = vehicle(client, w, reg="TS01PL0001", max_pallets=4).json()["id"]
    r = assign_v(client, w, tid, pal)
    assert r.status_code == 409 and r.json()["detail"]["capacity"]["status"] == "unknown"
    assert assign_v(client, w, tid, pal, override_reason="pallet count checked on floor").status_code == 409  # LM lacks capacity:override
    ok = assign_v(client, w, tid, pal, user=w.hyd_admin, override_reason="pallet count checked on floor")
    assert ok.status_code == 200 and ok.json()["override_reason"] == "pallet count checked on floor"
    assert {c["key"]: c for c in ok.json()["readiness"]["checks"]}["capacity"]["ok"] is True


def test_compliance_and_authorization_rules(client, f):
    w = f
    expired = vehicle(client, w, reg="TS02EX0001", insurance_expiry=PAST).json()["id"]
    tid = approved(client, w)
    r = assign_v(client, w, tid, expired)
    assert r.status_code == 422 and r.json()["detail"]["issues"][0]["code"] == "insurance_expired"
    soon = (date.today() + timedelta(days=5)).isoformat()
    short = vehicle(client, w, reg="TS02EX0002", fitness_expiry=soon).json()["id"]
    later = (date.today() + timedelta(days=20)).isoformat() + "T09:00:00Z"
    assert assign_v(client, w, tid, short, scheduled_dispatch_at=later).status_code == 422   # expires before dispatch
    hcv = vehicle(client, w, reg="TS02HC0001", vehicle_type="hcv").json()["id"]
    assert assign_v(client, w, tid, hcv).status_code == 200
    did = driver(client, w, w.d1.id).json()["id"]                                          # lcv / van only
    r = assign_d(client, w, tid, did)
    assert r.status_code == 422 and "not authorized" in r.json()["detail"]
    lapsed = driver(client, w, w.d2.id, code="DRV-009", lic="TS0920150009999", authorized_vehicle_types=["hcv"],
                    license_expiry=PAST).json()["id"]
    r = assign_d(client, w, tid, lapsed)
    assert r.status_code == 422 and r.json()["detail"]["issues"][0]["code"] == "license_expired"


def test_invalid_states_and_permissions(client, f):
    w = f
    vid = vehicle(client, w).json()["id"]
    did = driver(client, w, w.d1.id).json()["id"]
    requested = create(client, w).json()["id"]
    assert assign_v(client, w, requested, vid).status_code == 409             # not approved yet
    tid = approved(client, w)
    assert assign_d(client, w, tid, did).status_code == 409                   # vehicle first
    assert assign_v(client, w, tid, vid, user=w.blr_wm).status_code == 403    # destination-only staff
    assert assign_v(client, w, tid, vid, user=w.pm).status_code == 403        # no fleet:assign
    assert assign_v(client, w, tid, vid, user=w.other_super).status_code == 404
    assert assign_v(client, w, tid, vid, user=w.hyd_wm).status_code == 200    # warehouse managers may book
    client.post(f"{API}/transfers/{tid}/cancel", headers=w.h(w.hyd_admin), json={"reason": "plan changed"})
    assert get_v(client, w, vid)["status"] == "available"                     # cancellation frees the booking
    assert assign_v(client, w, tid, vid).status_code == 409                   # cancelled transfer


def test_conflicts_reassignment_release_and_dispatch_mismatch(client, f):
    w = f
    v1, v2 = vehicle(client, w).json()["id"], vehicle(client, w, reg="TS03AA0002").json()["id"]
    d1 = driver(client, w, w.d1.id).json()["id"]
    d2 = driver(client, w, w.d2.id, code="DRV-002", lic="TS0920190005678").json()["id"]
    ta, tb = approved(client, w), approved(client, w, items=[{"sku_id": w.s1, "quantity": 5}])
    assert assign_v(client, w, ta, v1).status_code == 200
    assert assign_v(client, w, tb, v1).status_code == 409                     # vehicle already booked
    assert assign_v(client, w, tb, v2).status_code == 200
    assert assign_d(client, w, ta, d1).status_code == 200
    assert assign_d(client, w, tb, d1).status_code == 409                     # driver already booked
    # reassign ta to v2? v2 is busy; free tb first, then move ta from v1 to v2
    rel = client.post(f"{API}/transfers/{tb}/release-assignment", headers=w.h(w.lm), json={"reason": "merged"})
    assert rel.status_code == 200 and rel.json()["status"] == "released" and get_v(client, w, v2)["status"] == "available"
    moved = assign_v(client, w, ta, v2).json()
    assert moved["vehicle_id"] == v2 and moved["driver_user_id"] == w.d1.id
    assert (get_v(client, w, v1)["status"], get_v(client, w, v2)["status"]) == ("available", "assigned")
    events = [e["action"] for e in client.get(f"{API}/transfers/{ta}/assignment-history", headers=w.h(w.lm)).json()]
    assert events == ["vehicle_assigned", "driver_assigned", "vehicle_reassigned"]
    assert assign_d(client, w, ta, d2).json()["driver_user_id"] == w.d2.id and get_d(client, w, d1)["availability"] == "available"
    # dispatch naming a different driver than the booking is refused
    client.post(f"{API}/transfers/{ta}/ready", headers=w.h(w.hyd_wm))
    r = client.post(f"{API}/transfers/{ta}/dispatch", headers=w.h(w.hyd_wm, "disp-fleet-00002"), json={"assigned_driver_id": w.d1.id})
    assert r.status_code == 409
    assert bal(client, w, w.hyd_wh.id, w.s1)["reserved"] == 15                 # ta 10 + tb 5: refused dispatch moved nothing


def test_idempotent_assignment_requests(client, f, db):
    w = f
    vid = vehicle(client, w).json()["id"]
    tid = approved(client, w)
    one = assign_v(client, w, tid, vid, key="assign-key-0001")
    two = assign_v(client, w, tid, vid, key="assign-key-0001")
    assert one.status_code == two.status_code == 200 and one.json()["id"] == two.json()["id"]
    assert db.scalar(select(func.count()).select_from(FleetAssignmentEvent)) == 1
    other = vehicle(client, w, reg="TS04BB0001").json()["id"]
    assert assign_v(client, w, tid, other, key="assign-key-0001").status_code == 409   # key reused, different body


def test_concurrent_bookings_of_one_vehicle(client, f):
    w = f
    vid = vehicle(client, w).json()["id"]
    tids = [approved(client, w, items=[{"sku_id": w.s1, "quantity": 2}]) for _ in range(5)]
    h = w.h(w.lm)
    results, barrier = [], threading.Barrier(5)

    def go(i):
        barrier.wait()
        with TestClient(app) as c:
            results.append(c.post(f"{API}/transfers/{tids[i]}/assign-vehicle", headers=h, json={"vehicle_id": vid}).status_code)
    threads = [threading.Thread(target=go, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(200) == 1 and results.count(409) == 4
    live = [x for x in client.get(f"{API}/fleet/assignments?status=planned", headers=h).json()]
    assert len(live) == 1 and live[0]["vehicle_id"] == vid


def test_overview_queue_and_availability(client, f, db):
    w = f
    branch_wh = Location(org_id=w.org.id, region_id=w.hyd.id, type=LocationType.WAREHOUSE, code="HYD-WH9", name="x", city="y")
    db.add(branch_wh)
    db.commit()
    v_ok = vehicle(client, w).json()["id"]
    vehicle(client, w, reg="TS05IN0001", insurance_expiry=PAST)
    vehicle(client, w, reg="TS05SM0001", max_load_kg="10")
    driver(client, w, w.d1.id)
    t1, t2 = approved(client, w), approved(client, w, items=[{"sku_id": w.s1, "quantity": 1}])
    assert assign_v(client, w, t2, v_ok).status_code == 200
    ov = client.get(f"{API}/fleet/overview", headers=w.h(w.lm)).json()
    assert ov["vehicles_total"] == 3 and ov["vehicles_by_status"] == {"assigned": 1, "available": 2}
    assert (ov["queue_unassigned"], ov["planned_assignments"]) == (1, 1)
    assert ov["compliance"][0]["code"] == "insurance_expired"
    q = client.get(f"{API}/fleet/queue?view=unassigned", headers=w.h(w.lm)).json()
    assert [x["transfer"]["id"] for x in q] == [t1] and q[0]["readiness"]["ready"] is False
    av = client.get(f"{API}/fleet/availability?transfer_id={t1}", headers=w.h(w.lm)).json()
    by = {x["vehicle"]["registration_number"]: x for x in av["vehicles"]}
    assert set(by) == {"TS05IN0001", "TS05SM0001"}                             # booked vehicle not offered
    assert by["TS05IN0001"]["blockers"] == ["Insurance expired"]
    assert by["TS05SM0001"]["blockers"] == ["Load exceeds vehicle capacity"]
    assert av["drivers"][0]["assignable"] is True and av["load"]["kg"] == "30.0000"
    assert client.get(f"{API}/fleet/overview", headers=w.h(w.other_super)).json()["vehicles_total"] == 0


def test_driver_candidates(client, f):
    w = f
    rows = client.get(f"{API}/drivers/candidates", headers=w.h(w.lm)).json()
    assert {r["user_id"] for r in rows} == {w.d1.id, w.d2.id, w.driver.id}
    driver(client, w, w.d1.id)
    assert {r["user_id"] for r in client.get(f"{API}/drivers/candidates", headers=w.h(w.lm)).json()} == {w.d2.id, w.driver.id}
    assert client.get(f"{API}/drivers/candidates", headers=w.h(w.hyd_wm)).status_code == 403
    assert client.get(f"{API}/drivers/candidates", headers=w.h(w.other_super)).json() == []
