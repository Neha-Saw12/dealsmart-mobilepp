"""Phase 6B: trips, GPS, live stream, milestones, proof of delivery, exceptions, retention. Real PostgreSQL."""
import base64
import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app.core.config import settings
from app.core.db import SessionLocal
from app.main import app
from app.models import TransferStatus, Trip, TripLocationEvent, TripMilestone
from app.models.common import utcnow
from app.services import tracking

from .test_fleet import approved, assign_d, assign_v, driver, f, vehicle  # noqa: F401
from .test_transfers import env  # noqa: F401

API = "/api/v1"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def now_iso(delta_s: int = 0) -> str:
    return (utcnow() + timedelta(seconds=delta_s)).isoformat()


@pytest.fixture
def trip(f, client):  # noqa: F811
    """Booked (vehicle + driver d1), dispatched shipment -> READY trip."""
    w = f
    w.vid = vehicle(client, w).json()["id"]
    w.did = driver(client, w, w.d1.id).json()["id"]
    w.tid = approved(client, w)
    assert assign_v(client, w, w.tid, w.vid).status_code == 200
    assert assign_d(client, w, w.tid, w.did).status_code == 200
    client.post(f"{API}/transfers/{w.tid}/ready", headers=w.h(w.hyd_wm))
    w.ship = client.post(f"{API}/transfers/{w.tid}/dispatch", headers=w.h(w.hyd_wm, "disp-trk-00001"), json={}).json()
    w.trip = client.get(f"{API}/shipments/{w.ship['id']}/trip", headers=w.h(w.lm)).json()
    return w


def gps(client, w, events, user=None, trip_id=None):
    return client.post(f"{API}/tracking/driver-events", headers=w.h(user or w.d1),
                       json={"events": events, **({"trip_id": trip_id} if trip_id else {})})


def ev(i, lat=17.38, lng=78.48, at=None):
    return {"event_id": f"e-{i}", "lat": lat, "lng": lng, "accuracy_m": 8, "recorded_at": at or now_iso()}


def started(client, w):
    r = client.post(f"{API}/trips/{w.trip['id']}/start", headers=w.h(w.d1))
    assert r.status_code == 200, r.text
    return r.json()


def milestones(client, w, user=None):
    return [m["milestone"] for m in client.get(f"{API}/trips/{w.trip['id']}/milestones", headers=w.h(user or w.lm)).json()]


# 9, 10, 11: trip creation, duplicates, lifecycle integration -----------------------------------------------

def test_trip_created_at_dispatch_once(client, trip):
    w = trip
    assert (w.trip["status"], w.trip["vehicle_id"], w.trip["driver_user_id"]) == ("ready", w.vid, w.d1.id)
    assert w.trip["freshness"] == "no_signal" and w.trip["last_location"] is None
    again = client.post(f"{API}/shipments/{w.ship['id']}/trip", headers=w.h(w.lm))
    assert again.status_code == 200 and again.json()["id"] == w.trip["id"]          # no duplicate trip
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Trip)) == 1
    assert milestones(client, w) == ["dispatch_confirmed"]
    # legacy dispatch without a booked vehicle has nothing to track
    t2 = approved(client, w, items=[{"sku_id": w.s1, "quantity": 1}])
    client.post(f"{API}/transfers/{t2}/ready", headers=w.h(w.hyd_wm))
    s2 = client.post(f"{API}/transfers/{t2}/dispatch", headers=w.h(w.hyd_wm, "disp-trk-00002"), json={}).json()
    assert client.post(f"{API}/shipments/{s2['id']}/trip", headers=w.h(w.lm)).status_code == 409


# 1, 3, 4, 5, 8: GPS ingestion -----------------------------------------------------------------------------

def test_gps_ingestion_rules(client, trip):
    w = trip
    assert gps(client, w, [ev(0)]).status_code == 409                                # not departed: no tracking
    t = started(client, w)
    assert t["status"] == "in_progress" and t["actual_departure"]
    assert client.get(f"{API}/shipments/{w.ship['id']}", headers=w.h(w.lm)).json()["shipment"]["status"] == "in_transit"
    r = gps(client, w, [ev(1, at=now_iso(-60)), ev(2, lat=17.39, at=now_iso(-30))])
    assert r.status_code == 200 and (r.json()["accepted"], r.json()["duplicates"]) == (2, 0)
    assert gps(client, w, [ev(2, lat=17.39, at=now_iso(-30))]).json()["duplicates"] == 1   # resubmitted event
    older = gps(client, w, [ev(3, lat=10.0, at=now_iso(-120))]).json()              # out of order: stored, not latest
    assert older["accepted"] == 1
    cur = client.get(f"{API}/trips/{w.trip['id']}", headers=w.h(w.lm)).json()
    assert float(cur["last_location"]["lat"]) == 17.39 and cur["freshness"] == "live"
    hist = client.get(f"{API}/trips/{w.trip['id']}/locations", headers=w.h(w.lm)).json()
    assert [float(h["lat"]) for h in hist] == [10.0, 17.38, 17.39]                   # fix-time order
    assert gps(client, w, [ev(4, lat=91)]).status_code == 422                        # coordinates
    assert gps(client, w, [ev(5, lng=-181)]).status_code == 422
    bad = gps(client, w, [ev(6, at=now_iso(3600)), ev(7, at=(utcnow() - timedelta(days=5)).isoformat()),
                          {**ev(8), "recorded_at": utcnow().replace(tzinfo=None).isoformat()}]).json()
    assert bad["accepted"] == 0 and len(bad["rejected"]) == 3                        # future, too old, no timezone


