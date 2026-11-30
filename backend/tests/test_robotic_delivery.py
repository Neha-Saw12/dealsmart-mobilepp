"""Phase 7 robotic delivery (simulation only). Robot identity/auth, dispatch eligibility (zone, payload, capability,
battery, heartbeat), one live delivery agent per order, order moves via the shared delivery transitions, customer
compartment handover (app unlock / keypad code / lockout), failed handover + return-to-base + refund escalation,
safety rules (geofence, overspeed, fault, physical e-stop, lost connectivity, unacknowledged e-stop), operator
e-stop / resume / cancel / reassign / recover, multi-robot simultaneous missions, immutable audit and tenant isolation.

Every scenario appends its observed outcome to var/robot_simulation_results.json (used by the Phase 7 report)."""
import json
import threading
from pathlib import Path

import pytest
from sqlalchemy import select, text, update

from app.core.permissions import Role
from app.models import (
    InventoryBalance, Order, OrderStatusEvent, PaymentStatus, Robot, RobotCommand, RobotIncident, RobotMission, RobotMissionEvent, RobotZone,
)
from app.models.common import utcnow

from .robot_sim import BASE, SimRobot, age, offset
from .test_commerce import API, H, address, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401

RESULTS: list[dict] = []
RESULTS_FILE = Path(__file__).resolve().parent.parent / "var" / "robot_simulation_results.json"


@pytest.fixture(scope="module", autouse=True)
def _write_results():
    yield
    RESULTS_FILE.parent.mkdir(exist_ok=True)
    RESULTS_FILE.write_text(json.dumps({"generated_at": utcnow().isoformat(), "scenarios": RESULTS}, indent=2, default=str))


def record(name, **observed):
    RESULTS.append({"scenario": name, "result": "PASS", **observed})


@pytest.fixture
def rb(shop, client, db):  # noqa: F811
    """A robot zone at the Hyderabad branch serving PIN 500001, an operator, a logistics manager and three robots."""
    w = shop
    w.ops = w.user(Role.LOGISTICS_MANAGER, regions=[w.hyd])
    w.branch_mgr = w.user(Role.BRANCH_ADMIN, locations=[w.hyd_branch])
    w.pm = w.user(Role.PRODUCT_MANAGER, locations=[w.hyd_branch])
    w.driver_user = w.user(Role.DRIVER, locations=[w.hyd_branch])
    db.commit()
    r = client.post(f"{API}/robot-zones", headers=w.h(w.ops), json={
        "code": "HYD-Z1", "name": "Banjara sidewalks", "base_location_id": w.hyd_branch.id, "center_lat": BASE[0], "center_lng": BASE[1],
        "radius_m": 3000, "postal_codes": ["500001"], "max_speed_kmh": 5})
    assert r.status_code == 201, r.text
    w.zone = r.json()["id"]
    w.robots = []
    for i, (battery, payload, caps) in enumerate(((90, 25, ["sidewalk"]), (70, 25, ["sidewalk"]), (55, 10, ["sidewalk", "insulated_compartment"]))):
        rr = client.post(f"{API}/robots", headers=w.h(w.ops), json={"zone_id": w.zone, "code": f"SIM-{i + 1}", "name": f"Sim {i + 1}",
                                                                   "payload_capacity_kg": payload, "capabilities": caps})
        assert rr.status_code == 201, rr.text
        s = SimRobot(client, rr.json())
        s.battery = battery
        assert s.heartbeat().status_code == 200
        w.robots.append(s)
    return w


def prepaid_order(client, db, w, c, key, to="ready_for_dispatch", pin="500001"):
    fill_cart(client, w, c, [(w.s1, 1)])
    o = place(client, c, key, fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=address(client, c, pin)).json()
    db.execute(update(Order).where(Order.id == o["id"]).values(payment_status=PaymentStatus.PAID))   # paid up front (test setup)
    db.commit()
    for step in ("confirmed", "picking", "packed", "ready_for_dispatch"):
        body = {"to": step, **({"picks": [{"sku_id": w.s1, "quantity": 1}]} if step == "packed" else {})}
        r = client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json=body)
        assert r.status_code == 200, r.text
        if step == to:
            break
    return o


