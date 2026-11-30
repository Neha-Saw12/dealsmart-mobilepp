"""Phase 6B: trips, GPS ingestion, milestones, proof of delivery and delivery exceptions.

A trip is created when a booked shipment is dispatched (Phase 6A copies the booking onto the shipment). Trips never
move stock: arrival only marks the shipment delivered; goods receipt and reconciliation stay Phase 3 operations, and
a trip completes only after proof of delivery AND a complete goods receipt. GPS alone never records arrival.

Lock order: stock_transfers -> fleet_trips (consistent with Phases 3 and 6A).
"""
import base64
import binascii
import hashlib
import json
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, Role, has_permission
from app.models import (
    DeliveryException, DeliveryFile, DeliveryProof, ExceptionKind, FleetAssignment, GpsSource, Shipment,
    ShipmentStatus, StockTransfer, TelematicsDevice, TransferStatus, Trip, TripLocationEvent, TripMilestone,
    TripStatus, User,
)
from app.models.common import utcnow
from app.services import audit, storage
from app.services.transfers import TransferError, visible_transfers_stmt

T = TripStatus
TRANSITIONS: dict[TripStatus, set[TripStatus]] = {
    T.PLANNED: {T.READY, T.CANCELLED},
    T.READY: {T.IN_PROGRESS, T.EXCEPTION, T.CANCELLED},
    T.IN_PROGRESS: {T.ARRIVED, T.EXCEPTION},
    T.ARRIVED: {T.COMPLETED, T.EXCEPTION},
    T.EXCEPTION: {T.READY, T.IN_PROGRESS, T.ARRIVED},
    T.COMPLETED: set(),
    T.CANCELLED: set(),
}
ACTIVE = (T.PLANNED, T.READY, T.IN_PROGRESS, T.ARRIVED, T.EXCEPTION)
TRACKABLE = (T.IN_PROGRESS, T.EXCEPTION)  # GPS accepted only on a departed, not yet arrived trip


def _move(t: Trip, new: TripStatus) -> None:
    if new not in TRANSITIONS[t.status]:
        raise TransferError(409, f"Invalid trip transition {t.status.value} -> {new.value}")
    t.status = new
    t.version += 1


def milestone(db: Session, t: Trip, name: str, actor: User | None, **details) -> None:
    """Idempotent for single-occurrence milestones (unique index); history rows are immutable."""
    db.execute(pg_insert(TripMilestone).values(org_id=t.org_id, trip_id=t.id, milestone=name,
                                               actor_id=actor.id if actor else None, occurred_at=utcnow(),
                                               details=details).on_conflict_do_nothing())
    audit.record(db, actor, t.org_id, f"trip.{name}", "trip", t.id, location_id=t.source_location_id, data=details)


# --- visibility -----------------------------------------------------------------------------------------

def visible_trips_stmt(db: Session, user: User):
    """Trips of transfers the user can see; a driver sees only their own trips."""
    if user.role == Role.DRIVER:
        return select(Trip).where(Trip.org_id == user.org_id, Trip.driver_user_id == user.id)
    ids = visible_transfers_stmt(db, user).with_only_columns(StockTransfer.id)
    return select(Trip).where(Trip.org_id == user.org_id, Trip.transfer_id.in_(ids))


