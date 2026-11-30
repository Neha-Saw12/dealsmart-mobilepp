"""Phase 4: capacity engine, thresholds, alerts, notifications, outbox. Real PostgreSQL."""
import itertools
import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from app.core.db import SessionLocal
from app.core.permissions import Role
from app.models import (
    AlertStatus, CapacityAlert, CapacityUnit, Location, LocationType, Notification, NotificationDeliveryException,
    OutboxEvent, OutboxStatus,
)
from app.models.common import utcnow
from app.services import alerts, outbox

API = "/api/v1"
_keys = itertools.count()


def run():
    return outbox.run_until_idle(SessionLocal)


@pytest.fixture
def env(client, world, db):
    """HYD-WH1 measured in kg (1000). SKU A: 2 kg, 0.01 m3, 40/pallet. SKU B: 5 kg, no volume, no pallet size."""
    w = world
    w.hyd_wh.capacity_unit, w.hyd_wh.capacity_total = CapacityUnit.KILOGRAMS, Decimal(1000)
    w.hyd_lm = w.user(Role.LOGISTICS_MANAGER, regions=[w.hyd])
    w.blr_admin = w.user(Role.REGIONAL_ADMIN, regions=[w.blr])
    w.blr_pm = w.user(Role.PRODUCT_MANAGER, locations=[w.blr_wh])
    w.other_wm = w.user(Role.WAREHOUSE_MANAGER, org=w.other_org)
    db.commit()
    h = w.h(w.super)
    cat = client.post(f"{API}/categories", headers=h, json={"name": "Food", "slug": "food"}).json()
    p = client.post(f"{API}/products", headers=h, json={"category_id": cat["id"], "name": "Atta", "skus": [
        {"code": "A", "price": "1", "weight_kg": "2", "volume_m3": "0.01", "units_per_pallet": 40},
        {"code": "B", "price": "1", "weight_kg": "5"}]}).json()
    skus = client.get(f"{API}/skus?product_id={p['id']}", headers=h).json()
    w.a, w.b = skus[0]["id"], skus[1]["id"]
    run()  # nothing queued yet; keeps tests independent of setup
    return w


def receive(client, w, qty, sku=None, loc=None, user=None):
    r = client.post(f"{API}/inventory/receipts", headers=w.h(user or w.super, f"rcv-{next(_keys):06d}"),
                    json={"location_id": loc or w.hyd_wh.id, "sku_id": sku or w.a, "quantity": qty})
    assert r.status_code == 201, r.text
    run()


def adjust(client, w, delta, sku=None, loc=None):
    r = client.post(f"{API}/inventory/adjustments", headers=w.h(w.pm),
                    json={"location_id": loc or w.hyd_wh.id, "sku_id": sku or w.a, "quantity_delta": delta,
                          "reason": "cycle count"})
    assert r.status_code == 201, r.text
    assert client.post(f"{API}/inventory/adjustments/{r.json()['id']}/approve",
                       headers=w.h(w.hyd_admin)).status_code == 200
    run()


def cap(client, w, loc=None, user=None):
    r = client.get(f"{API}/warehouses/{loc or w.hyd_wh.id}/capacity", headers=w.h(user or w.super))
    assert r.status_code == 200, r.text
    return r.json()


def active_alerts(db, loc_id, kind="capacity_threshold"):
    db.expire_all()
    return db.scalars(select(CapacityAlert).where(
        CapacityAlert.location_id == loc_id, CapacityAlert.alert_type == kind,
        CapacityAlert.status.in_([AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED])).order_by(CapacityAlert.id)).all()


def notified(db, alert_id=None):
    db.expire_all()
    stmt = select(Notification.user_id)
    if alert_id is not None:
        stmt = stmt.where(Notification.alert_id == alert_id)
    return sorted(db.scalars(stmt).all())


# --- 1-4 thresholds ---------------------------------------------------------------------------------

def test_below_warning_threshold(client, env, db):
    receive(client, env, 100)  # 200 kg / 1000
    c = cap(client, env)
    assert (c["status"], c["level"], c["physical"], c["physical_pct"], c["projected_pct"]) == (
        "known", "normal", "200.0000", "20.00", "20.00")
    assert active_alerts(db, env.hyd_wh.id) == []