def mission(client, w, oid, user=None, **body):
    return client.post(f"{API}/orders/{oid}/robot-mission", headers=w.h(user or w.ops), json={"payload_kg": 3, **body})


def order_status(db, oid):
    db.expire_all()
    return db.get(Order, oid).status.value


def deliver_to_door(client, w, s, m_id):
    assert client.post(f"{API}/robot-missions/{m_id}/loaded", headers=w.h(w.br_admin, f"load-{m_id}-0001")).status_code == 200
    assert s.report(m_id, "departed").status_code == 200
    s.drive_to(*offset(*BASE, north_m=800, east_m=400))
    assert s.report(m_id, "arrived").status_code == 200


# --- identity & authentication --------------------------------------------------------------------------------------

def test_robot_identity_credentials_and_permissions(client, rb, db):
    w = rb
    s = w.robots[0]
    assert client.post(f"{API}/robot/telemetry", headers={"X-Robot-Key": "rbt_1_wrong"}, json={"events": [{"seq": 1, "recorded_at": utcnow().isoformat()}]}).status_code == 401
    assert client.get(f"{API}/robot/commands").status_code == 401
    assert db.get(Robot, s.id).credential_hash != s.key                          # only a hash is stored
    old = s.key
    rot = client.post(f"{API}/robots/{s.id}/credentials", headers=w.h(w.ops))
    assert rot.status_code == 200
    assert client.get(f"{API}/robot/commands", headers={"X-Robot-Key": old}).status_code == 401
    s.key = rot.json()["credentials"]["api_key"]
    assert s.heartbeat().status_code == 200
    for u in (w.pm, w.driver_user):                                                 # cannot register robots
        assert client.post(f"{API}/robots", headers=w.h(u), json={"zone_id": w.zone, "code": "X1", "name": "x", "payload_capacity_kg": 5}).status_code == 403
    assert client.post(f"{API}/robots/{s.id}/emergency-stop", headers=w.h(w.driver_user), json={"reason": "test"}).status_code == 403
    assert client.get(f"{API}/robots/{s.id}", headers=w.h(w.other_super)).status_code == 404   # other tenant
    assert client.post(f"{API}/robots", headers=w.h(w.ops), json={"zone_id": w.zone, "code": "FAST", "name": "f", "payload_capacity_kg": 5,
                                                                 "max_speed_kmh": 30}).status_code == 422   # over platform cap
    rt = client.post(f"{API}/robots/{w.robots[2].id}/service-state", headers=w.h(w.ops), json={"state": "retired", "reason": "decommissioned"})
    assert rt.status_code == 200
    assert w.robots[2].heartbeat().status_code == 401                              # retired robot locked out
    record("identity_and_auth", rotated_key_rejected=True, retired_robot_rejected=True, wrong_key=401)


def test_telemetry_is_idempotent_validated_and_append_only(client, rb, db):
    s = rb.robots[0]
    ev = {"seq": 50, "recorded_at": utcnow().isoformat(), "lat": BASE[0], "lng": BASE[1], "battery_pct": 88}
    assert client.post(f"{API}/robot/telemetry", headers=s.h, json={"events": [ev]}).json()["accepted"] == 1
    assert client.post(f"{API}/robot/telemetry", headers=s.h, json={"events": [ev]}).json()["duplicates"] == 1   # replay
    fut = {**ev, "seq": 51, "recorded_at": "2999-01-01T00:00:00+00:00"}
    assert client.post(f"{API}/robot/telemetry", headers=s.h, json={"events": [fut]}).status_code == 422
    with pytest.raises(Exception):
        with db.begin_nested():
            db.execute(text("UPDATE robot_telemetry SET battery_pct = 1"))
    db.rollback()


