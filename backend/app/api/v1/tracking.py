"""Phase 6B endpoints: trips, GPS ingestion (driver app / telematics / synthetic dev fixture), live stream,
milestones, proof of delivery, delivery exceptions and signed evidence links."""
import json
import threading
import time
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal, get_db
from app.core.config import settings
from app.core.deps import get_current_user, require_permission
from app.core.permissions import Perm
from app.models import (
    DeliveryException, DeliveryFile, DeliveryProof, Location, Shipment, Trip, TripLocationEvent, TripMilestone,
    TripStatus, User, Vehicle,
)
from app.models.common import utcnow
from app.schemas import (
    DeliveryIn, DeliveryOut, DeviceIn, DeviceOut, ExceptionIn, ExceptionOut, FileLinkOut, GpsBatchIn, GpsIngestOut,
    GpsPointOut, MilestoneOut, ReasonIn, ResolveIn, TripOut,
)
from app.services import storage, tracking
from app.services.transfers import TransferError

router = APIRouter(tags=["tracking"])


@contextmanager
def _tx(db: Session):
    try:
        yield
        db.commit()
    except TransferError as e:
        db.rollback()
        raise HTTPException(e.status_code, e.detail)
    except Exception:
        db.rollback()
        raise


def _loc(t: Trip) -> GpsPointOut | None:
    if t.last_recorded_at is None:
        return None
    return GpsPointOut(lat=t.last_lat, lng=t.last_lng, accuracy_m=t.last_accuracy_m, speed_kmh=t.last_speed_kmh,
                       heading_deg=t.last_heading_deg, recorded_at=t.last_recorded_at, source=t.last_source)


def trip_out(db: Session, user: User, t: Trip) -> TripOut:
    s = db.get(Shipment, t.shipment_id)
    v = db.get(Vehicle, t.vehicle_id)
    d = db.get(User, t.driver_user_id) if t.driver_user_id else None
    gps = tracking.can_see_gps(user, t)
    open_ex = db.scalar(select(func.count()).select_from(DeliveryException).where(
        DeliveryException.trip_id == t.id, DeliveryException.resolved_at.is_(None)))
    return TripOut(**{c: getattr(t, c) for c in (
        "id", "shipment_id", "transfer_id", "vehicle_id", "driver_user_id", "source_location_id", "destination_location_id",
        "status", "planned_departure", "actual_departure", "estimated_arrival", "actual_arrival", "completed_at",
        "version", "created_at", "updated_at")},
        shipment_reference=s.shipment_reference, vehicle_registration=v.registration_number,
        driver_name=d.full_name if d else None, freshness=tracking.freshness(t), gps_visible=gps,
        last_location=_loc(t) if gps else None, open_exceptions=open_ex)


# --- trips ----------------------------------------------------------------------------------------------

@router.get("/trips", response_model=list[TripOut])
def list_trips(status: TripStatus | None = None, active: bool | None = None, vehicle_id: int | None = None,
               driver_user_id: int | None = None, region_id: int | None = None, limit: int = Query(100, le=500),
               offset: int = 0, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    stmt = tracking.visible_trips_stmt(db, user)
    if status is not None:
        stmt = stmt.where(Trip.status == status)
    if active is not None:
        stmt = stmt.where(Trip.status.in_(tracking.ACTIVE) if active else Trip.status.not_in(tracking.ACTIVE))
    if vehicle_id is not None:
        stmt = stmt.where(Trip.vehicle_id == vehicle_id)
    if driver_user_id is not None:
        stmt = stmt.where(Trip.driver_user_id == driver_user_id)
    if region_id is not None:
        stmt = stmt.where(Trip.source_location_id.in_(select(Location.id).where(Location.region_id == region_id))
                          | Trip.destination_location_id.in_(select(Location.id).where(Location.region_id == region_id)))
    return [trip_out(db, user, t) for t in db.scalars(stmt.order_by(Trip.updated_at.desc()).limit(limit).offset(offset))]


@router.post("/shipments/{shipment_id}/trip", response_model=TripOut)
def create_trip(shipment_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_ASSIGN))):
    with _tx(db):
        out = trip_out(db, user, tracking.create_trip(db, user, shipment_id))
    return out