def test_exactly_80_percent_is_warning(client, env, db):
    receive(client, env, 400)  # 800 kg = 80.00%
    c = cap(client, env)
    assert (c["level"], c["projected_pct"]) == ("warning", "80.00")
    [a] = active_alerts(db, env.hyd_wh.id)
    assert (a.severity.value, a.status.value, a.unit) == ("warning", "open", "kilograms")
    assert a.physical_pct == Decimal("80.00") and a.trigger["type"] == "inventory.receipt"


def test_exactly_90_percent_is_critical(client, env, db):
    receive(client, env, 450)  # 900 kg
    assert cap(client, env)["level"] == "critical"
    [a] = active_alerts(db, env.hyd_wh.id)
    assert a.severity.value == "critical"


def test_custom_thresholds_and_validation(client, env, db):
    w, h = env, env.h(env.super)
    url = f"{API}/locations/{w.hyd_wh.id}"
    for bad in ({"alert_threshold_pct": 70, "critical_threshold_pct": 70},
                {"alert_threshold_pct": 95, "critical_threshold_pct": 90},
                {"alert_threshold_pct": 0},
                {"critical_threshold_pct": 101},
                {"alert_hysteresis_pct": "80"}):
        assert client.patch(url, headers=h, json=bad).status_code == 422, bad
    r = client.patch(url, headers=h, json={"alert_threshold_pct": 50, "critical_threshold_pct": 70,
                                            "alert_hysteresis_pct": "1.5"})
    assert r.status_code == 200 and Decimal(r.json()["alert_hysteresis_pct"]) == Decimal("1.5")
    run()
    receive(client, w, 260)  # 52%
    c = cap(client, w)
    assert (c["level"], c["warning_threshold_pct"], c["critical_threshold_pct"]) == ("warning", 50, 70)
    receive(client, w, 90)  # 70%
    [a] = active_alerts(db, w.hyd_wh.id)
    assert a.severity.value == "critical"
    # lowering the critical threshold alone also re-evaluates (configuration change trigger)
    assert client.patch(url, headers=h, json={"critical_threshold_pct": 99}).status_code == 200
    run()
    db.refresh(a)
    assert a.severity.value == "warning" and a.trigger["type"] == "location.update"


# --- 5-9 units and unknown data ------------------------------------------------------------------------

def test_kilogram_calculation(client, env):
    receive(client, env, 100)           # 100 x 2 kg
    receive(client, env, 20, sku=env.b)  # 20 x 5 kg
    c = cap(client, env)
    assert (c["physical"], c["projected"], c["available_capacity"], c["physical_pct"]) == (
        "300.0000", "300.0000", "700.0000", "30.00")


def test_cubic_metre_calculation(client, env, db):
    env.blr_wh.capacity_unit, env.blr_wh.capacity_total = CapacityUnit.CUBIC_METERS, Decimal(10)
    db.commit()
    receive(client, env, 150, loc=env.blr_wh.id)  # 150 x 0.01 m3
    c = cap(client, env, env.blr_wh.id)
    assert (c["unit"], c["physical"], c["physical_pct"]) == ("cubic_meters", "1.500000", "15.00")


def test_whole_pallet_calculation(client, env, db):
    env.blr_wh.capacity_unit, env.blr_wh.capacity_total = CapacityUnit.PALLET_SLOTS, Decimal(10)
    db.commit()
    receive(client, env, 41, loc=env.blr_wh.id)  # 40 per pallet -> 2 whole slots
    c = cap(client, env, env.blr_wh.id)
    assert (c["physical"], c["physical_pct"]) == ("2", "20.00")
    receive(client, env, 39, loc=env.blr_wh.id)  # 80 units -> still 2 slots
    assert cap(client, env, env.blr_wh.id)["physical"] == "2"