# --- dispatch -------------------------------------------------------------------------------------------------------

def test_dispatch_eligibility_and_battery_aware_choice(client, rb, db):
    w = rb
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o_cod = place(client, w.c1, "rb-cod-0001", fulfillment_type="delivery", payment_method="cash_on_delivery", address_id=address(client, w.c1)).json()
    assert mission(client, w, o_cod["id"]).status_code == 409                      # robots cannot collect cash
    db.execute(update(RobotZone).where(RobotZone.id == w.zone).values(postal_codes=["500099"]))   # zone stops serving 500001
    db.commit()
    unserved = mission(client, w, o_cod["id"])
    db.execute(update(RobotZone).where(RobotZone.id == w.zone).values(postal_codes=["500001"]))
    db.commit()
    assert unserved.status_code == 409
    o = prepaid_order(client, db, w, w.c1, "rb-best-0001")
    assert mission(client, w, o["id"], user=w.pm).status_code == 403
    heavy = mission(client, w, o["id"], payload_kg=40).json()                      # no robot carries 40 kg -> queued
    assert heavy["status"] == "queued" and heavy["robot_id"] is None
    assert client.post(f"{API}/robot-missions/{heavy['id']}/cancel", headers=w.h(w.ops), json={"reason": "re-plan"}).json()["status"] == "cancelled"
    m = mission(client, w, o["id"]).json()
    assert m["status"] == "assigned" and m["robot_id"] == w.robots[0].id           # fullest battery wins
    o2 = prepaid_order(client, db, w, w.c2, "rb-cap-0001")
    m2 = mission(client, w, o2["id"], required_capabilities=["insulated_compartment"]).json()
    assert m2["robot_id"] == w.robots[2].id                                        # only robot 3 has the capability
    # low battery and stale heartbeat are not dispatchable
    w.robots[1].battery = 20
    w.robots[1].heartbeat()
    o3 = prepaid_order(client, db, w, w.c1, "rb-low-0001")
    m3 = mission(client, w, o3["id"]).json()
    assert m3["status"] == "queued"
    elig = client.get(f"{API}/robots/{w.robots[1].id}/eligibility/{m3['id']}", headers=w.h(w.ops)).json()
    assert "battery below" in elig["reason"]
    w.robots[1].battery = 80
    w.robots[1].heartbeat()
    assert client.post(f"{API}/robot-ops/sweep", headers=w.h(w.ops)).json()["dispatched"] == 1   # scheduler picks it up
    record("dispatch_eligibility", cod_refused=True, payload_queued=True, best_battery_chosen=True, capability_match=True,
           low_battery_queued_then_dispatched=True)


def test_one_live_agent_per_order_and_concurrent_dispatch(client, rb, db):
    w = rb
    o = prepaid_order(client, db, w, w.c1, "rb-one-0001")
    results = []

    def go(i):
        from fastapi.testclient import TestClient
        from app.main import app
        results.append(TestClient(app).post(f"{API}/orders/{o['id']}/robot-mission", headers=w.h(w.ops, f"rb-conc-{i}-0001"),
                                            json={"payload_kg": 3}).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results).count(201) == 1
    assert db.scalar(select(text("count(*)")).select_from(RobotMission).where(RobotMission.order_id == o["id"])) == 1
    # a driver cannot be assigned while the robot mission is live (and vice versa)
    from .test_customer_delivery import driver_profile
    driver_profile(client, w, w.driver_user, "RB-D1")
    r = client.post(f"{API}/orders/{o['id']}/delivery/assign", headers=w.h(w.br_admin), json={"driver_user_id": w.driver_user.id})
    assert r.status_code == 409 and "robot" in r.text
    record("one_live_agent_per_order", concurrent_requests=4, missions_created=1, driver_assignment_blocked=True)


# --- full delivery --------------------------------------------------------------------------------------------------

