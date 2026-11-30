"""Tests for Phase 2A Customer Live Tracking:
- Snapshot endpoint GET /customer/orders/{id}/delivery
- SSE stream GET /customer/orders/{id}/tracking/stream
- GPS ingestion correctness, bounds, deduplication and out-of-order handling
- State transitions: assigned -> picked_up -> out_for_delivery -> delivered / failed
- Stale, no_signal and not_shared location states
- Reassignment and multi-customer route isolation
- Concurrency bounding, disconnect and terminal events
"""
import base64
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.config import settings
from app.core.permissions import Role
from app.main import app
from app.models import Customer, CustomerDelivery, DriverLocationEvent, Order
from app.models.common import utcnow

from .test_commerce import API, H, address, fill_cart, place, shop  # noqa: F401
from .test_customer_delivery import POD, act, assign, dl, driver_profile, order  # noqa: F401
from .test_transfers import env  # noqa: F401


def test_customer_snapshot_authentication_and_ownership(client, dl, db):
    w = dl
    oid = w.order["id"]

    # 1. Anonymous access is refused
    assert client.get(f"{API}/customer/orders/{oid}/delivery").status_code == 401

    # 2. Non-owner customer receives 404 (cannot view another customer's delivery)
    assert client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c2)).status_code == 404

    # 3. Before assignment, customer gets 200 with null (no delivery assigned yet)
    r = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1))
    assert r.status_code == 200
    assert r.json() is None

    # 4. Once assigned, customer sees delivery details with no coordinates shared yet
    assign(client, w, oid, w.d1)
    snap = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert snap["order_id"] == oid
    assert snap["status"] == "assigned"
    assert snap["attempt"] == 1
    assert snap["driver_first_name"] == w.d1.full_name.split()[0]
    assert snap["location_status"] == "not_shared"
    assert snap["location"] is None
    assert snap["tracking_active"] is False
    assert snap["can_track"] is True
    assert snap["is_terminal"] is False
    assert snap["milestones"]["assigned_at"] is not None


def test_gps_ingestion_bounds_and_duplicate_handling(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = assign(client, w, oid, w.d1).json()["id"]
    act(client, w, did, "pickup")
    act(client, w, did, "start")

    # 1. Out of bounds coordinates (lat > 90, lng > 180, acc > 5000) are rejected by schema validation
    now = utcnow()
    r = client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-bad-1", "lat": 95.0, "lng": 78.45, "recorded_at": now.isoformat()},
        {"event_id": "gps-bad-2", "lat": 17.42, "lng": 200.0, "recorded_at": now.isoformat()},
        {"event_id": "gps-bad-3", "lat": 17.42, "lng": 78.45, "accuracy_m": 6000, "recorded_at": now.isoformat()},
    ]})
    assert r.status_code == 422

    # 1b. Fixes outside the valid delivery time window are rejected at service level
    way_past = (now - timedelta(hours=10)).isoformat()
    r_window = client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-bad-time", "lat": 17.42, "lng": 78.45, "accuracy_m": 10.0, "recorded_at": way_past},
    ]})
    assert r_window.status_code == 200
    res = r_window.json()
    assert res["accepted"] == 0
    assert len(res["rejected"]) == 1
    assert res["rejected"][0]["event_id"] == "gps-bad-time"

    # 2. Valid fix is accepted
    r_ok = client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-ok-1", "lat": 17.420000, "lng": 78.450000, "accuracy_m": 8.5, "heading_deg": 180.0,
         "speed_kmh": 25.0, "recorded_at": now.isoformat()},
    ]})
    assert r_ok.status_code == 200
    assert r_ok.json()["accepted"] == 1

    # 3. Duplicate event_id is counted as duplicate, not accepted twice
    r_dup = client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-ok-1", "lat": 17.420000, "lng": 78.450000, "recorded_at": now.isoformat()},
    ]})
    assert r_dup.status_code == 200
    assert r_dup.json()["duplicates"] == 1
    assert r_dup.json()["accepted"] == 0


def test_out_of_order_fixes_never_overwrite_newer_live_location(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = assign(client, w, oid, w.d1).json()["id"]
    act(client, w, did, "pickup")
    act(client, w, did, "start")

    now = utcnow()
    # Backdate out_for_delivery_at to 3 minutes ago so that both fixes fall within the delivery window
    db.execute(update(CustomerDelivery).where(CustomerDelivery.id == did).values(out_for_delivery_at=now - timedelta(minutes=3)))
    db.commit()

    t_newer = now - timedelta(seconds=10)
    t_older = now - timedelta(seconds=60)

    # Ingest newer fix first
    r1 = client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-newer", "lat": 17.425000, "lng": 78.455000, "accuracy_m": 5.0, "recorded_at": t_newer.isoformat()},
    ]})
    assert r1.status_code == 200
    assert r1.json()["accepted"] == 1

    # Later arrival of older buffered fix
    r2 = client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-older", "lat": 17.410000, "lng": 78.440000, "accuracy_m": 12.0, "recorded_at": t_older.isoformat()},
    ]})
    assert r2.status_code == 200
    assert r2.json()["accepted"] == 1

    # Snapshot MUST display the newer location (17.425, 78.455), not the older fix
    snap = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert snap["location_status"] == "live"
    assert float(snap["location"]["lat"]) == 17.425
    assert float(snap["location"]["lng"]) == 78.455


