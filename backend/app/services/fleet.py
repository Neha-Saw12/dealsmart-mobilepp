"""Phase 6A fleet management: vehicles, driver profiles, and vehicle/driver assignment of shipments.

Phase 3 creates a shipment only at dispatch (one shipment per transfer). Fleet assignment therefore books a
vehicle and driver for the *planned* shipment of an approved / ready-for-dispatch transfer; at dispatch the
booking is re-validated and copied onto the new shipment. The transfer lifecycle itself is unchanged.

Lock order (deadlock avoidance, extends Phase 3): stock_transfers row -> vehicles row -> driver_profiles row.
Load uses the same per-SKU measurement function as godown capacity (services.capacity.requirement).
Unknown load is never assumed to fit: it needs `capacity:override` plus a reason; known overload is always refused.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, Role, has_permission
from app.models import (
    AssignmentStatus, CapacityUnit, DriverAvailability, DriverProfile, FleetAssignment, FleetAssignmentEvent, Location,
    Shipment, Sku, StockTransfer, TransferStatus, User, Vehicle, VehicleStatus,
)
from app.models.common import utcnow
from app.services import audit, capacity
from app.services.transfers import TransferError, get_visible

ASSIGNABLE_TRANSFER = (TransferStatus.APPROVED, TransferStatus.READY_FOR_DISPATCH)
LIVE = (AssignmentStatus.PLANNED, AssignmentStatus.DISPATCHED)
EXPIRY_WARNING_DAYS = 30
MANUAL_VEHICLE_STATUSES = (VehicleStatus.AVAILABLE, VehicleStatus.UNDER_MAINTENANCE, VehicleStatus.INACTIVE)
MANUAL_DRIVER_STATUSES = (DriverAvailability.AVAILABLE, DriverAvailability.OFF_DUTY, DriverAvailability.INACTIVE)


def _require(user: User, perm: Perm) -> None:
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")


def normalize_registration(value: str) -> str:
    return "".join(ch for ch in value.upper() if ch.isalnum())


def today() -> date:
    return utcnow().date()


# --- scope -----------------------------------------------------------------------------------------

def _scope_filter(column, db: Session, user: User):
    """Fleet assets with no home location are organization-wide; others follow location scope."""
    allowed = accessible_location_ids(db, user)
    return None if allowed is None else or_(column.is_(None), column.in_(allowed))


def _check_location(db: Session, user: User, location_id: int | None) -> None:
    if location_id is None:
        return
    loc = db.get(Location, location_id)
    allowed = accessible_location_ids(db, user)
    if loc is None or loc.org_id != user.org_id or (allowed is not None and location_id not in allowed):
        raise TransferError(422, "home_location_id must be a location you can access")


def visible_vehicles_stmt(db: Session, user: User):
    stmt = select(Vehicle).where(Vehicle.org_id == user.org_id)
    f = _scope_filter(Vehicle.home_location_id, db, user)
    return stmt if f is None else stmt.where(f)


def visible_drivers_stmt(db: Session, user: User):
    stmt = select(DriverProfile).where(DriverProfile.org_id == user.org_id)
    f = _scope_filter(DriverProfile.home_location_id, db, user)
    return stmt if f is None else stmt.where(f)


def get_vehicle(db: Session, user: User, vehicle_id: int, lock: bool = False) -> Vehicle:
    stmt = visible_vehicles_stmt(db, user).where(Vehicle.id == vehicle_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    v = db.scalar(stmt)
    if v is None:
        raise TransferError(404, "Vehicle not found")
    return v


def get_driver(db: Session, user: User, driver_id: int, lock: bool = False) -> DriverProfile:
    stmt = visible_drivers_stmt(db, user).where(DriverProfile.id == driver_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    d = db.scalar(stmt)
    if d is None:
        raise TransferError(404, "Driver not found")
    return d


# --- compliance --------------------------------------------------------------------------------------

def _doc(code: str, label: str, expiry: date | None, on: date) -> dict | None:
    if expiry is None:
        return None
    if expiry < on:
        return {"code": f"{code}_expired", "label": f"{label} expired", "expires": expiry.isoformat(), "severity": "blocking"}
    if expiry <= on + timedelta(days=EXPIRY_WARNING_DAYS):
        return {"code": f"{code}_expiring", "label": f"{label} expires soon", "expires": expiry.isoformat(), "severity": "warning"}
    return None


def vehicle_compliance(v: Vehicle, on: date | None = None) -> list[dict]:
    on = on or today()
    return [d for d in (_doc("insurance", "Insurance", v.insurance_expiry, on),
                        _doc("fitness", "Fitness certificate", v.fitness_expiry, on),
                        _doc("registration", "Registration certificate", v.rc_expiry, on)) if d]


def driver_compliance(d: DriverProfile, on: date | None = None) -> list[dict]:
    on = on or today()
    doc = _doc("license", "Driving licence", d.license_expiry, on)
    return [doc] if doc else []


def blocking(issues: list[dict]) -> list[dict]:
    return [i for i in issues if i["severity"] == "blocking"]


# --- load and capacity ---------------------------------------------------------------------------------

def transfer_load(db: Session, t: StockTransfer) -> dict:
    """Shipment load from approved quantities (requested before approval). Missing measurements are listed."""
    items = [(i.sku_id, i.approved_quantity or i.requested_quantity) for i in t.items]
    skus = {s.id: s for s in db.scalars(select(Sku).where(Sku.id.in_([s for s, _ in items])))}
    out = {"kg": Decimal(0), "m3": Decimal(0), "pallets": Decimal(0), "missing": {"kg": [], "m3": [], "pallets": []}}
    for sku_id, qty in items:
        for key, unit in (("kg", CapacityUnit.KILOGRAMS), ("m3", CapacityUnit.CUBIC_METERS), ("pallets", CapacityUnit.PALLET_SLOTS)):
            need = capacity.requirement(skus[sku_id], unit, qty)
            if need is None:
                out["missing"][key].append(sku_id)
            else:
                out[key] += need
    return out


def capacity_check(v: Vehicle, load: dict) -> dict:
    """status: ok | insufficient | unknown, per configured vehicle dimension."""
    dims = [("kg", v.max_load_kg), ("m3", v.max_volume_m3), ("pallets", v.max_pallets)]
    result = {"status": "ok", "dimensions": []}
    unknown = False
    for key, limit in dims:
        if limit is None:
            continue
        missing = load["missing"][key]
        known = not missing
        fits = known and load[key] <= Decimal(limit)
        result["dimensions"].append({"dimension": key, "limit": str(limit), "required": str(load[key]) if known else None,
                                     "missing_sku_ids": missing, "fits": fits if known else None})
        if known and not fits:
            result["status"] = "insufficient"
        unknown = unknown or not known
    if result["status"] == "ok" and unknown:
        result["status"] = "unknown"
    return result


# --- vehicles ---------------------------------------------------------------------------------------

VEHICLE_FIELDS = ("registration_number", "registration_jurisdiction", "vehicle_type", "make_model", "max_load_kg",
                  "max_volume_m3", "max_pallets", "home_location_id", "insurance_expiry", "fitness_expiry",
                  "rc_number", "rc_expiry", "notes")


def _flush_unique(db: Session, message: str) -> None:
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, message)


def create_vehicle(db: Session, user: User, data: dict) -> Vehicle:
    _require(user, Perm.FLEET_MANAGE)
    _check_location(db, user, data.get("home_location_id"))
    data = {**data, "registration_number": normalize_registration(data["registration_number"]),
            "registration_jurisdiction": data.get("registration_jurisdiction", "IN").upper()}
    v = Vehicle(org_id=user.org_id, status=VehicleStatus.AVAILABLE, version=0, **{k: data.get(k) for k in VEHICLE_FIELDS})
    db.add(v)
    _flush_unique(db, "A vehicle with this registration number already exists")
    audit.record(db, user, user.org_id, "vehicle.create", "vehicle", v.id, location_id=v.home_location_id,
                 data={"registration_number": v.registration_number, "vehicle_type": v.vehicle_type.value})
    return v


def live_assignment_for_vehicle(db: Session, vehicle_id: int) -> FleetAssignment | None:
    return db.scalar(select(FleetAssignment).where(FleetAssignment.vehicle_id == vehicle_id, FleetAssignment.status.in_(LIVE)))


def update_vehicle(db: Session, user: User, vehicle_id: int, changes: dict) -> Vehicle:
    _require(user, Perm.FLEET_MANAGE)
    v = get_vehicle(db, user, vehicle_id, lock=True)
    if "home_location_id" in changes:
        _check_location(db, user, changes["home_location_id"])
    if "registration_number" in changes:
        changes["registration_number"] = normalize_registration(changes["registration_number"])
    if "registration_jurisdiction" in changes and changes["registration_jurisdiction"]:
        changes["registration_jurisdiction"] = changes["registration_jurisdiction"].upper()
    new_status = changes.pop("status", None)
    if new_status is not None and new_status != v.status:
        if new_status not in MANUAL_VEHICLE_STATUSES:
            raise TransferError(422, "Assigned / in-transit status is set by shipment assignment, not manually")
        if live_assignment_for_vehicle(db, v.id):
            raise TransferError(409, "Vehicle is booked for a shipment; release or complete that assignment first")
        v.status = new_status
    for k, val in changes.items():
        setattr(v, k, val)
    v.version += 1
    _flush_unique(db, "A vehicle with this registration number already exists")
    audit.record(db, user, user.org_id, "vehicle.update", "vehicle", v.id, location_id=v.home_location_id,
                 data={k: str(val) for k, val in {**changes, **({"status": new_status} if new_status else {})}.items()})
    return v


# --- drivers ----------------------------------------------------------------------------------------

DRIVER_FIELDS = ("driver_code", "contact_phone", "license_number", "license_expiry", "authorized_vehicle_types",
                 "home_location_id", "default_vehicle_id")


def _check_default_vehicle(db: Session, user: User, vehicle_id: int | None, types: list[str]) -> None:
    if vehicle_id is None:
        return
    v = get_vehicle(db, user, vehicle_id)
    if v.vehicle_type.value not in types:
        raise TransferError(422, "Driver is not authorized for that vehicle type")


def create_driver(db: Session, user: User, data: dict) -> DriverProfile:
    _require(user, Perm.FLEET_MANAGE)
    u = db.get(User, data["user_id"])
    if u is None or u.org_id != user.org_id:
        raise TransferError(404, "User not found")
    if u.role != Role.DRIVER or not u.is_active:
        raise TransferError(422, "Driver profiles can only be created for active users with the driver role")
    _check_location(db, user, data.get("home_location_id"))
    types = sorted(set(data.get("authorized_vehicle_types") or []))
    _check_default_vehicle(db, user, data.get("default_vehicle_id"), types)
    d = DriverProfile(org_id=user.org_id, user_id=u.id, availability=DriverAvailability.AVAILABLE,
                      **{**{k: data.get(k) for k in DRIVER_FIELDS}, "authorized_vehicle_types": types,
                         "license_number": data["license_number"].upper().replace(" ", "")})
    db.add(d)
    _flush_unique(db, "This user already has a driver profile, or the driver ID / licence number is already registered")
    audit.record(db, user, user.org_id, "driver.create", "driver_profile", d.id, location_id=d.home_location_id,
                 data={"user_id": u.id, "driver_code": d.driver_code})  # licence number deliberately not logged
    return d


def live_assignment_for_driver(db: Session, user_id: int) -> FleetAssignment | None:
    return db.scalar(select(FleetAssignment).where(FleetAssignment.driver_user_id == user_id, FleetAssignment.status.in_(LIVE)))


def update_driver(db: Session, user: User, driver_id: int, changes: dict) -> DriverProfile:
    _require(user, Perm.FLEET_MANAGE)
    d = get_driver(db, user, driver_id, lock=True)
    if "home_location_id" in changes:
        _check_location(db, user, changes["home_location_id"])
    if "license_number" in changes and changes["license_number"]:
        changes["license_number"] = changes["license_number"].upper().replace(" ", "")
    if "authorized_vehicle_types" in changes:
        changes["authorized_vehicle_types"] = sorted(set(changes["authorized_vehicle_types"] or []))
    types = changes.get("authorized_vehicle_types", d.authorized_vehicle_types)
    if "default_vehicle_id" in changes or "authorized_vehicle_types" in changes:
        _check_default_vehicle(db, user, changes.get("default_vehicle_id", d.default_vehicle_id), types)
    new = changes.pop("availability", None)
    if new is not None and new != d.availability:
        if new not in MANUAL_DRIVER_STATUSES:
            raise TransferError(422, "Assigned / on-trip availability is set by shipment assignment, not manually")
        if live_assignment_for_driver(db, d.user_id):
            raise TransferError(409, "Driver is booked for a shipment; release or complete that assignment first")
        d.availability = new
    for k, val in changes.items():
        setattr(d, k, val)
    _flush_unique(db, "Driver ID or licence number is already registered")
    audit.record(db, user, user.org_id, "driver.update", "driver_profile", d.id, location_id=d.home_location_id,
                 data={"fields": sorted([*changes, *(["availability"] if new else [])])})
    return d


def present_driver(db: Session, viewer: User, d: DriverProfile, u: User | None = None) -> dict:
    """Licence number and phone only for viewers with drivers:pii; everyone sees licence *status*."""
    u = u or db.get(User, d.user_id)
    pii = has_permission(viewer.role, Perm.DRIVER_PII_READ)
    issues = driver_compliance(d)
    return {
        "id": d.id, "user_id": d.user_id, "display_name": u.full_name, "driver_code": d.driver_code,
        "user_active": u.is_active, "home_location_id": d.home_location_id, "availability": d.availability,
        "authorized_vehicle_types": d.authorized_vehicle_types, "default_vehicle_id": d.default_vehicle_id,
        "license_status": "expired" if blocking(issues) else "expiring" if issues else "valid",
        "license_number": d.license_number if pii else None,
        "license_expiry": d.license_expiry if pii else None,
        "contact_phone": (d.contact_phone or u.phone) if pii else None,
        "restricted": not pii, "compliance": issues, "created_at": d.created_at, "updated_at": d.updated_at,
    }


def present_vehicle(v: Vehicle) -> dict:
    return {**{c: getattr(v, c) for c in ("id", "status", "version", "created_at", "updated_at", *VEHICLE_FIELDS)},
            "compliance": vehicle_compliance(v)}


# --- assignment ---------------------------------------------------------------------------------------

def live_assignment(db: Session, transfer_id: int, lock: bool = False) -> FleetAssignment | None:
    stmt = select(FleetAssignment).where(FleetAssignment.transfer_id == transfer_id, FleetAssignment.status.in_(LIVE))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)


def _event(db: Session, user: User | None, t: StockTransfer, action: str, a: FleetAssignment | None, key: str | None = None,
           request: dict | None = None, **details) -> None:
    db.add(FleetAssignmentEvent(org_id=t.org_id, transfer_id=t.id, assignment_id=a.id if a else None, action=action,
                                vehicle_id=a.vehicle_id if a else details.get("vehicle_id"),
                                driver_user_id=a.driver_user_id if a else None,
                                actor_id=user.id if user else None, idempotency_key=key, request=request or {},
                                details={k: v for k, v in details.items() if k != "vehicle_id"}))
    audit.record(db, user, t.org_id, f"fleet.{action}", "stock_transfer", t.id, location_id=t.source_location_id,
                 data={"vehicle_id": a.vehicle_id if a else None, "driver_user_id": a.driver_user_id if a else None,
                       **{k: v for k, v in details.items() if k != "vehicle_id"}})


def _replay(db: Session, user: User, t: StockTransfer, key: str | None, request: dict) -> bool:
    """True when this Idempotency-Key was already applied with the same request; 409 if reused differently."""
    if not key:
        return False
    prior = db.scalar(select(FleetAssignmentEvent).where(FleetAssignmentEvent.org_id == user.org_id,
                                                         FleetAssignmentEvent.idempotency_key == key))
    if prior is None:
        return False
    if prior.transfer_id != t.id or prior.request != request:
        raise TransferError(409, "Idempotency-Key was already used for a different assignment request")
    return True


def _assignable_transfer(db: Session, user: User, transfer_id: int) -> StockTransfer:
    _require(user, Perm.FLEET_ASSIGN)
    t = get_visible(db, user, transfer_id, lock=True)
    allowed = accessible_location_ids(db, user)
    if allowed is not None and t.source_location_id not in allowed:
        raise TransferError(403, "Assigning vehicles requires access to the source location")
    return t


def _dispatch_date(scheduled: datetime | None) -> date:
    return max(today(), scheduled.date()) if scheduled else today()


def assign_vehicle(db: Session, user: User, transfer_id: int, vehicle_id: int, override_reason: str | None,
                   scheduled_dispatch_at: datetime | None, key: str | None) -> FleetAssignment:
    t = _assignable_transfer(db, user, transfer_id)
    request = {"vehicle_id": vehicle_id, "override_reason": override_reason,
               "scheduled_dispatch_at": scheduled_dispatch_at.isoformat() if scheduled_dispatch_at else None}
    if _replay(db, user, t, key, request):
        return live_assignment(db, t.id) or _raise(409, "The assignment created by this request is no longer active")
    if t.status not in ASSIGNABLE_TRANSFER:
        raise TransferError(409, f"Vehicles can only be assigned to approved or ready-for-dispatch transfers (status {t.status.value})")
    a = live_assignment(db, t.id, lock=True)
    v = get_vehicle(db, user, vehicle_id, lock=True)
    if a is not None and a.vehicle_id == v.id and not override_reason and scheduled_dispatch_at is None:
        return a  # already booked: no-op
    if v.status != VehicleStatus.AVAILABLE and not (a is not None and a.vehicle_id == v.id):
        raise TransferError(409, f"Vehicle {v.registration_number} is not available (status {v.status.value})")
    on = _dispatch_date(scheduled_dispatch_at or (a.scheduled_dispatch_at if a else None))
    if issues := blocking(vehicle_compliance(v, on)):
        raise TransferError(422, {"message": "Vehicle documents are not valid for the dispatch date", "issues": issues})
    load = transfer_load(db, t)
    check = capacity_check(v, load)
    if check["status"] == "insufficient":
        raise TransferError(409, {"message": "Vehicle capacity is insufficient for this shipment", "capacity": check})
    if check["status"] == "unknown" and not (override_reason and has_permission(user.role, Perm.CAPACITY_OVERRIDE)):
        raise TransferError(409, {"message": "Shipment load cannot be verified (SKU measurements missing); an authorized "
                                             "user must assign with override_reason", "capacity": check})
    snapshot = {"kg": str(load["kg"]), "m3": str(load["m3"]), "pallets": str(load["pallets"]),
                "missing": load["missing"], "capacity": check}
    if a is not None and a.driver_user_id is not None:
        d = db.scalar(select(DriverProfile).where(DriverProfile.user_id == a.driver_user_id))
        if d is not None and v.vehicle_type.value not in d.authorized_vehicle_types:
            raise TransferError(409, "The assigned driver is not authorized for this vehicle type; change the driver first")
    previous = None
    if a is None:
        a = FleetAssignment(org_id=t.org_id, transfer_id=t.id, vehicle_id=v.id, status=AssignmentStatus.PLANNED,
                            assigned_by=user.id, load=snapshot, override_reason=override_reason,
                            scheduled_dispatch_at=scheduled_dispatch_at)
        db.add(a)
    else:
        previous = a.vehicle_id
        if previous != v.id:
            old = db.scalar(select(Vehicle).where(Vehicle.id == previous).with_for_update())
            if old is not None and old.status == VehicleStatus.ASSIGNED:
                old.status = VehicleStatus.AVAILABLE
        a.vehicle_id, a.load, a.assigned_by = v.id, snapshot, user.id
        a.override_reason = override_reason or a.override_reason
        if scheduled_dispatch_at is not None:
            a.scheduled_dispatch_at = scheduled_dispatch_at
    v.status = VehicleStatus.ASSIGNED
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Vehicle or transfer was booked concurrently; refresh and try again")
    _event(db, user, t, "vehicle_reassigned" if previous not in (None, v.id) else "vehicle_assigned", a, key, request,
           previous_vehicle_id=previous, capacity_status=check["status"], override_reason=override_reason)
    return a


def _raise(code: int, detail: str):
    raise TransferError(code, detail)


def assign_driver(db: Session, user: User, transfer_id: int, driver_profile_id: int, key: str | None) -> FleetAssignment:
    t = _assignable_transfer(db, user, transfer_id)
    request = {"driver_id": driver_profile_id}
    if _replay(db, user, t, key, request):
        return live_assignment(db, t.id) or _raise(409, "The assignment created by this request is no longer active")
    if t.status not in ASSIGNABLE_TRANSFER:
        raise TransferError(409, f"Drivers can only be assigned to approved or ready-for-dispatch transfers (status {t.status.value})")
    a = live_assignment(db, t.id, lock=True)
    if a is None:
        raise TransferError(409, "Assign a vehicle before assigning a driver")
    v = db.scalar(select(Vehicle).where(Vehicle.id == a.vehicle_id).with_for_update())
    d = get_driver(db, user, driver_profile_id, lock=True)
    if a.driver_user_id == d.user_id:
        return a
    u = db.get(User, d.user_id)
    if not u.is_active or u.role != Role.DRIVER:
        raise TransferError(422, "Driver user is not an active driver")
    if d.availability != DriverAvailability.AVAILABLE:
        raise TransferError(409, f"Driver {d.driver_code} is not available ({d.availability.value})")
    if issues := blocking(driver_compliance(d, _dispatch_date(a.scheduled_dispatch_at))):
        raise TransferError(422, {"message": "Driving licence is not valid for the dispatch date", "issues": issues})
    if v.vehicle_type.value not in d.authorized_vehicle_types:
        raise TransferError(422, f"Driver {d.driver_code} is not authorized for {v.vehicle_type.value} vehicles")
    previous = a.driver_user_id
    if previous is not None:
        old = db.scalar(select(DriverProfile).where(DriverProfile.user_id == previous).with_for_update())
        if old is not None and old.availability == DriverAvailability.ASSIGNED:
            old.availability = DriverAvailability.AVAILABLE
    a.driver_user_id, a.assigned_by = d.user_id, user.id
    d.availability = DriverAvailability.ASSIGNED
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Driver was booked concurrently; refresh and try again")
    _event(db, user, t, "driver_reassigned" if previous else "driver_assigned", a, key, request,
           previous_driver_user_id=previous)
    from app.services import driver as driver_svc
    route = driver_svc.route_label(db, t.source_location_id, t.destination_location_id)
    driver_svc.notify(db, d.user_id, t.org_id, "trip.assigned", "New delivery assigned",
                      f"Transfer #{t.id}: {route}. It appears in your deliveries once dispatched.", f"assign:{a.id}:{d.user_id}")
    driver_svc.notify(db, previous, t.org_id, "trip.unassigned", "Delivery reassigned",
                      f"Transfer #{t.id} ({route}) was given to another driver.", f"unassign:{a.id}:{previous}")
    return a


def _free(db: Session, a: FleetAssignment, vehicle_to: VehicleStatus, driver_to: DriverAvailability,
          from_vehicle: tuple[VehicleStatus, ...], from_driver: tuple[DriverAvailability, ...]) -> None:
    v = db.scalar(select(Vehicle).where(Vehicle.id == a.vehicle_id).with_for_update())
    if v is not None and v.status in from_vehicle:
        v.status = vehicle_to
    if a.driver_user_id is not None:
        d = db.scalar(select(DriverProfile).where(DriverProfile.user_id == a.driver_user_id).with_for_update())
        if d is not None and d.availability in from_driver:
            d.availability = driver_to


def release(db: Session, user: User, transfer_id: int, reason: str) -> FleetAssignment:
    t = _assignable_transfer(db, user, transfer_id)
    a = live_assignment(db, t.id, lock=True)
    if a is None:
        raise TransferError(404, "No vehicle is assigned to this transfer")
    if a.status != AssignmentStatus.PLANNED:
        raise TransferError(409, "The shipment is already dispatched; its assignment can no longer be released")
    _release(db, user, t, a, reason)
    return a


def _release(db: Session, user: User | None, t: StockTransfer, a: FleetAssignment, reason: str) -> None:
    _free(db, a, VehicleStatus.AVAILABLE, DriverAvailability.AVAILABLE, (VehicleStatus.ASSIGNED,), (DriverAvailability.ASSIGNED,))
    a.status, a.released_at, a.release_reason = AssignmentStatus.RELEASED, utcnow(), reason
    _event(db, user, t, "released", a, reason=reason)
    from app.services import driver as driver_svc
    driver_svc.notify(db, a.driver_user_id, t.org_id, "trip.unassigned", "Delivery cancelled",
                      f"Transfer #{t.id} ({driver_svc.route_label(db, t.source_location_id, t.destination_location_id)}) "
                      "no longer needs you.", f"release:{a.id}")


def schedule(db: Session, user: User, transfer_ids: list[int], when: datetime | None) -> list[FleetAssignment]:
    out = []
    for tid in sorted(set(transfer_ids)):
        t = _assignable_transfer(db, user, tid)
        a = live_assignment(db, t.id, lock=True)
        if a is None or a.status != AssignmentStatus.PLANNED:
            raise TransferError(409, f"Transfer {tid} has no planned vehicle assignment")
        on = _dispatch_date(when)
        v = db.get(Vehicle, a.vehicle_id)
        if issues := blocking(vehicle_compliance(v, on)):
            raise TransferError(422, {"message": f"Vehicle {v.registration_number} documents expire before {on}", "issues": issues})
        a.scheduled_dispatch_at = when
        _event(db, user, t, "scheduled", a, scheduled_dispatch_at=when.isoformat() if when else None)
        out.append(a)
    return out


def readiness(db: Session, t: StockTransfer, a: FleetAssignment | None) -> dict:
    """Dispatch-readiness checklist for a planned shipment."""
    checks = [{"key": "transfer_ready", "label": "Transfer is ready for dispatch", "ok": t.status == TransferStatus.READY_FOR_DISPATCH}]
    v = db.get(Vehicle, a.vehicle_id) if a else None
    on = _dispatch_date(a.scheduled_dispatch_at if a else None)
    checks.append({"key": "vehicle_assigned", "label": "Vehicle assigned", "ok": v is not None})
    checks.append({"key": "vehicle_documents", "label": "Vehicle documents valid", "ok": bool(v) and not blocking(vehicle_compliance(v, on))})
    cap = (a.load or {}).get("capacity", {}).get("status") if a else None
    checks.append({"key": "capacity", "label": "Load fits the vehicle", "ok": cap == "ok" or (cap == "unknown" and bool(a.override_reason)),
                   "note": "verified by authorized override" if cap == "unknown" and a and a.override_reason else None})
    d = db.scalar(select(DriverProfile).where(DriverProfile.user_id == a.driver_user_id)) if a and a.driver_user_id else None
    checks.append({"key": "driver_assigned", "label": "Driver assigned", "ok": d is not None})
    checks.append({"key": "driver_license", "label": "Driving licence valid", "ok": bool(d) and not blocking(driver_compliance(d, on))})
    return {"ready": all(c["ok"] for c in checks), "checks": checks}


# --- lifecycle hooks (called from services.transfers; same transaction) ------------------------------------

def before_dispatch(db: Session, user: User, t: StockTransfer, driver_id: int | None) -> tuple[int | None, int | None, FleetAssignment | None]:
    """Returns (vehicle_id, driver_user_id, assignment). Legacy dispatch without a booking is unchanged."""
    a = live_assignment(db, t.id, lock=True)
    if a is None:
        return None, driver_id, None
    if driver_id is not None and a.driver_user_id is not None and driver_id != a.driver_user_id:
        raise TransferError(409, "assigned_driver_id differs from the driver booked for this shipment; reassign first")
    v = db.scalar(select(Vehicle).where(Vehicle.id == a.vehicle_id).with_for_update())
    if issues := blocking(vehicle_compliance(v)):
        raise TransferError(422, {"message": "Booked vehicle's documents are no longer valid", "issues": issues})
    driver_user = a.driver_user_id or driver_id
    if driver_user is not None:
        d = db.scalar(select(DriverProfile).where(DriverProfile.user_id == driver_user).with_for_update())
        if d is not None and (issues := blocking(driver_compliance(d))):
            raise TransferError(422, {"message": "Booked driver's licence is no longer valid", "issues": issues})
    return v.id, driver_user, a


def after_dispatch(db: Session, user: User, t: StockTransfer, shipment: Shipment, a: FleetAssignment | None) -> None:
    if a is None:
        return
    a.status, a.shipment_id = AssignmentStatus.DISPATCHED, shipment.id
    if a.driver_user_id is None and shipment.assigned_driver_id is not None:
        a.driver_user_id = shipment.assigned_driver_id
    _free(db, a, VehicleStatus.IN_TRANSIT, DriverAvailability.ON_TRIP,
          (VehicleStatus.ASSIGNED, VehicleStatus.AVAILABLE), (DriverAvailability.ASSIGNED, DriverAvailability.AVAILABLE))
    _event(db, user, t, "dispatched", a, shipment_id=shipment.id, shipment_reference=shipment.shipment_reference)
    from app.services import tracking  # Phase 6B: the dispatched booking becomes a trip
    tracking.create_for_shipment(db, user, t, shipment, a)


def on_arrival(db: Session, user: User, t: StockTransfer, shipment: Shipment, trigger: str) -> None:
    a = db.scalar(select(FleetAssignment).where(FleetAssignment.transfer_id == t.id,
                                                FleetAssignment.status == AssignmentStatus.DISPATCHED).with_for_update())
    if a is None:
        return
    _free(db, a, VehicleStatus.AVAILABLE, DriverAvailability.AVAILABLE, (VehicleStatus.IN_TRANSIT,), (DriverAvailability.ON_TRIP,))
    a.status = AssignmentStatus.COMPLETED
    _event(db, user, t, "completed", a, shipment_id=shipment.id, trigger=trigger)


def on_cancel(db: Session, user: User, t: StockTransfer) -> None:
    a = live_assignment(db, t.id, lock=True)
    if a is not None and a.status == AssignmentStatus.PLANNED:
        _release(db, user, t, a, "transfer cancelled")