def test_full_robot_delivery_moves_order_and_stock_once(client, rb, db):
    w = rb
    s = w.robots[0]
    o = prepaid_order(client, db, w, w.c1, "rb-full-0001")
    before = db.scalar(select(InventoryBalance.on_hand).where(InventoryBalance.location_id == w.hyd_branch.id, InventoryBalance.sku_id == w.s1))
    m = mission(client, w, o["id"]).json()
    assert s.mission()["id"] == m["id"]
    assert s.report(m["id"], "departed").status_code == 409                       # must be loaded first
    deliver_to_door(client, w, s, m["id"])
    assert order_status(db, o["id"]) == "out_for_delivery"
    db.expire_all()
    after = db.scalar(select(InventoryBalance.on_hand).where(InventoryBalance.location_id == w.hyd_branch.id, InventoryBalance.sku_id == w.s1))
    assert before - after == 1                                                      # stock left the branch exactly once
    assert client.get(f"{API}/customer/orders/{o['id']}/robot-delivery", headers=H(w.c1)).json()["can_unlock"] is True
    assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/unlock", headers=H(w.c2)).status_code == 404   # not their order
    assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/confirm-pickup", headers=H(w.c1)).status_code == 409
    assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/unlock", headers=H(w.c1)).status_code == 200
    cmds = s.poll_and_ack()
    assert [c["kind"] for c in cmds] == ["unlock_compartment"] and cmds[0]["signature"]
    assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/confirm-pickup", headers=H(w.c1)).json()["status"] == "delivered"
    assert order_status(db, o["id"]) == "delivered"
    vias = [e.details.get("via") for e in db.scalars(select(OrderStatusEvent).where(OrderStatusEvent.order_id == o["id"], OrderStatusEvent.event == "status"))
            if e.details.get("via")]
    assert vias == ["robot", "robot", "robot"]
    assert s.report(m["id"], "at_base").status_code == 200
    db.expire_all()
    assert db.get(Robot, s.id).status.value == "available"
    with pytest.raises(Exception):                                                   # mission audit history is immutable
        with db.begin_nested():
            db.execute(text("UPDATE robot_mission_events SET action = 'x'"))
    db.rollback()
    record("full_delivery", order_path="ready_for_dispatch->dispatched->out_for_delivery->delivered", stock_moved=before - after,
           unlock="customer_app", audit_immutable=True)


def test_keypad_code_single_use_and_lockout(client, rb, db):
    w = rb
    s = w.robots[0]
    o = prepaid_order(client, db, w, w.c1, "rb-pin-0001")
    m = mission(client, w, o["id"]).json()
    deliver_to_door(client, w, s, m["id"])
    for i in range(5):
        r = client.post(f"{API}/robot/missions/{m['id']}/keypad-code", headers=s.h, json={"code": f"99999{i}"[-6:]})
        assert r.status_code in (403, 423)
    assert client.post(f"{API}/robot/missions/{m['id']}/keypad-code", headers=s.h, json={"code": "123456"}).status_code == 423
    db.expire_all()
    mm = db.get(RobotMission, m["id"])
    assert mm.unlock_attempts == 5 and mm.intervention_required                     # counted, not rolled back
    assert db.scalar(select(RobotIncident).where(RobotIncident.mission_id == m["id"], RobotIncident.kind == "COMPARTMENT_LOCKOUT")) is not None
    record("keypad_lockout", wrong_codes=5, locked=True, incident_raised=True)


def test_correct_keypad_code_authorizes_once(client, rb, db, monkeypatch):
    w = rb
    s = w.robots[0]
    from app.services import robotics
    monkeypatch.setattr(robotics.secrets, "randbelow", lambda n: 424242)           # deterministic code for the test
    o = prepaid_order(client, db, w, w.c1, "rb-pin-0002")
    m = mission(client, w, o["id"]).json()
    deliver_to_door(client, w, s, m["id"])
    ok = client.post(f"{API}/robot/missions/{m['id']}/keypad-code", headers=s.h, json={"code": "424242"})
    assert ok.status_code == 200 and ok.json()["authorized"]
    assert client.post(f"{API}/robot/missions/{m['id']}/keypad-code", headers=s.h, json={"code": "424242"}).status_code == 409   # single use
    assert s.report(m["id"], "pickup_confirmed").status_code == 200
    assert order_status(db, o["id"]) == "delivered"
    record("keypad_unlock", code_single_use=True, pickup_confirmed_by="robot_sensor")