def test_missing_sku_measurements_raise_data_quality_alert(client, env, db):
    w = env
    w.blr_wh.capacity_unit, w.blr_wh.capacity_total = CapacityUnit.CUBIC_METERS, Decimal(10)
    db.commit()
    receive(client, w, 10, sku=w.a, loc=w.blr_wh.id)
    receive(client, w, 10, sku=w.b, loc=w.blr_wh.id)  # B has no volume_m3
    c = cap(client, w, w.blr_wh.id)
    assert (c["status"], c["level"], c["missing_sku_ids"]) == ("missing_sku_data", "unknown", [w.b])
    assert c["physical"] is None and c["projected_pct"] is None  # never a "safe" made-up percentage
    [dq] = active_alerts(db, w.blr_wh.id, "capacity_data_quality")
    assert dq.details["missing_sku_ids"] == [w.b] and dq.projected_pct is None
    assert active_alerts(db, w.blr_wh.id) == []
    # correcting the SKU's measurement re-evaluates and resolves the data-quality alert
    r = client.patch(f"{API}/skus/{w.b}/measurements", headers=w.h(w.pm),
                     json={"volume_m3": "0.02", "reason": "measured in store"})
    assert r.status_code == 200, r.text
    run()
    db.refresh(dq)
    assert dq.status.value == "resolved"
    assert cap(client, w, w.blr_wh.id)["physical"] == "0.300000"


def test_unknown_capacity_exception_and_override_rules(client, env, db):
    w = env
    receive(client, w, 10, loc=w.blr_wh.id)  # BLR-WH1 has no capacity configuration
    [dq] = active_alerts(db, w.blr_wh.id, "capacity_data_quality")
    assert dq.details["reason"] == "unconfigured"
    assert cap(client, w, w.blr_wh.id)["level"] == "unknown"
    # the existing authorized override still works for unknown capacity ...
    receive(client, w, 100)
    t = client.post(f"{API}/transfers", headers=w.h(w.pm), json={
        "source_location_id": w.hyd_wh.id, "destination_location_id": w.blr_wh.id,
        "items": [{"sku_id": w.a, "quantity": 5}], "submit": True}).json()
    assert client.post(f"{API}/transfers/{t['id']}/approve", headers=w.h(w.hyd_admin), json={}).status_code == 409
    r = client.post(f"{API}/transfers/{t['id']}/approve", headers=w.h(w.hyd_admin),
                    json={"capacity_override_reason": "godown survey pending"})
    assert r.status_code == 200 and r.json()["transfer"]["capacity_status"] == "reviewed"
    # ... configuring capacity resolves the data-quality alert
    assert client.patch(f"{API}/locations/{w.blr_wh.id}", headers=w.h(w.super),
                        json={"capacity_unit": "kilograms", "capacity_total": "100"}).status_code == 200
    run()
    db.refresh(dq)
    # still unknown: the approved inbound transfer was never measured (reviewed override)
    assert dq.status.value == "open"
    client.post(f"{API}/transfers/{t['id']}/cancel", headers=w.h(w.hyd_admin), json={"reason": "redo"})
    run()
    db.refresh(dq)
    assert dq.status.value == "resolved"
    # known insufficient capacity can never be overridden
    t2 = client.post(f"{API}/transfers", headers=w.h(w.pm), json={
        "source_location_id": w.hyd_wh.id, "destination_location_id": w.blr_wh.id,
        "items": [{"sku_id": w.a, "quantity": 60}], "submit": True}).json()  # 120 kg > 100 - 20
    r = client.post(f"{API}/transfers/{t2['id']}/approve", headers=w.h(w.hyd_admin),
                    json={"capacity_override_reason": "please just allow it"})
    assert r.status_code == 409 and r.json()["detail"]["capacity"]["status"] == "insufficient"


# --- 10-12 inbound reservations -------------------------------------------------------------------------

def nums(c, *keys):
    return tuple(Decimal(c[k]) for k in keys)


FLOW = ("physical", "inbound_in_transit", "inbound_reserved", "projected")


def _transfer_to_blr(client, w, qty):
    t = client.post(f"{API}/transfers", headers=w.h(w.pm), json={
        "source_location_id": w.hyd_wh.id, "destination_location_id": w.blr_wh.id,
        "items": [{"sku_id": w.a, "quantity": qty}], "submit": True}).json()
    r = client.post(f"{API}/transfers/{t['id']}/approve", headers=w.h(w.hyd_admin), json={})
    assert r.status_code == 200, r.text
    run()
    return t["id"]


