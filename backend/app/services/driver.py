"""Driver app support: the signed-in driver's profile, their own trips with the route and manifest they need, pickup
confirmation, pause / resume, and in-app notifications to drivers.

Everything here is scoped to `Trip.driver_user_id == driver.id` within the driver's organization (tracking.get_trip
for a driver already enforces that). Trip lifecycle, GPS, proof of delivery and exceptions stay in services.tracking;
this module adds only what a driver needs and the staff APIs do not expose to the driver role.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import (
    DeliveryException, DeliveryProof, DriverProfile, Location, Organization, Product, Shipment, Sku,
    StockTransferItem, Trip, TripMilestone, TripStatus, User, Vehicle,
)
from app.services import fleet, tracking
from app.services.transfers import TransferError

PAUSE, RESUME, PICKUP = "trip_paused", "trip_resumed", "pickup_confirmed"


def require_driver(user: User) -> None:
    if user.role != Role.DRIVER:
        raise TransferError(403, "The driver app is for driver accounts only")


# --- presentation ------------------------------------------------------------------------------------------------

def _place(loc: Location) -> dict:
    return {"id": loc.id, "code": loc.code, "name": loc.name, "type": loc.type.value, "city": loc.city, "address": loc.address,
            "lat": loc.latitude, "lng": loc.longitude}


def paused(db: Session, t: Trip) -> bool:
    """Paused = the driver's latest pause / resume milestone is a pause, while the trip is in progress."""
    if t.status != TripStatus.IN_PROGRESS:
        return False
    last = db.scalar(select(TripMilestone.milestone).where(TripMilestone.trip_id == t.id, TripMilestone.milestone.in_((PAUSE, RESUME)))
                     .order_by(TripMilestone.id.desc()).limit(1))
    return last == PAUSE


def trips_out(db: Session, trips: list[Trip]) -> list[dict]:
    """A page of the driver's trips with a fixed number of queries."""
    if not trips:
        return []
    ids = [t.id for t in trips]
    locs = {loc.id: loc for loc in db.scalars(select(Location).where(
        Location.id.in_({t.source_location_id for t in trips} | {t.destination_location_id for t in trips})))}
    vehicles = {v.id: v for v in db.scalars(select(Vehicle).where(Vehicle.id.in_({t.vehicle_id for t in trips})))}
    refs = dict(db.execute(select(Shipment.id, Shipment.shipment_reference).where(Shipment.id.in_({t.shipment_id for t in trips}))).all())
    items = {tid: (n, units) for tid, n, units in db.execute(
        select(Trip.id, func.count(StockTransferItem.id), func.coalesce(func.sum(StockTransferItem.dispatched_quantity), 0))
        .join(StockTransferItem, StockTransferItem.transfer_id == Trip.transfer_id)
        .where(Trip.id.in_(ids), StockTransferItem.dispatched_quantity > 0).group_by(Trip.id)).all()}
    open_ex = dict(db.execute(select(DeliveryException.trip_id, func.count()).where(
        DeliveryException.trip_id.in_(ids), DeliveryException.resolved_at.is_(None)).group_by(DeliveryException.trip_id)).all())
    delivered = set(db.scalars(select(DeliveryProof.trip_id).where(DeliveryProof.trip_id.in_(ids))))
    marks: dict[int, list[str]] = {}
    for tid, m in db.execute(select(TripMilestone.trip_id, TripMilestone.milestone).where(
            TripMilestone.trip_id.in_(ids), TripMilestone.milestone.in_((PAUSE, RESUME, PICKUP))).order_by(TripMilestone.id)):
        marks.setdefault(tid, []).append(m)
    out = []
    for t in trips:
        v, ms = vehicles[t.vehicle_id], marks.get(t.id, [])
        pr = [m for m in ms if m in (PAUSE, RESUME)]
        n, units = items.get(t.id, (0, 0))
        out.append({
            "id": t.id, "shipment_id": t.shipment_id, "shipment_reference": refs[t.shipment_id], "status": t.status,
            "paused": t.status == TripStatus.IN_PROGRESS and bool(pr) and pr[-1] == PAUSE,
            "pickup_confirmed": PICKUP in ms, "delivery_confirmed": t.id in delivered,
            "vehicle_registration": v.registration_number, "vehicle_type": v.vehicle_type.value,
            "source": _place(locs[t.source_location_id]), "destination": _place(locs[t.destination_location_id]),
            "planned_departure": t.planned_departure, "actual_departure": t.actual_departure, "actual_arrival": t.actual_arrival,
            "completed_at": t.completed_at, "item_count": n, "total_units": int(units), "open_exceptions": open_ex.get(t.id, 0),
            "version": t.version, "updated_at": t.updated_at,
        })
    return out


def trip_detail(db: Session, driver: User, trip_id: int) -> dict:
    t = tracking.get_trip(db, driver, trip_id)
    out = trips_out(db, [t])[0]
    out["items"] = [{"sku_id": sid, "sku_code": code, "product_name": name, "quantity": q} for sid, code, name, q in db.execute(
        select(Sku.id, Sku.code, Product.name, StockTransferItem.dispatched_quantity)
        .join(Sku, Sku.id == StockTransferItem.sku_id).join(Product, Product.id == Sku.product_id)
        .where(StockTransferItem.transfer_id == t.transfer_id, StockTransferItem.dispatched_quantity > 0).order_by(Sku.code))]
    out["milestones"] = db.scalars(select(TripMilestone).where(TripMilestone.trip_id == t.id)
                                   .order_by(TripMilestone.occurred_at, TripMilestone.id)).all()
    out["exceptions"] = db.scalars(select(DeliveryException).where(DeliveryException.trip_id == t.id).order_by(DeliveryException.id)).all()
    out["delivery"] = db.scalar(select(DeliveryProof).where(DeliveryProof.trip_id == t.id))
    return out