# --- failures -------------------------------------------------------------------------------------------------------

def test_failed_handover_returns_to_base_and_refund_escalates(client, rb, db):
    w = rb
    s = w.robots[0]
    o = prepaid_order(client, db, w, w.c1, "rb-fail-0001")
    m = mission(client, w, o["id"]).json()
    deliver_to_door(client, w, s, m["id"])
    age(db, RobotMission, m["id"], "arrived_at", 3600)                              # simulated customer no-show
    assert client.post(f"{API}/robot-ops/sweep", headers=w.h(w.ops)).json()["handovers_failed"] == 1
    assert order_status(db, o["id"]) == "exception"
    assert [c["kind"] for c in s.poll_and_ack()] == ["return_to_base"]
    assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/unlock", headers=H(w.c1)).status_code == 409
    s.drive_to(*BASE)
    assert s.report(m["id"], "returned_to_base").json()["status"] == "returned"
    inc = db.scalar(select(RobotIncident).where(RobotIncident.mission_id == m["id"], RobotIncident.kind == "HANDOVER_FAILED"))
    r = client.post(f"{API}/robot-incidents/{inc.id}/escalate-refund", headers=w.h(w.br_admin), json={"reason": "customer unreachable"})
    assert r.status_code == 200, r.text
    db.expire_all()
    od = db.get(Order, o["id"])
    assert od.status.value == "cancelled" and od.refund_required is True           # existing refund process takes over
    record("failed_handover", order_on_hold=True, returned_to_base=True, refund_required=True)


def test_geofence_breach_overspeed_fault_and_physical_estop(client, rb, db):
    w = rb
    s, s2, s3 = w.robots
    o = prepaid_order(client, db, w, w.c1, "rb-geo-0001")
    m = mission(client, w, o["id"]).json()
    deliver_to_door(client, w, s, m["id"])
    s.lat, s.lng = offset(*BASE, north_m=5000)                                      # outside the 3 km fence
    s.heartbeat()
    db.expire_all()
    assert db.get(Robot, s.id).status.value == "emergency_stopped"
    assert db.get(RobotMission, m["id"]).intervention_required
    assert s.poll_and_ack()[0]["kind"] == "emergency_stop"
    assert client.post(f"{API}/robots/{s.id}/resume", headers=w.h(w.ops), json={"reason": "check"}).status_code == 409   # still outside
    s.lat, s.lng = offset(*BASE, north_m=500)
    s.heartbeat()
    assert client.post(f"{API}/robots/{s.id}/resume", headers=w.h(w.branch_mgr), json={"reason": "check"}).status_code == 403   # needs robots:manage
    assert client.post(f"{API}/robots/{s.id}/resume", headers=w.h(w.ops), json={"reason": "recovered into zone"}).json()["status"] == "on_mission"
    # overspeed -> speed-limit command (zone limit 5 km/h)
    s2.heartbeat(speed_kmh=9)
    assert [c["kind"] for c in s2.poll_and_ack()] == ["set_speed_limit"] and s2.speed_limit == "5.0"
    # fault and physical e-stop
    s3.heartbeat(fault_code="MOTOR_OVERTEMP")
    s2.heartbeat(estop_engaged=True)
    db.expire_all()
    assert db.get(Robot, s3.id).status.value == "fault" and db.get(Robot, s2.id).status.value == "emergency_stopped"
    kinds = {i.kind.value for i in db.scalars(select(RobotIncident))}
    assert {"geofence_breach", "overspeed", "robot_fault", "emergency_stop"} <= kinds
    record("safety_rules", geofence="auto e-stop + intervention", overspeed="speed limit command", fault="robot FAULT",
           physical_estop="robot EMERGENCY_STOPPED", resume_requires="robots:manage + in-zone + fresh heartbeat")