def test_inbound_reservation_cancel_and_receipt_without_double_counting(client, env, db):
    w = env
    w.blr_wh.capacity_unit, w.blr_wh.capacity_total = CapacityUnit.KILOGRAMS, Decimal(1000)
    db.commit()
    receive(client, w, 300)
    tid = _transfer_to_blr(client, w, 100)  # 200 kg held at BLR
    c = cap(client, w, w.blr_wh.id)
    assert nums(c, *FLOW) == (0, 0, 200, 200)
    # 11: cancellation releases the hold
    client.post(f"{API}/transfers/{tid}/cancel", headers=w.h(w.hyd_admin), json={"reason": "not needed"})
    run()
    c = cap(client, w, w.blr_wh.id)
    assert nums(c, "inbound_reserved", "projected") == (0, 0)
    # 12: approve -> dispatch -> receive: the same 200 kg is counted once at every step
    tid = _transfer_to_blr(client, w, 100)
    client.post(f"{API}/transfers/{tid}/ready", headers=w.h(w.hyd_wm))
    s = client.post(f"{API}/transfers/{tid}/dispatch", headers=w.h(w.hyd_wm, "disp-cap-000001"), json={}).json()
    run()
    c = cap(client, w, w.blr_wh.id)
    assert nums(c, *FLOW) == (0, 200, 0, 200)
    r = client.post(f"{API}/shipments/{s['id']}/receipts", headers=w.h(w.blr_wm, "rcv-cap-000001"),
                    json={"lines": [{"sku_id": w.a, "received_quantity": 100}]})
    assert r.status_code == 201
    run()
    c = cap(client, w, w.blr_wh.id)
    assert nums(c, *FLOW) == (200, 0, 0, 200)
    assert Decimal(cap(client, w)["physical"]) == 400  # source dropped by the same 200 kg


# --- 13-15 lifecycle -----------------------------------------------------------------------------------

def test_duplicate_events_do_not_duplicate_alerts_or_notifications(client, env, db):
    w = env
    receive(client, w, 400)
    [a] = active_alerts(db, w.hyd_wh.id)
    before = notified(db, a.id)
    for _ in range(3):  # repeated evaluation events for the same state
        with SessionLocal() as s:
            outbox.enqueue_capacity(s, w.org.id, w.hyd_wh.id, {"type": "replay"})
            s.commit()
    run()
    with SessionLocal() as s:  # a replayed notification event (same dedup key) is ignored by the outbox ...
        outbox.enqueue_unique(s, w.org.id, outbox.TOPIC_NOTIFY, f"alert:{a.id}:created:warning:0",
                              {"alert_id": a.id, "severity": "warning", "event": "created",
                               "dedup_key": f"alert:{a.id}:created:warning:0"})
        s.commit()
        # ... and a handler re-run (e.g. after a crash before marking DONE) delivers nothing twice
        alerts.handle_notification_event(s, w.org.id, {"alert_id": a.id, "severity": "warning", "event": "created",
                                                       "dedup_key": f"alert:{a.id}:created:warning:0"})
        s.commit()
    run()
    assert len(active_alerts(db, w.hyd_wh.id)) == 1
    assert notified(db, a.id) == before and len(before) == 2
    assert db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.topic == outbox.TOPIC_NOTIFY)) == 1


def test_warning_escalates_to_critical(client, env, db):
    w = env
    receive(client, w, 400)
    [a] = active_alerts(db, w.hyd_wh.id)
    assert client.post(f"{API}/alerts/{a.id}/acknowledge", headers=w.h(w.hyd_wm)).status_code == 200
    receive(client, w, 50)  # 900 kg
    [b] = active_alerts(db, w.hyd_wh.id)
    assert b.id == a.id
    assert (b.severity.value, b.status.value, b.escalation_count, b.acknowledged_by) == ("critical", "open", 1, None)
    assert b.escalated_at is not None
    # escalation notified the wider critical audience
    assert {w.hyd_admin.id, w.hyd_lm.id} <= set(notified(db, a.id))


def test_alert_resolves_with_hysteresis(client, env, db):
    w = env
    receive(client, w, 400)  # 80%
    [a] = active_alerts(db, w.hyd_wh.id)
    adjust(client, w, -5)    # 79%: inside the 2-point band -> stays open (no flapping)
    db.refresh(a)
    assert a.status.value == "open" and a.projected_pct == Decimal("79.00")
    adjust(client, w, 5)     # back to 80%: still the same single alert
    assert [x.id for x in active_alerts(db, w.hyd_wh.id)] == [a.id]
    adjust(client, w, -16)   # 768 kg = 76.8% < 78 -> resolved
    db.refresh(a)
    assert a.status.value == "resolved" and a.resolved_at is not None
    receive(client, w, 16)   # crossing again later opens a NEW alert
    [b] = active_alerts(db, w.hyd_wh.id)
    assert b.id != a.id


