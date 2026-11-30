"""Driver app API: profile, own trips with route and manifest, pickup, pause / resume, idempotent offline replays,
driver notifications, and the driver security model (identity, tenant isolation, trip ownership, no admin APIs)."""
import base64

from sqlalchemy import update

from app.core.permissions import Role
from app.core.security import create_customer_token
from app.main import app
from app.models import DriverProfile, Location, User

from .test_fleet import approved, assign_d, assign_v, driver, f, vehicle  # noqa: F401
from .test_tracking import PNG, ev, gps, trip  # noqa: F401
from .test_transfers import env  # noqa: F401

API = "/api/v1"


def d(client, w, path, user=None, method="GET", **kw):
    return client.request(method, f"{API}/driver{path}", headers=w.h(user or w.d1, kw.pop("key", None)), **kw)


def test_profile_and_assignment_notifications(client, trip):  # noqa: F811
    w = trip
    me = d(client, w, "/me").json()
    assert (me["driver_code"], me["license_number"], me["license_status"], me["active_trip_id"]) == ("DRV-001", "TS0920190001234", "valid", w.trip["id"])
    assert me["home_location"]["name"] == "HYD Godown 1" and me["organization"]["code"] == "DM"
    titles = [n["title"] for n in client.get(f"{API}/notifications", headers=w.h(w.d1)).json()]
    assert "New delivery assigned" in titles and "Shipment dispatched: ready to start" in titles
    assert client.get(f"{API}/notifications", headers=w.h(w.d2)).json() == []           # nothing for other drivers


def test_driver_sees_own_trips_with_route_and_manifest_only(client, trip, db):  # noqa: F811
    w = trip
    db.execute(update(Location).where(Location.id == w.blr_wh.id).values(latitude=12.97, longitude=77.59, address="Peenya Phase 2"))
    db.commit()
    [t] = d(client, w, "/trips").json()
    assert (t["id"], t["status"], t["source"]["name"], t["destination"]["city"]) == (w.trip["id"], "ready", "HYD Godown 1", "Bengaluru")
    assert t["destination"]["lat"] == "12.970000" and t["destination"]["address"] == "Peenya Phase 2"
    assert (t["item_count"], t["total_units"], t["pickup_confirmed"], t["paused"]) == (2, 15, False, False)
    detail = d(client, w, f"/trips/{w.trip['id']}").json()
    assert sorted((i["quantity"]) for i in detail["items"]) == [5, 10]
    assert [m["milestone"] for m in detail["milestones"]] == ["dispatch_confirmed"]
    assert d(client, w, "/trips?scope=history").json() == []
    # another driver, another org, staff and customers get nothing
    assert d(client, w, "/trips", user=w.d2).json() == []
    assert d(client, w, f"/trips/{w.trip['id']}", user=w.d2).status_code == 404
    other = w.user(Role.DRIVER, org=w.other_org)
    db.commit()
    assert d(client, w, f"/trips/{w.trip['id']}", user=other).status_code == 404
    assert d(client, w, "/trips", user=w.lm).status_code == 403
    assert d(client, w, "/me", user=w.super).status_code == 403
    cust = {"Authorization": f"Bearer {create_customer_token(1, w.org.id, 0)}"}
    assert client.get(f"{API}/driver/me", headers=cust).status_code == 401