def test_connectivity_loss_and_unacknowledged_estop(client, rb, db):
    w = rb
    s = w.robots[0]
    o = prepaid_order(client, db, w, w.c1, "rb-link-0001")
    m = mission(client, w, o["id"]).json()
    deliver_to_door(client, w, s, m["id"])
    s.connected = False
    age(db, Robot, s.id, "last_heartbeat_at", 120)
    assert client.post(f"{API}/robot-ops/sweep", headers=w.h(w.ops)).json()["connectivity_lost"] == 1
    db.expire_all()
    assert db.get(Robot, s.id).status.value == "offline" and db.get(RobotMission, m["id"]).intervention_required
    assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/unlock", headers=H(w.c1)).status_code == 409
    assert client.post(f"{API}/robots/{s.id}/resume", headers=w.h(w.ops), json={"reason": "operator check"}).status_code == 409   # not connected
    # operator e-stop that the (disconnected) robot never acknowledges -> critical incident
    assert client.post(f"{API}/robots/{s.id}/emergency-stop", headers=w.h(w.branch_mgr), json={"reason": "lost robot"}).status_code == 200
    age(db, RobotCommand, db.scalar(select(RobotCommand.id).where(RobotCommand.robot_id == s.id, RobotCommand.kind == "EMERGENCY_STOP")), "issued_at", 60)
    assert client.post(f"{API}/robot-ops/sweep", headers=w.h(w.ops)).json()["estop_unacknowledged"] == 1
    s.connected = True
    s.heartbeat()
    s.poll_and_ack()
    assert client.post(f"{API}/robots/{s.id}/resume", headers=w.h(w.ops), json={"reason": "link restored, inspected"}).status_code == 200
    record("connectivity_loss", robot_offline=True, intervention_flag=True, unlock_blocked=True, estop_unacked_incident=True)


def test_operator_cancel_reassign_recover_and_order_cancellation(client, rb, db):
    w = rb
    s1, s2, _ = w.robots
    o = prepaid_order(client, db, w, w.c1, "rb-ops-0001")
    m = mission(client, w, o["id"]).json()
    r = client.post(f"{API}/robot-missions/{m['id']}/reassign", headers=w.h(w.ops), json={"robot_id": s2.id, "reason": "balance"})
    assert r.json()["robot_id"] == s2.id
    assert [c["kind"] for c in s1.poll_and_ack()] == ["cancel_mission"]
    deliver_to_door(client, w, s2, m["id"])
    assert client.post(f"{API}/robot-missions/{m['id']}/reassign", headers=w.h(w.ops), json={"robot_id": s1.id, "reason": "late swap"}).status_code == 409
    c = client.post(f"{API}/robot-missions/{m['id']}/cancel", headers=w.h(w.ops), json={"reason": "customer asked"})
    assert c.json()["status"] == "returning" and order_status(db, o["id"]) == "exception"
    # breakdown with goods aboard -> recovery
    o2 = prepaid_order(client, db, w, w.c2, "rb-ops-0002")
    m2 = mission(client, w, o2["id"]).json()
    deliver_to_door(client, w, w.robots[0] if m2["robot_id"] == s1.id else s2, m2["id"])
    rec = client.post(f"{API}/robot-missions/{m2['id']}/recover", headers=w.h(w.ops), json={"outcome": "goods_returned_to_branch", "note": "first try"})
    assert rec.status_code == 409                                                    # not awaiting intervention
    assert client.post(f"{API}/robot-missions/{m2['id']}/intervention", headers=w.h(w.branch_mgr), json={"reason": "robot stuck"}).status_code == 200
    rec = client.post(f"{API}/robot-missions/{m2['id']}/recover", headers=w.h(w.ops), json={"outcome": "goods_returned_to_branch", "note": "picked up by van"})
    assert rec.json()["status"] == "aborted" and order_status(db, o2["id"]) == "exception"
    # queued mission is cancelled when the order is cancelled before dispatch
    o3 = prepaid_order(client, db, w, w.c1, "rb-ops-0003")
    m3 = mission(client, w, o3["id"], payload_kg=99).json()
    assert m3["status"] == "queued"
    assert client.post(f"{API}/orders/{o3['id']}/cancel", headers=w.h(w.br_admin), json={"reason": "out of stock"}).status_code == 200
    db.expire_all()
    assert db.get(RobotMission, m3["id"]).status.value == "cancelled"
    record("operator_controls", reassign="ok before loading, refused after", cancel_en_route="returning + order on hold",
           recovery="aborted + order on hold", order_cancel_cancels_mission=True)