def profile(db: Session, driver: User) -> dict:
    org = db.get(Organization, driver.org_id)
    d = db.scalar(select(DriverProfile).where(DriverProfile.user_id == driver.id, DriverProfile.org_id == driver.org_id))
    home = db.get(Location, d.home_location_id) if d and d.home_location_id else None
    veh = db.get(Vehicle, d.default_vehicle_id) if d and d.default_vehicle_id else None
    active = db.scalar(select(Trip.id).where(Trip.org_id == driver.org_id, Trip.driver_user_id == driver.id,
                                             Trip.status.in_(tracking.ACTIVE)).order_by(Trip.id).limit(1))
    issues = fleet.driver_compliance(d) if d else []
    return {
        "user_id": driver.id, "full_name": driver.full_name, "email": driver.email,
        "organization": {"code": org.code, "name": org.name}, "has_profile": d is not None,
        "driver_code": d.driver_code if d else None, "contact_phone": (d.contact_phone or driver.phone) if d else driver.phone,
        # the driver's own licence: shown to its holder (staff need drivers:pii)
        "license_number": d.license_number if d else None, "license_expiry": d.license_expiry if d else None,
        "license_status": ("expired" if fleet.blocking(issues) else "expiring" if issues else "valid") if d else None,
        "compliance": issues, "authorized_vehicle_types": d.authorized_vehicle_types if d else [],
        "availability": d.availability.value if d else None,
        "home_location": {"id": home.id, "name": home.name, "city": home.city} if home else None,
        "default_vehicle": {"id": veh.id, "registration": veh.registration_number, "vehicle_type": veh.vehicle_type.value,
                            "make_model": veh.make_model} if veh else None,
        "active_trip_id": active,
    }


# --- driver actions -------------------------------------------------------------------------------------------------

def _own(db: Session, driver: User, trip_id: int) -> Trip:
    require_driver(driver)
    return tracking.get_trip(db, driver, trip_id, lock=True)     # 404 unless it is this driver's trip in their org


def confirm_pickup(db: Session, driver: User, trip_id: int, note: str | None) -> Trip:
    """The driver confirms the dispatched goods are on board. Once per trip (repeat calls are no-ops)."""
    t = _own(db, driver, trip_id)
    if t.status not in (TripStatus.READY, TripStatus.IN_PROGRESS):
        raise TransferError(409, f"Pickup can be confirmed before or during the trip, not when it is {t.status.value}")
    tracking.milestone(db, t, PICKUP, driver, note=note)
    return t


def _replayed(db: Session, t: Trip, key: str) -> bool:
    return db.scalar(select(TripMilestone.id).where(TripMilestone.trip_id == t.id, TripMilestone.milestone.in_((PAUSE, RESUME)),
                                                    TripMilestone.details["key"].as_string() == key)) is not None


def pause(db: Session, driver: User, trip_id: int, reason: str | None, key: str) -> Trip:
    """A break during the trip (rest, fuel, loading bay queue). The app stops sending GPS while paused."""
    t = _own(db, driver, trip_id)
    if _replayed(db, t, key):
        return t
    if t.status != TripStatus.IN_PROGRESS:
        raise TransferError(409, "Only a trip in progress can be paused")
    if paused(db, t):
        raise TransferError(409, "The trip is already paused")
    tracking.milestone(db, t, PAUSE, driver, key=key, reason=reason)
    t.version += 1
    return t


def resume(db: Session, driver: User, trip_id: int, key: str) -> Trip:
    t = _own(db, driver, trip_id)
    if _replayed(db, t, key):
        return t
    if not paused(db, t):
        raise TransferError(409, "The trip is not paused")
    tracking.milestone(db, t, RESUME, driver, key=key)
    t.version += 1
    return t


# --- notifications to drivers ------------------------------------------------------------------------------------------

def notify(db: Session, user_id: int | None, org_id: int, kind: str, title: str, body: str, dedup: str) -> None:
    """In-app notification for a driver (GET /notifications). location_id stays empty: a driver's location scope must not
    hide their own assignments. Delivery is retry-safe (dedup key)."""
    if user_id is None:
        return
    u = db.get(User, user_id)
    if u is None or u.role != Role.DRIVER or not u.is_active:
        return
    from app.services.alerts import _insert_notification
    _insert_notification(db, user_id, org_id=org_id, kind=kind, severity="info", title=title, body=body, location_id=None,
                         alert_id=None, dedup_key=dedup)


def route_label(db: Session, source_id: int, destination_id: int) -> str:
    a, b = db.get(Location, source_id), db.get(Location, destination_id)
    return f"{a.name} → {b.name}"


def notify_trip(db: Session, t: Trip, kind: str, title: str, dedup: str, extra: str = "") -> None:
    ref = db.scalar(select(Shipment.shipment_reference).where(Shipment.id == t.shipment_id))
    notify(db, t.driver_user_id, t.org_id, kind, title, f"{ref}: {route_label(db, t.source_location_id, t.destination_location_id)}{extra}",
           dedup)