def test_pickup_pause_resume_and_gps_through_a_trip(client, trip):  # noqa: F811
    w = trip
    tid = w.trip["id"]
    assert d(client, w, f"/trips/{tid}/pause", method="POST", key="pause-key-0001", json={}).status_code == 409   # not started
    r = d(client, w, f"/trips/{tid}/pickup", method="POST", json={"note": "2 pallets, sealed"})
    assert r.status_code == 200 and r.json()["pickup_confirmed"] is True
    assert d(client, w, f"/trips/{tid}/pickup", method="POST", json={}).status_code == 200                          # once; repeat is a no-op
    assert client.post(f"{API}/trips/{tid}/start", headers=w.h(w.d1)).json()["status"] == "in_progress"
    assert gps(client, w, [ev(1)]).json()["accepted"] == 1
    p1 = d(client, w, f"/trips/{tid}/pause", method="POST", key="pause-key-0001", json={"reason": "fuel"})
    assert p1.status_code == 200 and p1.json()["paused"] is True
    assert d(client, w, f"/trips/{tid}/pause", method="POST", key="pause-key-0001", json={"reason": "fuel"}).status_code == 200  # replay
    assert d(client, w, f"/trips/{tid}/pause", method="POST", key="pause-key-0002", json={}).status_code == 409    # already paused
    assert d(client, w, f"/trips/{tid}/pause", method="POST", key="pause-key-0003", json={}, user=w.d2).status_code == 404
    assert d(client, w, f"/trips/{tid}/resume", method="POST", key="resume-key-001").json()["paused"] is False
    assert d(client, w, f"/trips/{tid}/resume", method="POST", key="resume-key-001").status_code == 200            # replay
    assert d(client, w, f"/trips/{tid}/pause", method="POST", key="pause-key-0004", json={}).json()["paused"] is True  # pauses repeat
    assert d(client, w, f"/trips/{tid}/resume", method="POST", key="resume-key-002").json()["paused"] is False
    # offline buffer replayed: already-stored fixes are duplicates, new ones accepted, nothing doubled
    out = gps(client, w, [ev(1), ev(2), ev(3)]).json()
    assert (out["accepted"], out["duplicates"]) == (2, 1)
    assert gps(client, w, [ev(9)], user=w.d2).status_code == 409                                                    # not their trip
    names = [m["milestone"] for m in d(client, w, f"/trips/{tid}").json()["milestones"]]
    assert names.count("trip_paused") == 2 and names.count("trip_resumed") == 2 and "pickup_confirmed" in names


def test_failed_delivery_report_is_idempotent_and_owned(client, trip):  # noqa: F811
    w = trip
    tid = w.trip["id"]
    client.post(f"{API}/trips/{tid}/start", headers=w.h(w.d1))
    body = {"kind": "refused", "note": "Receiving bay closed, nobody to sign"}
    r1 = client.post(f"{API}/trips/{tid}/exceptions", headers=w.h(w.d1, "exc-key-00001"), json=body)
    r2 = client.post(f"{API}/trips/{tid}/exceptions", headers=w.h(w.d1, "exc-key-00001"), json=body)
    assert (r1.status_code, r2.status_code) == (201, 200) and r1.json()["id"] == r2.json()["id"]
    assert client.post(f"{API}/trips/{tid}/exceptions", headers=w.h(w.d1, "exc-key-00001"), json={**body, "note": "different"}).status_code == 409
    assert client.post(f"{API}/trips/{tid}/exceptions", headers=w.h(w.d2, "exc-key-00002"), json=body).status_code == 404
    t = d(client, w, f"/trips/{tid}").json()
    assert t["status"] == "exception" and len(t["exceptions"]) == 1 and t["open_exceptions"] == 1


def test_delivery_with_photo_and_signature_then_history(client, trip):  # noqa: F811
    w = trip
    tid = w.trip["id"]
    client.post(f"{API}/trips/{tid}/start", headers=w.h(w.d1))
    client.post(f"{API}/trips/{tid}/arrive", headers=w.h(w.d1))
    pod = {"recipient_name": "Bala Warehouse", "recipient_designation": "Store keeper", "lat": "12.970000", "lng": "77.590000",
           "photo_base64": base64.b64encode(PNG).decode(), "photo_content_type": "image/png",
           "signature_base64": base64.b64encode(PNG).decode(), "signature_content_type": "image/png"}
    assert client.post(f"{API}/trips/{tid}/delivery", headers=w.h(w.d1, "pod-drv-00001"), json=pod).status_code == 201
    t = d(client, w, f"/trips/{tid}").json()
    assert t["delivery_confirmed"] and t["delivery"]["has_photo"] and t["delivery"]["has_signature"]
    assert t["status"] == "arrived"                                    # completes after the receiver's goods receipt
    client.post(f"{API}/shipments/{w.ship['id']}/receipts", headers=w.h(w.blr_wm, "rcv-drv-00001"), json={"lines": [
        {"sku_id": w.s1, "received_quantity": 10}, {"sku_id": w.s2, "received_quantity": 5}]})
    assert d(client, w, "/trips").json() == []
    [h] = d(client, w, "/trips?scope=history").json()
    assert h["status"] == "completed" and h["delivery_confirmed"]
    assert d(client, w, "/me").json()["active_trip_id"] is None