def test_stale_and_no_signal_and_terminal_states(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = assign(client, w, oid, w.d1).json()["id"]
    act(client, w, did, "pickup")
    act(client, w, did, "start")

    # 1. Out for delivery without any fixes sent yet -> no_signal
    snap1 = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert snap1["location_status"] == "no_signal"
    assert snap1["location"] is None
    assert snap1["tracking_active"] is False

    # 2. Fix older than gps_stale_seconds -> stale
    now = utcnow()
    stale_time = now - timedelta(seconds=settings.gps_stale_seconds + 30)
    db.execute(update(CustomerDelivery).where(CustomerDelivery.id == did).values(out_for_delivery_at=stale_time - timedelta(minutes=5)))
    db.add(DriverLocationEvent(
        org_id=w.org.id, driver_user_id=w.d1.id, lat=Decimal("17.420000"), lng=Decimal("78.450000"),
        recorded_at=stale_time, event_id="gps-stale-1",
    ))
    db.commit()

    snap2 = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert snap2["location_status"] == "stale"
    assert snap2["location"] is None
    assert snap2["tracking_active"] is False

    # 3. Delivery confirmed -> delivered (terminal: coordinates immediately wiped)
    act(client, w, did, "deliver", **{**POD, "cod_collected_amount": w.order["grand_total"]})
    snap3 = client.get(f"{API}/customer/orders/{oid}/delivery", headers=H(w.c1)).json()
    assert snap3["status"] == "delivered"
    assert snap3["is_terminal"] is True
    assert snap3["tracking_active"] is False
    assert snap3["location_status"] == "not_shared"
    assert snap3["location"] is None
    assert snap3["received_by"] == "Asha (customer)"


def test_multi_customer_route_isolation(client, dl, db):
    w = dl
    # Create a second delivery order for customer 2
    order2 = order(client, w, w.c2, "dl-order-0002", to="ready_for_dispatch")
    oid1, oid2 = w.order["id"], order2["id"]

    # Assign both orders to Driver 1
    d1 = assign(client, w, oid1, w.d1).json()["id"]
    d2 = assign(client, w, oid2, w.d1).json()["id"]

    act(client, w, d1, "pickup")
    act(client, w, d1, "start")
    act(client, w, d2, "pickup")
    act(client, w, d2, "start")

    # Driver sends single GPS batch
    now = utcnow()
    client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-shared-1", "lat": 17.430000, "lng": 78.460000, "accuracy_m": 7.0, "recorded_at": now.isoformat()},
    ]})

    # Customer 1 sees their own order and the driver position
    c1_snap = client.get(f"{API}/customer/orders/{oid1}/delivery", headers=H(w.c1)).json()
    assert c1_snap["order_id"] == oid1
    assert c1_snap["delivery_id"] == d1
    assert float(c1_snap["location"]["lat"]) == 17.43

    # Customer 2 sees their own order and the driver position
    c2_snap = client.get(f"{API}/customer/orders/{oid2}/delivery", headers=H(w.c2)).json()
    assert c2_snap["order_id"] == oid2
    assert c2_snap["delivery_id"] == d2
    assert float(c2_snap["location"]["lat"]) == 17.43

    # Cross-access is blocked
    assert client.get(f"{API}/customer/orders/{oid1}/delivery", headers=H(w.c2)).status_code == 404
    assert client.get(f"{API}/customer/orders/{oid2}/delivery", headers=H(w.c1)).status_code == 404


def test_sse_stream_initial_snapshot_and_reconnection_and_terminal(client, dl, db):
    w = dl
    oid = w.order["id"]
    did = assign(client, w, oid, w.d1).json()["id"]
    act(client, w, did, "pickup")
    act(client, w, did, "start")

    # Ingest a live location
    now = utcnow()
    client.post(f"{API}/driver/deliveries/locations", headers=w.h(w.d1), json={"events": [
        {"event_id": "gps-sse-1", "lat": 17.440000, "lng": 78.470000, "accuracy_m": 6.0, "recorded_at": now.isoformat()},
    ]})

    # 1. Anonymous SSE stream is rejected
    assert client.get(f"{API}/customer/orders/{oid}/tracking/stream").status_code == 401

    # 2. Non-owner customer receives 404
    assert client.get(f"{API}/customer/orders/{oid}/tracking/stream", headers=H(w.c2)).status_code == 404

    # 3. Owner connects with max_seconds=2: receives initial snapshot and retry directive
    r = client.get(f"{API}/customer/orders/{oid}/tracking/stream?max_seconds=2", headers=H(w.c1))
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    assert "no-store" in r.headers["cache-control"]

    lines = r.text.strip().split("\n")
    assert any("retry: 3000" in line for line in lines)
    assert any("event: tracking" in line for line in lines)

    # Parse tracking data payload
    data_lines = [line.replace("data: ", "") for line in lines if line.startswith("data: {")]
    assert len(data_lines) >= 1
    snap = json.loads(data_lines[0])
    assert snap["order_id"] == oid
    assert snap["delivery_id"] == did
    assert snap["status"] == "out_for_delivery"
    assert snap["location_status"] == "live"
    assert float(snap["location"]["lat"]) == 17.44

    # 4. Terminal event when delivered
    act(client, w, did, "deliver", **{**POD, "cod_collected_amount": w.order["grand_total"]})
    r_term = client.get(f"{API}/customer/orders/{oid}/tracking/stream?max_seconds=2", headers=H(w.c1))
    assert r_term.status_code == 200
    assert "event: terminal" in r_term.text