def test_multiple_simultaneous_missions_and_zone_stop(client, rb, db):
    w = rb
    orders = [prepaid_order(client, db, w, c, f"rb-multi-{i}-0001") for i, c in enumerate((w.c1, w.c2, w.c1))]
    ms = [mission(client, w, o["id"]).json() for o in orders]
    assert sorted(m["robot_id"] for m in ms) == sorted(r.id for r in w.robots)        # three robots, three missions
    by_robot = {r.id: r for r in w.robots}
    for m in ms:
        deliver_to_door(client, w, by_robot[m["robot_id"]], m["id"])
    stop = client.post(f"{API}/robot-zones/{w.zone}/emergency-stop", headers=w.h(w.branch_mgr), json={"reason": "public event"})
    assert sorted(stop.json()["stopped_robot_ids"]) == sorted(by_robot)
    for r in w.robots:
        assert r.poll_and_ack()[0]["kind"] == "emergency_stop"
    for o in orders:
        assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/unlock", headers=H(w.c1 if o is not orders[1] else w.c2)).status_code == 409
    for r in w.robots:
        r.heartbeat()
        assert client.post(f"{API}/robots/{r.id}/resume", headers=w.h(w.ops), json={"reason": "event over"}).status_code == 200
    for o in orders:
        c = w.c2 if o is orders[1] else w.c1
        assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/unlock", headers=H(c)).status_code == 200
        assert client.post(f"{API}/customer/orders/{o['id']}/robot-delivery/confirm-pickup", headers=H(c)).status_code == 200
    assert {order_status(db, o["id"]) for o in orders} == {"delivered"}
    events = db.scalar(select(text("count(*)")).select_from(RobotMissionEvent))
    record("multi_robot", robots=3, simultaneous_missions=3, zone_estop="all stopped, unlock blocked, resumed", all_delivered=True,
           mission_events_recorded=events)


def test_telemetry_retention_purge_only(client, rb, db):
    s = rb.robots[0]
    r = db.get(Robot, s.id)
    db.execute(text("INSERT INTO robot_telemetry (org_id, robot_id, seq, recorded_at, received_at, lat, lng, battery_pct, estop_engaged, "
                    "compartment_locked, charging) SELECT org_id, id, 9000, now() - interval '90 days', now() - interval '90 days', "
                    "17.385, 78.4867, 50, false, true, false FROM robots WHERE id = :id"), {"id": r.id})
    db.commit()
    with pytest.raises(Exception):                                                   # a plain DELETE is refused
        with db.begin_nested():
            db.execute(text("DELETE FROM robot_telemetry WHERE seq = 9000"))
    db.rollback()
    from app.services import robotics
    assert robotics.purge_telemetry(db) == 1
    db.commit()
    assert db.scalar(text("SELECT count(*) FROM robot_telemetry WHERE robot_id = :id"), {"id": r.id}) >= 1   # recent rows kept
    record("telemetry_retention", old_rows_purged=1, plain_delete_refused=True)