def test_unauthorized_gps_senders(client, trip):
    w = trip
    started(client, w)
    assert gps(client, w, [ev(1)], user=w.d2).status_code == 409                     # driver not on this trip
    assert gps(client, w, [ev(1)], user=w.d2, trip_id=w.trip["id"]).status_code == 409   # body trip_id is not trusted
    assert gps(client, w, [ev(1)], user=w.lm).status_code == 403                     # not a driver
    assert gps(client, w, [ev(1)], trip_id=w.trip["id"] + 99).status_code == 403     # mismatched trip id
    dev = client.post(f"{API}/vehicles/{w.vid}/devices", headers=w.h(w.lm), json={"label": "Tracker A"}).json()
    assert dev["device_key"].startswith("dmdev_")
    ok = client.post(f"{API}/tracking/device-events", headers={"X-Device-Key": dev["device_key"]}, json={"events": [ev(10)]})
    assert ok.status_code == 200 and ok.json()["trip_id"] == w.trip["id"]
    assert client.post(f"{API}/tracking/device-events", headers={"X-Device-Key": "dmdev_" + "x" * 30},
                       json={"events": [ev(11)]}).status_code == 401
    other = vehicle(client, w, reg="TS10ZZ0001").json()["id"]
    dev2 = client.post(f"{API}/vehicles/{other}/devices", headers=w.h(w.lm), json={"label": "Tracker B"}).json()
    assert client.post(f"{API}/tracking/device-events", headers={"X-Device-Key": dev2["device_key"]},
                       json={"events": [ev(12)]}).status_code == 409                 # its vehicle has no trip
    assert client.post(f"{API}/tracking/synthetic-events", headers=w.h(w.super),
                       json={"trip_id": w.trip["id"], "events": [ev(13)]}).status_code == 404   # fixture disabled


def test_synthetic_fixture_is_labelled(client, trip, monkeypatch):
    w = trip
    started(client, w)
    monkeypatch.setattr(settings, "allow_synthetic_gps", True)
    r = client.post(f"{API}/tracking/synthetic-events", headers=w.h(w.lm), json={"trip_id": w.trip["id"], "events": [ev(1)]})
    assert r.status_code == 200
    assert client.get(f"{API}/trips/{w.trip['id']}", headers=w.h(w.lm)).json()["last_location"]["source"] == "synthetic"
    assert client.post(f"{API}/tracking/synthetic-events", headers=w.h(w.hyd_wm),
                       json={"trip_id": w.trip["id"], "events": [ev(2)]}).status_code == 403


# 6, 7, 13: visibility and staleness -----------------------------------------------------------------------

def test_visibility_and_staleness(client, trip, db):
    w = trip
    started(client, w)
    gps(client, w, [ev(1)])
    assert client.get(f"{API}/trips/{w.trip['id']}", headers=w.h(w.other_super)).status_code == 404
    assert client.get(f"{API}/trips", headers=w.h(w.other_super)).json() == []
    pm = client.get(f"{API}/trips/{w.trip['id']}", headers=w.h(w.pm)).json()          # transfers:read but no fleet:read
    assert pm["gps_visible"] is False and pm["last_location"] is None
    assert client.get(f"{API}/trips/{w.trip['id']}/locations", headers=w.h(w.pm)).status_code == 403
    assert client.get(f"{API}/vehicles/{w.vid}/location", headers=w.h(w.pm)).status_code == 403
    assert client.get(f"{API}/trips/{w.trip['id']}", headers=w.h(w.blr_wm)).json()["gps_visible"] is True  # destination side
    from app.core.permissions import Role
    outsider = w.user(Role.BRANCH_ADMIN, locations=[w.hyd_branch])
    db.commit()
    assert client.get(f"{API}/trips/{w.trip['id']}", headers=w.h(outsider)).status_code == 404
    assert [t["id"] for t in client.get(f"{API}/trips", headers=w.h(w.d1)).json()] == [w.trip["id"]]   # driver: own trips
    assert client.get(f"{API}/trips", headers=w.h(w.d2)).json() == []
    db.execute(update(Trip).values(last_recorded_at=utcnow() - timedelta(seconds=settings.gps_stale_seconds + 5)))
    db.commit()
    assert client.get(f"{API}/vehicles/{w.vid}/location", headers=w.h(w.lm)).json()["freshness"] == "stale"