def get_trip(db: Session, user: User, trip_id: int, lock: bool = False) -> Trip:
    stmt = visible_trips_stmt(db, user).where(Trip.id == trip_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    t = db.scalar(stmt)
    if t is None:
        raise TransferError(404, "Trip not found")
    return t


def can_see_gps(user: User, t: Trip) -> bool:
    return t.driver_user_id == user.id or has_permission(user.role, Perm.FLEET_READ)


def _scope(db: Session, user: User, location_id: int) -> bool:
    allowed = accessible_location_ids(db, user)
    return allowed is None or location_id in allowed


def _is_driver(user: User, t: Trip) -> bool:
    return user.role == Role.DRIVER and t.driver_user_id == user.id


def _staff(db: Session, user: User, t: Trip) -> bool:
    return has_permission(user.role, Perm.FLEET_ASSIGN) and _scope(db, user, t.source_location_id)


def _receiver(db: Session, user: User, t: Trip) -> bool:
    return has_permission(user.role, Perm.TRANSFERS_RECEIVE) and _scope(db, user, t.destination_location_id)


def freshness(t: Trip, now: datetime | None = None) -> str:
    if t.last_recorded_at is None:
        return "no_signal"
    age = ((now or utcnow()) - t.last_recorded_at).total_seconds()
    return "stale" if age > settings.gps_stale_seconds else "live"


# --- lifecycle ------------------------------------------------------------------------------------------

def create_for_shipment(db: Session, actor: User, transfer: StockTransfer, s: Shipment, a: FleetAssignment | None) -> Trip | None:
    """Called at dispatch for booked shipments (and by POST /shipments/{id}/trip). One trip per shipment."""
    existing = db.scalar(select(Trip).where(Trip.shipment_id == s.id))
    if existing is not None:
        return existing
    if s.assigned_vehicle_id is None:
        return None
    t = Trip(org_id=s.org_id, shipment_id=s.id, transfer_id=transfer.id, assignment_id=a.id if a else None,
             vehicle_id=s.assigned_vehicle_id, driver_user_id=s.assigned_driver_id,
             source_location_id=transfer.source_location_id, destination_location_id=transfer.destination_location_id,
             status=T.READY if s.assigned_driver_id else T.PLANNED, version=0,
             planned_departure=a.scheduled_dispatch_at if a else None)
    db.add(t)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        return db.scalar(select(Trip).where(Trip.shipment_id == s.id))
    milestone(db, t, "dispatch_confirmed", actor, shipment_reference=s.shipment_reference)
    from app.services import driver as driver_svc
    driver_svc.notify_trip(db, t, "trip.ready", "Shipment dispatched: ready to start", f"trip-ready:{t.id}")
    return t


def create_trip(db: Session, user: User, shipment_id: int) -> Trip:
    from app.services import transfers as transfer_svc
    if not has_permission(user.role, Perm.FLEET_ASSIGN):
        raise TransferError(403, "Insufficient permissions")
    s = transfer_svc.get_shipment(db, user, shipment_id)
    tr = transfer_svc.get_visible(db, user, s.transfer_id, lock=True)
    if not _scope(db, user, tr.source_location_id):
        raise TransferError(403, "Creating a trip requires access to the source location")
    if s.status in (ShipmentStatus.RECEIVED,):
        raise TransferError(409, "Shipment is already received")
    a = db.scalar(select(FleetAssignment).where(FleetAssignment.shipment_id == s.id))
    t = create_for_shipment(db, user, tr, s, a)
    if t is None:
        raise TransferError(409, "Shipment has no vehicle; book a vehicle before dispatch to track it")
    return t


def _shipment_in_transit(db: Session, actor: User, t: Trip) -> None:
    s = db.scalar(select(Shipment).where(Shipment.id == t.shipment_id).with_for_update())
    tr = db.get(StockTransfer, t.transfer_id)
    if s.status == ShipmentStatus.DISPATCHED:
        s.status, s.in_transit_at = ShipmentStatus.IN_TRANSIT, utcnow()
        if tr.status == TransferStatus.DISPATCHED:
            tr.status = TransferStatus.IN_TRANSIT
        audit.record(db, actor, t.org_id, "transfer.shipment_status", "stock_transfer", tr.id, location_id=tr.source_location_id,
                     data={"shipment_id": s.id, "status": "in_transit", "via": "trip.start"})


def start(db: Session, user: User, trip_id: int) -> Trip:
    t = get_trip(db, user, trip_id, lock=True)
    if not (_is_driver(user, t) or _staff(db, user, t)):
        raise TransferError(403, "Only the assigned driver or fleet staff at the source can start this trip")
    if t.driver_user_id is None:
        raise TransferError(409, "Assign a driver before the trip can start")
    _move(t, T.IN_PROGRESS)
    t.actual_departure = utcnow()
    _shipment_in_transit(db, user, t)
    milestone(db, t, "vehicle_departed", user)
    milestone(db, t, "in_transit", user)
    return t


def arrive(db: Session, user: User, trip_id: int) -> Trip:
    """Arrival is recorded by a person (driver, receiver or fleet staff) - never inferred from GPS."""
    t = get_trip(db, user, trip_id, lock=True)
    if not (_is_driver(user, t) or _receiver(db, user, t) or _staff(db, user, t)):
        raise TransferError(403, "Not allowed to record arrival for this trip")
    _arrive(db, user, t, "manual")
    return t


def _arrive(db: Session, user: User | None, t: Trip, via: str) -> None:
    if t.status == T.ARRIVED or t.actual_arrival is not None:
        return
    if t.status == T.READY:  # goods received before anyone pressed "start": record departure too
        _move(t, T.IN_PROGRESS)
        t.actual_departure = t.actual_departure or utcnow()
        milestone(db, t, "vehicle_departed", user, via=via)
    _move(t, T.ARRIVED)
    t.actual_arrival = utcnow()
    s = db.scalar(select(Shipment).where(Shipment.id == t.shipment_id).with_for_update())
    if s.status in (ShipmentStatus.DISPATCHED, ShipmentStatus.IN_TRANSIT):
        s.status, s.delivered_at = ShipmentStatus.DELIVERED, s.delivered_at or utcnow()
        tr = db.get(StockTransfer, t.transfer_id)
        from app.services import fleet
        fleet.on_arrival(db, user, tr, s, "trip_arrival")
    milestone(db, t, "arrived_at_destination", user, via=via)


def _maybe_complete(db: Session, user: User | None, t: Trip) -> None:
    tr = db.get(StockTransfer, t.transfer_id)
    has_pod = db.scalar(select(DeliveryProof.id).where(DeliveryProof.trip_id == t.id)) is not None
    if t.status == T.ARRIVED and has_pod and tr.status in (TransferStatus.RECEIVED, TransferStatus.RECONCILED):
        _move(t, T.COMPLETED)
        t.completed_at = utcnow()
        milestone(db, t, "trip_completed", user)


def complete(db: Session, user: User, trip_id: int) -> Trip:
    t = get_trip(db, user, trip_id, lock=True)
    if not (_staff(db, user, t) or _receiver(db, user, t)):
        raise TransferError(403, "Not allowed to complete this trip")
    _maybe_complete(db, user, t)
    if t.status != T.COMPLETED:
        raise TransferError(409, "A trip completes only after arrival, proof of delivery and a complete goods receipt")
    return t


def cancel(db: Session, user: User, trip_id: int, reason: str) -> Trip:
    t = get_trip(db, user, trip_id, lock=True)
    if not (has_permission(user.role, Perm.FLEET_MANAGE) and _scope(db, user, t.source_location_id)):
        raise TransferError(403, "Not allowed to cancel this trip")
    _move(t, T.CANCELLED)
    milestone(db, t, "trip_cancelled", user, reason=reason)
    from app.services import driver as driver_svc
    driver_svc.notify_trip(db, t, "trip.cancelled", "Trip cancelled", f"trip-cancel:{t.id}", f". Reason: {reason}")
    return t


def report_exception(db: Session, user: User, trip_id: int, kind: ExceptionKind, note: str,
                     key: str | None = None) -> tuple[DeliveryException, bool]:
    """(exception, replayed). With an Idempotency-Key (the driver app replaying an offline report) a repeat returns the
    first report instead of a duplicate; the same key for a different report is refused."""
    if key is not None:
        prior = db.scalar(select(DeliveryException).where(DeliveryException.org_id == user.org_id, DeliveryException.idempotency_key == key))
        if prior is not None:
            if (prior.trip_id, prior.kind, prior.note, prior.reported_by) != (trip_id, kind, note, user.id):
                raise TransferError(409, "Idempotency-Key was already used for a different report")
            return prior, True
    t = get_trip(db, user, trip_id, lock=True)
    if not (_is_driver(user, t) or _staff(db, user, t) or _receiver(db, user, t)):
        raise TransferError(403, "Not allowed to report an exception for this trip")
    if t.status != T.EXCEPTION:
        prev = t.status
        _move(t, T.EXCEPTION)
        t.status_before_exception = prev
    e = DeliveryException(org_id=t.org_id, trip_id=t.id, kind=kind, note=note, reported_by=user.id, idempotency_key=key)
    db.add(e)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:                       # the same key raced in from a parallel replay
        raise TransferError(409, "This report is already being recorded; refresh the trip")
    milestone(db, t, "delivery_exception", user, exception_id=e.id, kind=kind.value)
    return e, False


def resolve_exception(db: Session, user: User, exception_id: int, resolution: str) -> DeliveryException:
    e = db.scalar(select(DeliveryException).where(DeliveryException.id == exception_id, DeliveryException.org_id == user.org_id))
    if e is None:
        raise TransferError(404, "Exception not found")
    t = get_trip(db, user, e.trip_id, lock=True)
    if not (_staff(db, user, t) or _receiver(db, user, t)):
        raise TransferError(403, "Not allowed to resolve exceptions on this trip")
    if e.resolved_at is not None:
        raise TransferError(409, "Exception already resolved")
    e.resolved_by, e.resolved_at, e.resolution = user.id, utcnow(), resolution
    db.flush()  # sessions do not autoflush: count must see this resolution
    open_left = db.scalar(select(func.count()).select_from(DeliveryException).where(
        DeliveryException.trip_id == t.id, DeliveryException.resolved_at.is_(None)))
    if t.status == T.EXCEPTION and not open_left:
        _move(t, t.status_before_exception or T.IN_PROGRESS)
        t.status_before_exception = None
    audit.record(db, user, t.org_id, "trip.exception_resolved", "trip", t.id, location_id=t.source_location_id,
                 data={"exception_id": e.id})
    return e


# --- hooks from Phase 3 / 6A ----------------------------------------------------------------------------

def on_shipment_in_transit(db: Session, user: User, shipment_id: int) -> None:
    t = db.scalar(select(Trip).where(Trip.shipment_id == shipment_id).with_for_update())
    if t is not None and t.status == T.READY:
        _move(t, T.IN_PROGRESS)
        t.actual_departure = utcnow()
        milestone(db, t, "vehicle_departed", user, via="shipment_status")
        milestone(db, t, "in_transit", user, via="shipment_status")


def on_shipment_delivered(db: Session, user: User | None, shipment_id: int) -> None:
    t = db.scalar(select(Trip).where(Trip.shipment_id == shipment_id).with_for_update())
    if t is not None and t.status in (T.READY, T.IN_PROGRESS):
        _arrive(db, user, t, "shipment_status")


def on_receipt(db: Session, user: User, shipment_id: int, complete: bool) -> None:
    t = db.scalar(select(Trip).where(Trip.shipment_id == shipment_id).with_for_update())
    if t is None or t.status in (T.COMPLETED, T.CANCELLED):
        return
    if t.status in (T.READY, T.IN_PROGRESS):
        _arrive(db, user, t, "goods_receipt")
    if complete:
        milestone(db, t, "goods_received", user)
        _maybe_complete(db, user, t)


# --- GPS ingestion ---------------------------------------------------------------------------------------

def _active_trip_for_driver(db: Session, user: User) -> Trip | None:
    return db.scalar(select(Trip).where(Trip.org_id == user.org_id, Trip.driver_user_id == user.id,
                                        Trip.status.in_(TRACKABLE)).with_for_update())


def device_for_key(db: Session, key: str) -> TelematicsDevice | None:
    h = hashlib.sha256(key.encode()).hexdigest()
    return db.scalar(select(TelematicsDevice).where(TelematicsDevice.key_hash == h, TelematicsDevice.is_active))


def ingest(db: Session, events: list[dict], *, driver: User | None = None, device: TelematicsDevice | None = None,
           synthetic_actor: User | None = None, trip_id: int | None = None) -> dict:
    """Trip, vehicle, shipment, driver and organization come from the verified sender, never from the body."""
    if driver is not None:
        if driver.role != Role.DRIVER:
            raise TransferError(403, "Only drivers can submit app GPS")
        t = _active_trip_for_driver(db, driver)
        source = GpsSource.DRIVER_APP
    elif device is not None:
        t = db.scalar(select(Trip).where(Trip.org_id == device.org_id, Trip.vehicle_id == device.vehicle_id,
                                         Trip.status.in_(TRACKABLE)).with_for_update())
        source = GpsSource.TELEMATICS
    else:
        if not settings.allow_synthetic_gps:
            raise TransferError(404, "Not found")
        if not has_permission(synthetic_actor.role, Perm.FLEET_MANAGE):
            raise TransferError(403, "Insufficient permissions")
        t = db.scalar(visible_trips_stmt(db, synthetic_actor).where(Trip.id == trip_id, Trip.status.in_(TRACKABLE)).with_for_update())
        source = GpsSource.SYNTHETIC
    if t is None:
        raise TransferError(409, "No trip in progress for this sender; location is only accepted during an authorized trip")
    if trip_id is not None and trip_id != t.id:
        raise TransferError(403, "trip_id does not match the sender's active trip")
    now = utcnow()
    recent = db.scalar(select(func.count()).select_from(TripLocationEvent).where(
        TripLocationEvent.trip_id == t.id, TripLocationEvent.received_at >= now - timedelta(minutes=1)))
    if recent + len(events) > settings.gps_max_events_per_minute:
        raise TransferError(429, "Too many location updates for this trip; slow down")
    earliest = max(now - timedelta(hours=settings.gps_max_age_hours), (t.actual_departure or now) - timedelta(minutes=10))
    latest_ok = now + timedelta(seconds=settings.gps_max_future_skew_seconds)
    accepted = duplicates = 0
    rejected = []
    newest = None
    for e in events:
        ts = e["recorded_at"]
        if ts.tzinfo is None:
            rejected.append({"event_id": e["event_id"], "reason": "recorded_at must include a timezone"})
            continue
        if ts > latest_ok or ts < earliest:
            rejected.append({"event_id": e["event_id"], "reason": "recorded_at outside the trip window"})
            continue
        res = db.execute(pg_insert(TripLocationEvent).values(
            org_id=t.org_id, trip_id=t.id, shipment_id=t.shipment_id, vehicle_id=t.vehicle_id, driver_user_id=t.driver_user_id,
            device_id=device.id if device else None, lat=e["lat"], lng=e["lng"], accuracy_m=e.get("accuracy_m"),
            speed_kmh=e.get("speed_kmh"), heading_deg=e.get("heading_deg"), recorded_at=ts, received_at=now,
            source=source, source_event_id=e["event_id"],
        ).on_conflict_do_nothing(constraint="uq_location_event_source").returning(TripLocationEvent.id)).scalar()
        if res is None:
            duplicates += 1
            continue
        accepted += 1
        if newest is None or ts > newest["recorded_at"]:
            newest = e
    if newest is not None and (t.last_recorded_at is None or newest["recorded_at"] > t.last_recorded_at):
        t.last_lat, t.last_lng = newest["lat"], newest["lng"]
        t.last_accuracy_m, t.last_speed_kmh, t.last_heading_deg = newest.get("accuracy_m"), newest.get("speed_kmh"), newest.get("heading_deg")
        t.last_recorded_at, t.last_source = newest["recorded_at"], source
    return {"trip_id": t.id, "accepted": accepted, "duplicates": duplicates, "rejected": rejected}


def register_device(db: Session, user: User, vehicle_id: int, label: str) -> tuple[TelematicsDevice, str]:
    from app.services import fleet
    if not has_permission(user.role, Perm.FLEET_MANAGE):
        raise TransferError(403, "Insufficient permissions")
    v = fleet.get_vehicle(db, user, vehicle_id)
    import secrets
    key = "dmdev_" + secrets.token_urlsafe(32)
    d = TelematicsDevice(org_id=user.org_id, vehicle_id=v.id, label=label, key_hash=hashlib.sha256(key.encode()).hexdigest(),
                         is_active=True, created_by=user.id)
    db.add(d)
    db.flush()
    audit.record(db, user, user.org_id, "telematics.register", "telematics_device", d.id, data={"vehicle_id": v.id, "label": label})
    return d, key


def purge(db: Session, now: datetime | None = None) -> int:
    """Retention: drop GPS history of finished trips older than GPS_RETENTION_DAYS (latest position stays on the trip)."""
    cutoff = (now or utcnow()) - timedelta(days=settings.gps_retention_days)
    finished = select(Trip.id).where(Trip.status.in_((T.COMPLETED, T.CANCELLED)))
    res = db.execute(delete(TripLocationEvent).where(TripLocationEvent.trip_id.in_(finished),
                                                     TripLocationEvent.recorded_at < cutoff))
    return res.rowcount or 0


# --- proof of delivery ---------------------------------------------------------------------------------------

def _decode(b64: str | None) -> bytes | None:
    if not b64:
        return None
    try:
        return base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise TransferError(422, "File is not valid base64")


def _store(db: Session, user: User, t: Trip, kind: str, data: bytes | None, content_type: str | None) -> int | None:
    if data is None:
        return None
    try:
        ctype = storage.sniff(data, content_type or "")
    except storage.StorageError as e:
        raise TransferError(422, f"{kind}: {e}")
    f = DeliveryFile(org_id=t.org_id, trip_id=t.id, kind=kind, content_type=ctype, size_bytes=len(data),
                     sha256=storage.sha256(data), storage_key=storage.storage().put(data), uploaded_by=user.id)
    db.add(f)
    db.flush()
    return f.id


def record_delivery(db: Session, user: User, trip_id: int, body: dict, key: str) -> tuple[DeliveryProof, bool]:
    """Idempotent proof of delivery. Requires a recorded arrival; never completes goods receipt."""
    request_hash = hashlib.sha256(json.dumps({k: v for k, v in body.items()}, sort_keys=True, default=str).encode()).hexdigest()
    prior = db.scalar(select(DeliveryProof).where(DeliveryProof.org_id == user.org_id, DeliveryProof.idempotency_key == key))
    if prior is not None:
        if prior.request_hash != request_hash or prior.trip_id != trip_id:
            raise TransferError(409, "Idempotency-Key was already used for a different delivery confirmation")
        return prior, True
    t = get_trip(db, user, trip_id, lock=True)
    if not (_is_driver(user, t) or _receiver(db, user, t) or _staff(db, user, t)):
        raise TransferError(403, "Not allowed to confirm delivery for this trip")
    if db.scalar(select(DeliveryProof.id).where(DeliveryProof.trip_id == t.id)) is not None:
        raise TransferError(409, "Delivery is already confirmed for this trip")
    if t.status != T.ARRIVED:
        raise TransferError(409, "Record arrival at the destination before confirming delivery")
    photo = _store(db, user, t, "photo", _decode(body.get("photo_base64")), body.get("photo_content_type"))
    sig = _store(db, user, t, "signature", _decode(body.get("signature_base64")), body.get("signature_content_type") or "image/png")
    p = DeliveryProof(org_id=t.org_id, trip_id=t.id, shipment_id=t.shipment_id, recipient_name=body["recipient_name"],
                      recipient_phone=body.get("recipient_phone"), recipient_designation=body.get("recipient_designation"),
                      delivered_at=body.get("delivered_at") or utcnow(), lat=body.get("lat"), lng=body.get("lng"),
                      notes=body.get("notes"), discrepancy_reference=body.get("discrepancy_reference"),
                      photo_file_id=photo, signature_file_id=sig, recorded_by=user.id, idempotency_key=key,
                      request_hash=request_hash)
    db.add(p)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Delivery is already confirmed for this trip")
    milestone(db, t, "delivery_confirmed", user, proof_id=p.id, discrepancy=bool(p.discrepancy_reference))
    tr = db.get(StockTransfer, t.transfer_id)
    if tr.status in (TransferStatus.RECEIVED, TransferStatus.RECONCILED):
        milestone(db, t, "goods_received", user)
        _maybe_complete(db, user, t)
    else:
        milestone(db, t, "goods_receipt_pending", user)
    return p, False


def can_see_recipient(db: Session, user: User, t: Trip) -> bool:
    return (_is_driver(user, t) or has_permission(user.role, Perm.DRIVER_PII_READ) or _receiver(db, user, t))


def file_for_user(db: Session, user: User, file_id: int) -> DeliveryFile:
    f = db.scalar(select(DeliveryFile).where(DeliveryFile.id == file_id, DeliveryFile.org_id == user.org_id))
    if f is None:
        raise TransferError(404, "File not found")
    t = get_trip(db, user, f.trip_id)
    if not can_see_recipient(db, user, t):
        raise TransferError(404, "File not found")
    return f