def test_critical_deescalates_only_below_hysteresis_band(client, env, db):
    w = env
    receive(client, w, 450)  # 90%
    [a] = active_alerts(db, w.hyd_wh.id)
    adjust(client, w, -6)    # 88.8% (>= 88): still critical
    db.refresh(a)
    assert a.severity.value == "critical"
    adjust(client, w, -5)    # 87.8%: back to warning, same alert
    db.refresh(a)
    assert (a.severity.value, a.status.value) == ("warning", "open")


# --- 16-19 recipients, isolation, scope -------------------------------------------------------------------

def test_recipient_selection_by_role_and_location(client, env, db):
    w = env
    receive(client, w, 400)  # warning
    [a] = active_alerts(db, w.hyd_wh.id)
    assert notified(db, a.id) == sorted([w.hyd_wm.id, w.pm.id])
    receive(client, w, 50)   # critical
    assert notified(db, a.id) == sorted([w.hyd_wm.id, w.pm.id, w.hyd_wm.id, w.pm.id, w.hyd_admin.id, w.hyd_lm.id])
    outsiders = {w.blr_wm.id, w.blr_admin.id, w.blr_pm.id, w.super.id, w.other_super.id, w.other_wm.id}
    assert not outsiders & set(notified(db))
    # recipients see them; read acknowledgement is per user and idempotent
    mine = client.get(f"{API}/notifications?unread=true", headers=w.h(w.hyd_wm)).json()
    assert len(mine) == 2 and {n["severity"] for n in mine} == {"warning", "critical"}
    assert all(n["alert_id"] == a.id and n["location_id"] == w.hyd_wh.id for n in mine)
    r = client.post(f"{API}/notifications/{mine[0]['id']}/read", headers=w.h(w.hyd_wm))
    assert r.status_code == 200 and r.json()["read_at"]
    assert client.post(f"{API}/notifications/{mine[0]['id']}/read", headers=w.h(w.hyd_wm)).json()["read_at"] == \
        r.json()["read_at"]
    assert len(client.get(f"{API}/notifications?unread=true", headers=w.h(w.hyd_wm)).json()) == 1
    assert client.post(f"{API}/notifications/{mine[1]['id']}/read", headers=w.h(w.pm)).status_code == 404


def test_missing_recipient_records_delivery_exception(client, env, db):
    w = env
    wh2 = Location(org_id=w.org.id, region_id=w.hyd.id, type=LocationType.WAREHOUSE, code="HYD-WH2",
                   name="HYD Godown 2", city="Hyderabad", capacity_unit=CapacityUnit.KILOGRAMS,
                   capacity_total=Decimal(100))
    db.add(wh2)
    db.commit()
    receive(client, w, 40, loc=wh2.id)  # 80 kg = 80%; no warehouse/product manager covers HYD-WH2
    [a] = active_alerts(db, wh2.id)
    [ex] = db.scalars(select(NotificationDeliveryException)).all()
    assert ex.alert_id == a.id and set(ex.required_roles) == {"warehouse_manager", "product_manager"}
    assert notified(db, a.id) == [w.super.id]  # org admins told instead (never another org's)
    detail = client.get(f"{API}/alerts/{a.id}", headers=w.h(w.super)).json()
    assert detail["notifications_delivered"] == 0 and len(detail["delivery_exceptions"]) == 1
    with SessionLocal() as s:  # retry-safe: re-running the handler adds nothing
        alerts.handle_notification_event(s, w.org.id, {"alert_id": a.id, "severity": "warning", "event": "created",
                                                       "dedup_key": ex.dedup_key})
        s.commit()
    assert db.scalar(select(func.count()).select_from(NotificationDeliveryException)) == 1
    assert notified(db, a.id) == [w.super.id]


def test_cross_organization_isolation(client, env, db):
    w = env
    receive(client, w, 450)
    [a] = active_alerts(db, w.hyd_wh.id)
    for u in (w.other_super, w.other_wm):
        h = w.h(u)
        assert client.get(f"{API}/alerts/{a.id}", headers=h).status_code == 404
        assert client.get(f"{API}/alerts", headers=h).json() == []
        assert client.get(f"{API}/warehouses/{w.hyd_wh.id}/capacity", headers=h).status_code == 404
        assert client.get(f"{API}/warehouses/capacity-overview", headers=h).json() == []
        assert client.get(f"{API}/notifications", headers=h).json() == []
        assert client.post(f"{API}/alerts/{a.id}/acknowledge", headers=h).status_code in (403, 404)
    n = db.scalars(select(Notification).where(Notification.user_id == w.hyd_wm.id)).first()
    assert client.post(f"{API}/notifications/{n.id}/read", headers=w.h(w.other_super)).status_code == 404