# 14: real-time subscription --------------------------------------------------------------------------------

def test_stream_authorization_and_updates(client, trip):
    w = trip
    started(client, w)
    gps(client, w, [ev(1)])
    assert client.get(f"{API}/tracking/stream?trip_id={w.trip['id']}", headers=w.h(w.pm)).status_code == 403
    assert client.get(f"{API}/tracking/stream?trip_id={w.trip['id']}", headers=w.h(w.other_super)).status_code == 404
    with client.stream("GET", f"{API}/tracking/stream?trip_id={w.trip['id']}&max_seconds=1", headers=w.h(w.lm)) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    assert "event: trip" in body and '"freshness": "live"' in body and '"lat": "17.380000"' in body
    with client.stream("GET", f"{API}/tracking/stream?max_seconds=1", headers=w.h(w.other_super)) as r:   # fleet-wide
        assert "event: trip" not in "".join(r.iter_text())                          # other org sees nothing


def test_stream_revoked_when_access_changes(client, trip, db):
    w = trip
    started(client, w)
    h = w.h(w.lm)
    w.lm.is_active = False
    db.commit()
    assert client.get(f"{API}/tracking/stream?trip_id={w.trip['id']}", headers=h).status_code == 401   # new streams refused
    # an already-open stream re-checks on every tick: deactivate the user while it runs
    w.lm.is_active = True
    db.commit()

    def deactivate():
        with SessionLocal() as s:
            s.execute(text("UPDATE users SET is_active = false WHERE id = :i"), {"i": w.lm.id})
            s.commit()
    timer = threading.Timer(2.5, deactivate)
    timer.start()
    with client.stream("GET", f"{API}/tracking/stream?trip_id={w.trip['id']}&max_seconds=10", headers=h) as r:
        body = "".join(r.iter_text())
    timer.join()
    assert "event: trip" in body and "event: revoked" in body


# 15, 16, 17, 18: milestones, proof of delivery, discrepancy -------------------------------------------------------

def test_delivery_flow_requires_receipt(client, trip, db):
    w = trip
    started(client, w)
    gps(client, w, [ev(1)])
    tid = w.trip["id"]
    pod = {"recipient_name": "Ravi Kumar", "recipient_phone": "+91 98000 11111", "notes": "2 cartons dented",
           "discrepancy_reference": "receipt to follow", "photo_base64": base64.b64encode(PNG).decode(), "photo_content_type": "image/png"}
    assert client.post(f"{API}/trips/{tid}/delivery", headers=w.h(w.blr_wm, "pod-key-00001"), json=pod).status_code == 409  # not arrived
    arr = client.post(f"{API}/trips/{tid}/arrive", headers=w.h(w.d1)).json()
    assert arr["status"] == "arrived"
    assert client.get(f"{API}/shipments/{w.ship['id']}", headers=w.h(w.lm)).json()["shipment"]["status"] == "delivered"
    assert gps(client, w, [ev(2)]).status_code == 409                                # arrived: tracking stops
    bad = {**pod, "photo_base64": base64.b64encode(b"GIF89a" + b"0" * 20).decode()}
    assert client.post(f"{API}/trips/{tid}/delivery", headers=w.h(w.blr_wm, "pod-key-00009"), json=bad).status_code == 422
    r1 = client.post(f"{API}/trips/{tid}/delivery", headers=w.h(w.blr_wm, "pod-key-00001"), json=pod)
    assert r1.status_code == 201, r1.text
    r2 = client.post(f"{API}/trips/{tid}/delivery", headers=w.h(w.blr_wm, "pod-key-00001"), json=pod)
    assert r2.status_code == 200 and r2.json()["id"] == r1.json()["id"]               # idempotent replay
    assert client.post(f"{API}/trips/{tid}/delivery", headers=w.h(w.blr_wm, "pod-key-00002"), json=pod).status_code == 409
    assert client.post(f"{API}/trips/{tid}/delivery", headers=w.h(w.blr_wm, "pod-key-00001"),
                       json={**pod, "notes": "changed"}).status_code == 409
    # recipient details are restricted
    assert client.get(f"{API}/trips/{tid}/delivery", headers=w.h(w.pm)).json()["recipient_name"] is None
    assert client.get(f"{API}/trips/{tid}/delivery", headers=w.h(w.lm)).json()["recipient_name"] == "Ravi Kumar"
    # signed, user-bound evidence link
    fid = r1.json()["photo_file_id"]
    link = client.get(f"{API}/delivery-files/{fid}/link", headers=w.h(w.blr_wm)).json()
    got = client.get(link["url"], headers=w.h(w.blr_wm))
    assert got.status_code == 200 and got.content == PNG and got.headers["content-type"] == "image/png"
    assert client.get(link["url"], headers=w.h(w.lm)).status_code == 403             # link bound to its user
    assert client.get(f"{API}/delivery-files/{fid}/link", headers=w.h(w.pm)).status_code == 404
    # POD does not complete the trip or touch stock: goods receipt is still required
    assert client.get(f"{API}/trips/{tid}", headers=w.h(w.lm)).json()["status"] == "arrived"
    assert client.post(f"{API}/trips/{tid}/complete", headers=w.h(w.lm)).status_code == 409
    rec = client.post(f"{API}/shipments/{w.ship['id']}/receipts", headers=w.h(w.blr_wm, "rcv-trk-00001"), json={"lines": [
        {"sku_id": w.s1, "received_quantity": 8, "damaged_quantity": 2}, {"sku_id": w.s2, "received_quantity": 5}]})
    assert rec.status_code == 201
    t = client.get(f"{API}/trips/{tid}", headers=w.h(w.lm)).json()
    assert t["status"] == "completed"
    assert milestones(client, w) == ["dispatch_confirmed", "vehicle_departed", "in_transit", "arrived_at_destination",
                                     "delivery_confirmed", "goods_receipt_pending", "goods_received", "trip_completed"]
    tr = client.get(f"{API}/transfers/{w.tid}", headers=w.h(w.lm)).json()
    assert tr["status"] == TransferStatus.RECEIVED.value                               # never auto-reconciled
    with pytest.raises(Exception):                                                    # milestone history is immutable
        db.execute(text("UPDATE trip_milestones SET milestone = 'x'"))
    db.rollback()