def test_driver_reaches_no_admin_api(client, trip, db):  # noqa: F811
    """Every parameterless GET in the API with a driver token: only the driver's own surfaces answer 200."""
    w = trip
    allowed = {"/api/v1/driver/me", "/api/v1/driver/trips", "/api/v1/driver/deliveries", "/api/v1/driver/mobile-runs", "/api/v1/trips", "/api/v1/notifications", "/api/v1/auth/me",
               "/api/v1/auth/mfa", "/health", "/health/ready"}
    leaks, checked = [], 0
    # every GET route from the OpenAPI document (app.routes does not list routers included into the app here)
    for path, ops in app.openapi()["paths"].items():
        if "get" not in ops or "{" in path or path.startswith(("/api/v1/shop", "/api/v1/customer", "/api/v1/pharmacy/catalog")) or path == "/api/v1/tracking/stream":
            continue
        checked += 1
        code = client.get(path, headers=w.h(w.d1)).status_code
        if code == 200 and path not in allowed:
            leaks.append(path)
    assert checked > 80                                       # the sweep really covered the API
    assert leaks == []
    # the allowed list endpoints only ever contain the driver's own data
    assert [t["id"] for t in client.get(f"{API}/trips", headers=w.h(w.d1)).json()] == [w.trip["id"]]
    assert client.get(f"{API}/trips", headers=w.h(w.d2)).json() == []
    assert client.get(f"{API}/reports/exports", headers=w.h(w.d1)).status_code == 403
    # staff-only actions on the driver's own trip are refused
    tid = w.trip["id"]
    assert client.post(f"{API}/trips/{tid}/cancel", headers=w.h(w.d1), json={"reason": "not mine to cancel"}).status_code == 403
    assert client.post(f"{API}/trips/{tid}/complete", headers=w.h(w.d1)).status_code == 403
    assert client.get(f"{API}/trips/{tid}/locations", headers=w.h(w.d1)).status_code == 200      # own track only
    assert client.get(f"{API}/drivers", headers=w.h(w.d1)).status_code == 403
    # a deactivated driver is locked out at once
    db.execute(update(User).where(User.id == w.d1.id).values(is_active=False))
    db.commit()
    assert d(client, w, "/me").status_code == 401


def test_profileless_driver_and_reassignment_notice(client, f, db):  # noqa: F811
    w = f
    me = d(client, w, "/me", user=w.d2).json()
    assert me["has_profile"] is False and me["active_trip_id"] is None
    w.vid = vehicle(client, w).json()["id"]
    did1 = driver(client, w, w.d1.id).json()["id"]
    did2 = driver(client, w, w.d2.id, code="DRV-002", lic="TS0920190009999").json()["id"]
    tid = approved(client, w)
    assign_v(client, w, tid, w.vid)
    assign_d(client, w, tid, did1)
    assign_d(client, w, tid, did2)
    assert "Delivery reassigned" in [n["title"] for n in client.get(f"{API}/notifications", headers=w.h(w.d1)).json()]
    assert "New delivery assigned" in [n["title"] for n in client.get(f"{API}/notifications", headers=w.h(w.d2)).json()]
    assert db.get(DriverProfile, did1).availability.value == "available"