def test_region_and_location_authorization(client, env, db):
    w = env
    w.blr_wh.capacity_unit, w.blr_wh.capacity_total = CapacityUnit.KILOGRAMS, Decimal(100)
    db.commit()
    receive(client, w, 450)
    receive(client, w, 45, loc=w.blr_wh.id)
    [hyd_alert], [blr_alert] = active_alerts(db, w.hyd_wh.id), active_alerts(db, w.blr_wh.id)
    assert client.get(f"{API}/alerts/{hyd_alert.id}", headers=w.h(w.blr_wm)).status_code == 404
    assert client.post(f"{API}/alerts/{hyd_alert.id}/acknowledge", headers=w.h(w.blr_wm)).status_code == 404
    assert [x["id"] for x in client.get(f"{API}/alerts", headers=w.h(w.blr_wm)).json()] == [blr_alert.id]
    assert [x["code"] for x in client.get(f"{API}/warehouses/capacity-overview",
                                          headers=w.h(w.hyd_admin)).json()] == ["HYD-WH1"]
    assert {x["code"] for x in client.get(f"{API}/warehouses/capacity-overview",
                                          headers=w.h(w.super)).json()} == {"HYD-WH1", "BLR-WH1"}
    assert client.get(f"{API}/warehouses/{w.hyd_wh.id}/capacity", headers=w.h(w.blr_admin)).status_code == 404
    driver = w.user(Role.DRIVER, locations=[w.hyd_wh])
    db.commit()
    assert client.get(f"{API}/alerts", headers=w.h(driver)).status_code == 403
    assert client.post(f"{API}/alerts/{blr_alert.id}/acknowledge", headers=w.h(w.blr_wm)).status_code == 200
    assert client.post(f"{API}/alerts/{blr_alert.id}/acknowledge", headers=w.h(w.blr_wm)).status_code == 409


# --- 25-27 concurrency and outbox ---------------------------------------------------------------------------

def _parallel(n, fn):
    results, barrier = [], threading.Barrier(n)

    def go(i):
        barrier.wait()
        results.append(fn(i))
    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_simultaneous_capacity_reservations_never_overallocate(client, env, db):
    from fastapi.testclient import TestClient

    from app.main import app
    w = env
    w.blr_wh.capacity_unit, w.blr_wh.capacity_total = CapacityUnit.KILOGRAMS, Decimal(100)
    db.commit()
    receive(client, w, 300)
    ids = [client.post(f"{API}/transfers", headers=w.h(w.pm), json={
        "source_location_id": w.hyd_wh.id, "destination_location_id": w.blr_wh.id,
        "items": [{"sku_id": w.a, "quantity": 20}], "submit": True}).json()["id"] for _ in range(6)]  # 40 kg each
    h = w.h(w.hyd_admin)

    def approve(i):
        with TestClient(app) as c:
            return c.post(f"{API}/transfers/{ids[i]}/approve", headers=h, json={}).status_code
    results = _parallel(6, approve)
    assert results.count(200) == 2 and results.count(409) == 4  # 2 x 40 kg fit in 100 kg
    run()
    c = cap(client, w, w.blr_wh.id)
    assert Decimal(c["inbound_reserved"]) == 80 and Decimal(c["projected"]) <= 100
    [a] = active_alerts(db, w.blr_wh.id)  # 80% projected from inbound holds alone
    assert a.severity.value == "warning"