def test_exceptions_and_resume(client, trip):
    w = trip
    started(client, w)
    tid = w.trip["id"]
    e = client.post(f"{API}/trips/{tid}/exceptions", headers=w.h(w.d1), json={"kind": "breakdown", "note": "Tyre burst near Kurnool"})
    assert e.status_code == 201
    assert client.get(f"{API}/trips/{tid}", headers=w.h(w.lm)).json()["status"] == "exception"
    assert gps(client, w, [ev(1)]).status_code == 200                                # still tracked while stranded
    assert client.post(f"{API}/delivery-exceptions/{e.json()['id']}/resolve", headers=w.h(w.d1), json={"resolution": "fixed"}).status_code == 403
    r = client.post(f"{API}/delivery-exceptions/{e.json()['id']}/resolve", headers=w.h(w.lm), json={"resolution": "Tyre replaced"})
    assert r.status_code == 200
    t = client.get(f"{API}/trips/{tid}", headers=w.h(w.lm)).json()
    assert (t["status"], t["open_exceptions"]) == ("in_progress", 0)
    assert milestones(client, w).count("delivery_exception") == 1


# 19: concurrency ---------------------------------------------------------------------------------------------------

def test_concurrent_trip_start(client, trip):
    w = trip
    h = w.h(w.d1)
    results, barrier = [], threading.Barrier(5)

    def go():
        barrier.wait()
        with TestClient(app) as c:
            results.append(c.post(f"{API}/trips/{w.trip['id']}/start", headers=h).status_code)
    th = [threading.Thread(target=go) for _ in range(5)]
    for x in th:
        x.start()
    for x in th:
        x.join()
    assert results.count(200) == 1 and results.count(409) == 4
    assert milestones(client, w).count("vehicle_departed") == 1


# 20: retention -----------------------------------------------------------------------------------------------------

def test_gps_retention_purge(client, trip, db):
    w = trip
    started(client, w)
    gps(client, w, [ev(1), ev(2, lat=17.4)])
    with SessionLocal() as s:
        assert tracking.purge(s) == 0                                                # active trip: kept
    db.execute(update(TripLocationEvent).values(recorded_at=utcnow() - timedelta(days=settings.gps_retention_days + 1)))
    db.execute(update(Trip).values(status="COMPLETED"))
    db.commit()
    with SessionLocal() as s:
        assert tracking.purge(s) == 2
        s.commit()
        assert s.scalar(select(func.count()).select_from(TripLocationEvent)) == 0
        assert s.scalar(select(Trip.last_lat)) is not None                           # last position summary stays
        assert s.scalar(select(func.count()).select_from(TripMilestone)) > 0