@router.get("/shipments/{shipment_id}/trip", response_model=TripOut)
def shipment_trip(shipment_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    t = db.scalar(tracking.visible_trips_stmt(db, user).where(Trip.shipment_id == shipment_id))
    if t is None:
        raise HTTPException(404, "No trip for this shipment")
    return trip_out(db, user, t)


@router.get("/trips/{trip_id}", response_model=TripOut)
def get_trip(trip_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    with _tx(db):
        out = trip_out(db, user, tracking.get_trip(db, user, trip_id))
    return out


def _action(fn):
    def handler(trip_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
        with _tx(db):
            out = trip_out(db, user, fn(db, user, trip_id))
        return out
    return handler


router.post("/trips/{trip_id}/start", response_model=TripOut, name="start_trip")(_action(tracking.start))
router.post("/trips/{trip_id}/arrive", response_model=TripOut, name="record_arrival")(_action(tracking.arrive))
router.post("/trips/{trip_id}/complete", response_model=TripOut, name="complete_trip")(_action(tracking.complete))


@router.post("/trips/{trip_id}/cancel", response_model=TripOut)
def cancel_trip(trip_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    with _tx(db):
        out = trip_out(db, user, tracking.cancel(db, user, trip_id, body.reason))
    return out


@router.get("/trips/{trip_id}/milestones", response_model=list[MilestoneOut])
def trip_milestones(trip_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    t = tracking.get_trip(db, user, trip_id)
    return db.scalars(select(TripMilestone).where(TripMilestone.trip_id == t.id).order_by(TripMilestone.occurred_at, TripMilestone.id)).all()


@router.get("/trips/{trip_id}/locations", response_model=list[GpsPointOut])
def trip_locations(trip_id: int, since_id: int = 0, limit: int = Query(2000, le=5000), db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    """Trip location history in fix order (late, out-of-order fixes appear in their true time position)."""
    with _tx(db):
        t = tracking.get_trip(db, user, trip_id)
        if not tracking.can_see_gps(user, t):
            raise TransferError(403, "You may not view vehicle locations")
        rows = db.scalars(select(TripLocationEvent).where(TripLocationEvent.trip_id == t.id, TripLocationEvent.id > since_id)
                          .order_by(TripLocationEvent.recorded_at, TripLocationEvent.id).limit(limit)).all()
    return [GpsPointOut(lat=r.lat, lng=r.lng, accuracy_m=r.accuracy_m, speed_kmh=r.speed_kmh, heading_deg=r.heading_deg,
                        recorded_at=r.recorded_at, source=r.source) for r in rows]


@router.get("/vehicles/{vehicle_id}/location", response_model=TripOut)
def vehicle_location(vehicle_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    """Latest location = the vehicle's active trip; no trip, no location (no off-duty tracking)."""
    t = db.scalar(tracking.visible_trips_stmt(db, user).where(Trip.vehicle_id == vehicle_id, Trip.status.in_(tracking.ACTIVE)))
    if t is None:
        raise HTTPException(404, "Vehicle has no active trip you can see")
    return trip_out(db, user, t)


# --- GPS ingestion -----------------------------------------------------------------------------------------

def _events(body: GpsBatchIn) -> list[dict]:
    return [e.model_dump() for e in body.events]


@router.post("/tracking/driver-events", response_model=GpsIngestOut)
def driver_events(body: GpsBatchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """For the (future) driver app: the driver's own JWT; the active trip is resolved server-side."""
    with _tx(db):
        out = tracking.ingest(db, _events(body), driver=user, trip_id=body.trip_id)
    return out


@router.post("/tracking/device-events", response_model=GpsIngestOut)
def device_events(body: GpsBatchIn, x_device_key: str = Header(..., alias="X-Device-Key", min_length=20, max_length=200),
                  db: Session = Depends(get_db)):
    """For approved telematics devices bound to a vehicle (key from POST /vehicles/{id}/devices)."""
    with _tx(db):
        dev = tracking.device_for_key(db, x_device_key)
        if dev is None:
            raise TransferError(401, "Unknown or disabled device")
        out = tracking.ingest(db, _events(body), device=dev, trip_id=body.trip_id)
    return out


@router.post("/tracking/synthetic-events", response_model=GpsIngestOut)
def synthetic_events(body: GpsBatchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Development/test fixture only (ALLOW_SYNTHETIC_GPS). Stored and displayed with source=synthetic."""
    if body.trip_id is None:
        raise HTTPException(422, "trip_id is required for synthetic events")
    with _tx(db):
        out = tracking.ingest(db, _events(body), synthetic_actor=user, trip_id=body.trip_id)
    return out


@router.post("/vehicles/{vehicle_id}/devices", response_model=DeviceOut, status_code=201)
def register_device(vehicle_id: int, body: DeviceIn, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.FLEET_MANAGE))):
    with _tx(db):
        d, key = tracking.register_device(db, user, vehicle_id, body.label)
        out = DeviceOut(id=d.id, vehicle_id=d.vehicle_id, label=d.label, device_key=key)
    return out


# --- live stream (SSE) -----------------------------------------------------------------------------------

_streams: dict[int, int] = {}
_streams_lock = threading.Lock()


@router.get("/tracking/stream")
def tracking_stream(trip_id: int | None = None, max_seconds: int = Query(300, ge=1, le=600),
                    user: User = Depends(require_permission(Perm.FLEET_READ))):
    """Server-Sent Events with the positions of trips the user may see. Authorization is re-evaluated on every
    tick, so a changed assignment or deactivated user stops the stream (event: revoked). Clients reconnect."""
    uid, org_id = user.id, user.org_id
    with SessionLocal() as db:
        if trip_id is not None:
            try:
                t = tracking.get_trip(db, user, trip_id)
            except TransferError as e:
                raise HTTPException(e.status_code, e.detail)
            if not tracking.can_see_gps(user, t):
                raise HTTPException(403, "You may not view vehicle locations")
    with _streams_lock:
        if _streams.get(uid, 0) >= settings.stream_max_per_user:
            raise HTTPException(429, "Too many open tracking streams")
        _streams[uid] = _streams.get(uid, 0) + 1

    def gen():
        sent: dict[int, tuple] = {}
        started = last_beat = time.monotonic()
        try:
            yield "retry: 3000\n\n"
            while time.monotonic() - started < max_seconds:
                with SessionLocal() as db:
                    u = db.get(User, uid)
                    if u is None or not u.is_active or u.org_id != org_id:
                        yield "event: revoked\ndata: {}\n\n"
                        return
                    stmt = tracking.visible_trips_stmt(db, u).where(Trip.status.in_(tracking.ACTIVE))
                    if trip_id is not None:
                        stmt = tracking.visible_trips_stmt(db, u).where(Trip.id == trip_id)
                    trips = db.scalars(stmt).all()
                    if trip_id is not None and not trips:
                        yield "event: revoked\ndata: {}\n\n"
                        return
                    for t in trips:
                        sig = (t.version, t.status, t.last_recorded_at, tracking.freshness(t))
                        if sent.get(t.id) != sig:
                            sent[t.id] = sig
                            payload = trip_out(db, u, t).model_dump(mode="json")
                            yield f"event: trip\nid: {t.id}-{t.version}\ndata: {json.dumps(payload)}\n\n"
                if time.monotonic() - last_beat > 15:
                    last_beat = time.monotonic()
                    yield f": ping {utcnow().isoformat()}\n\n"
                time.sleep(2)
        finally:
            with _streams_lock:
                _streams[uid] = max(0, _streams.get(uid, 1) - 1)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# --- delivery -------------------------------------------------------------------------------------------------

def _delivery_out(db: Session, user: User, p: DeliveryProof) -> DeliveryOut:
    t = db.get(Trip, p.trip_id)
    ok = tracking.can_see_recipient(db, user, t)
    return DeliveryOut(id=p.id, trip_id=p.trip_id, shipment_id=p.shipment_id, delivered_at=p.delivered_at, notes=p.notes,
                       discrepancy_reference=p.discrepancy_reference, recorded_by=p.recorded_by, created_at=p.created_at,
                       recipient_name=p.recipient_name if ok else None, recipient_phone=p.recipient_phone if ok else None,
                       recipient_designation=p.recipient_designation if ok else None,
                       lat=p.lat if ok else None, lng=p.lng if ok else None,
                       photo_file_id=p.photo_file_id if ok else None, signature_file_id=p.signature_file_id if ok else None,
                       restricted=not ok)


@router.post("/trips/{trip_id}/delivery", response_model=DeliveryOut, status_code=201)
def record_delivery(trip_id: int, body: DeliveryIn, response: Response,
                    key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
                    db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    with _tx(db):
        p, replay = tracking.record_delivery(db, user, trip_id, body.model_dump(), key)
        out = _delivery_out(db, user, p)
    if replay:
        response.status_code = 200
    return out


@router.get("/trips/{trip_id}/delivery", response_model=DeliveryOut | None)
def get_delivery(trip_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    t = tracking.get_trip(db, user, trip_id)
    p = db.scalar(select(DeliveryProof).where(DeliveryProof.trip_id == t.id))
    return _delivery_out(db, user, p) if p else None


@router.post("/trips/{trip_id}/exceptions", response_model=ExceptionOut, status_code=201)
def report_exception(trip_id: int, body: ExceptionIn, response: Response, db: Session = Depends(get_db),
                     user: User = Depends(get_current_user),
                     key: str | None = Header(None, alias="Idempotency-Key", min_length=8, max_length=100)):
    with _tx(db):
        e, replay = tracking.report_exception(db, user, trip_id, body.kind, body.note, key)
    if replay:
        response.status_code = 200
    return e


@router.get("/trips/{trip_id}/exceptions", response_model=list[ExceptionOut])
def list_exceptions(trip_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    t = tracking.get_trip(db, user, trip_id)
    return db.scalars(select(DeliveryException).where(DeliveryException.trip_id == t.id).order_by(DeliveryException.id)).all()


@router.post("/delivery-exceptions/{exception_id}/resolve", response_model=ExceptionOut)
def resolve_exception(exception_id: int, body: ResolveIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    with _tx(db):
        e = tracking.resolve_exception(db, user, exception_id, body.resolution)
    return e


@router.get("/delivery-files/{file_id}/link", response_model=FileLinkOut)
def file_link(file_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    with _tx(db):
        f = tracking.file_for_user(db, user, file_id)
        sig, exp = storage.sign(f.id, user.id)
    return FileLinkOut(url=f"/api/v1/delivery-files/{f.id}/content?exp={exp}&sig={sig}", expires_at=exp)


@router.get("/delivery-files/{file_id}/content")
def file_content(file_id: int, exp: int, sig: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Signed (user-bound, 5-minute) link AND a fresh permission check."""
    if not storage.verify(file_id, user.id, exp, sig):
        raise HTTPException(403, "Link expired or invalid")
    with _tx(db):
        f: DeliveryFile = tracking.file_for_user(db, user, file_id)
        data = storage.storage().get(f.storage_key)
    return Response(data, media_type=f.content_type,
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                             "Content-Disposition": f'inline; filename="delivery-{f.kind}-{f.id}"'})