def test_concurrent_alert_evaluations(client, env, db):
    w = env
    with SessionLocal() as s:  # put the godown at 90% without running the worker
        from app.services.inventory import MovementRequest, apply_movement
        from app.models import MovementType, User
        actor = s.get(User, w.super.id)
        apply_movement(s, actor, MovementRequest(location_id=w.hyd_wh.id, sku_id=w.a, type=MovementType.RECEIPT,
                                                 on_hand_delta=450), "conc-eval-0001")
        s.commit()

    def evaluate(_):
        with SessionLocal() as s:
            alerts.evaluate_location(s, w.org.id, w.hyd_wh.id, {"type": "test"})
            s.commit()
        return True
    assert all(_parallel(8, evaluate))
    run()
    assert len(active_alerts(db, w.hyd_wh.id)) == 1
    [a] = active_alerts(db, w.hyd_wh.id)
    assert db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.topic == outbox.TOPIC_NOTIFY)) == 1
    assert len(notified(db, a.id)) == 4  # wm, pm, regional admin, logistics manager - once each


def test_outbox_retry_backoff_dead_letter_and_lease(client, env, db, monkeypatch):
    w = env
    calls = {"n": 0}
    real = outbox.handlers

    def flaky():
        table = real()
        original = table[outbox.TOPIC_CAPACITY]

        def handler(s, org_id, payload):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RuntimeError("worker crashed")
            original(s, org_id, payload)
        return {**table, outbox.TOPIC_CAPACITY: handler}
    monkeypatch.setattr(outbox, "handlers", flaky)

    r = client.post(f"{API}/inventory/receipts", headers=w.h(w.super, "rcv-retry-0001"),
                    json={"location_id": w.hyd_wh.id, "sku_id": w.a, "quantity": 400})
    assert r.status_code == 201
    [e] = db.scalars(select(OutboxEvent)).all()  # written in the same transaction as the receipt
    assert e.status == OutboxStatus.PENDING
    assert outbox.run_once(SessionLocal) == {"processed": 0, "failed": 1}
    db.refresh(e)
    assert (e.status, e.attempts, "worker crashed" in e.last_error) == (OutboxStatus.PENDING, 1, True)
    assert e.available_at > utcnow()            # backoff: not retried immediately
    assert outbox.run_once(SessionLocal) == {"processed": 0, "failed": 0}
    db.execute(update(OutboxEvent).values(available_at=utcnow() - timedelta(seconds=1)))
    db.commit()
    outbox.run_once(SessionLocal)               # second failure
    db.execute(update(OutboxEvent).values(available_at=utcnow() - timedelta(seconds=1)))
    db.commit()
    assert outbox.run_once(SessionLocal)["processed"] == 1  # third attempt succeeds
    db.refresh(e)
    assert (e.status, e.attempts, e.last_error) == (OutboxStatus.DONE, 3, None)
    assert len(active_alerts(db, w.hyd_wh.id)) == 1
    run()
    assert len(notified(db)) == 2               # the notification event queued by the evaluation was delivered

    # dead letter after MAX_ATTEMPTS
    monkeypatch.setattr(outbox, "handlers", lambda: {outbox.TOPIC_CAPACITY: lambda *a: 1 / 0})
    with SessionLocal() as s:
        outbox.enqueue_capacity(s, w.org.id, w.hyd_wh.id, {"type": "test"})
        s.commit()
    for _ in range(outbox.MAX_ATTEMPTS):
        db.execute(update(OutboxEvent).where(OutboxEvent.status == OutboxStatus.PENDING)
                   .values(available_at=utcnow() - timedelta(seconds=1)))
        db.commit()
        outbox.run_once(SessionLocal)
    dead = db.scalars(select(OutboxEvent).where(OutboxEvent.status == OutboxStatus.DEAD)).all()
    assert len(dead) == 1 and dead[0].attempts == outbox.MAX_ATTEMPTS

    # an event stuck in PROCESSING (worker died) is reclaimed once its lease expires
    monkeypatch.setattr(outbox, "handlers", real)
    with SessionLocal() as s:
        s.add(OutboxEvent(org_id=w.org.id, topic=outbox.TOPIC_CAPACITY, status=OutboxStatus.PROCESSING,
                          attempts=1, locked_until=utcnow() - timedelta(seconds=5),
                          payload={"location_id": w.hyd_wh.id, "trigger": {"type": "lease"}}))
        s.commit()
    assert outbox.run_once(SessionLocal)["processed"] == 1


def test_rolled_back_stock_change_leaves_no_event(client, env, db):
    w = env
    r = client.post(f"{API}/inventory/reservations", headers=w.h(w.hyd_wm, "resv-none-0001"),
                    json={"location_id": w.hyd_wh.id, "sku_id": w.a, "quantity": 5})
    assert r.status_code == 409  # nothing on hand
    assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 0
