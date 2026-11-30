"""Phase 6A endpoints: vehicles, drivers, availability, and shipment (planned + dispatched) assignment."""
from collections import Counter
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_scoped_location, require_permission
from app.core.permissions import Perm, Role
from app.models import (
    AssignmentStatus, DriverAvailability, DriverProfile, FleetAssignment, FleetAssignmentEvent, StockTransfer, User,
    Vehicle, VehicleStatus, VehicleType,
)
from app.schemas import (
    AssignDriverIn, AssignmentEventOut, DriverCandidateOut, AssignmentOut, AssignVehicleIn, AvailabilityOut, DriverIn, DriverOut,
    DriverUpdate, FleetOverviewOut, QueueItemOut, ReasonIn, ScheduleIn, TransferOut, VehicleIn,
    VehicleOut, VehicleUpdate,
)
from app.services import fleet
from app.services import transfers as transfer_svc
from app.services.transfers import TransferError

router = APIRouter(tags=["fleet"])
IdemKey = Header(None, alias="Idempotency-Key", min_length=8, max_length=100)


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


def _assignment_out(db: Session, a: FleetAssignment, with_readiness: bool = True) -> AssignmentOut:
    v = db.get(Vehicle, a.vehicle_id)
    driver = db.get(User, a.driver_user_id) if a.driver_user_id else None
    t = db.get(StockTransfer, a.transfer_id)
    return AssignmentOut(
        **{c: getattr(a, c) for c in ("id", "transfer_id", "shipment_id", "vehicle_id", "driver_user_id", "status",
                                      "scheduled_dispatch_at", "load", "override_reason", "assigned_by", "released_at",
                                      "release_reason", "created_at", "updated_at")},
        vehicle_registration=v.registration_number, vehicle_type=v.vehicle_type,
        driver_name=driver.full_name if driver else None,
        readiness=fleet.readiness(db, t, a) if with_readiness and a.status == AssignmentStatus.PLANNED else None)


# --- vehicles ---------------------------------------------------------------------------------------

@router.get("/vehicles", response_model=list[VehicleOut])
def list_vehicles(q: str | None = None, status: VehicleStatus | None = None, vehicle_type: VehicleType | None = None,
                  location_id: int | None = None, limit: int = Query(100, le=500), offset: int = 0,
                  db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    stmt = fleet.visible_vehicles_stmt(db, user)
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.where(or_(Vehicle.registration_number.ilike(f"%{fleet.normalize_registration(q)}%"), Vehicle.make_model.ilike(term)))
    if status is not None:
        stmt = stmt.where(Vehicle.status == status)
    if vehicle_type is not None:
        stmt = stmt.where(Vehicle.vehicle_type == vehicle_type)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(Vehicle.home_location_id == location_id)
    return [fleet.present_vehicle(v) for v in db.scalars(stmt.order_by(Vehicle.registration_number).limit(limit).offset(offset))]


@router.post("/vehicles", response_model=VehicleOut, status_code=201)
def create_vehicle(body: VehicleIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_MANAGE))):
    with _tx(db):
        v = fleet.create_vehicle(db, user, body.model_dump())
        out = fleet.present_vehicle(v)
    return out


@router.get("/vehicles/{vehicle_id}", response_model=VehicleOut)
def get_vehicle(vehicle_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        out = fleet.present_vehicle(fleet.get_vehicle(db, user, vehicle_id))
    return out


@router.patch("/vehicles/{vehicle_id}", response_model=VehicleOut)
def update_vehicle(vehicle_id: int, body: VehicleUpdate, db: Session = Depends(get_db),
                   user: User = Depends(require_permission(Perm.FLEET_MANAGE))):
    with _tx(db):
        v = fleet.update_vehicle(db, user, vehicle_id, body.model_dump(exclude_unset=True))
        out = fleet.present_vehicle(v)
    return out


@router.get("/vehicles/{vehicle_id}/history", response_model=list[AssignmentEventOut])
def vehicle_history(vehicle_id: int, limit: int = Query(100, le=500), db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        v = fleet.get_vehicle(db, user, vehicle_id)
        rows = db.scalars(select(FleetAssignmentEvent).where(FleetAssignmentEvent.vehicle_id == v.id)
                          .order_by(FleetAssignmentEvent.id.desc()).limit(limit)).all()
    return rows


# --- drivers ----------------------------------------------------------------------------------------

@router.get("/drivers", response_model=list[DriverOut])
def list_drivers(q: str | None = None, availability: DriverAvailability | None = None, location_id: int | None = None,
                 limit: int = Query(100, le=500), offset: int = 0,
                 db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    stmt = fleet.visible_drivers_stmt(db, user).join(User, User.id == DriverProfile.user_id)
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.full_name.ilike(term), DriverProfile.driver_code.ilike(term)))
    if availability is not None:
        stmt = stmt.where(DriverProfile.availability == availability)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(DriverProfile.home_location_id == location_id)
    return [fleet.present_driver(db, user, d) for d in db.scalars(stmt.order_by(User.full_name).limit(limit).offset(offset))]


@router.post("/drivers", response_model=DriverOut, status_code=201)
def create_driver(body: DriverIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_MANAGE))):
    with _tx(db):
        d = fleet.create_driver(db, user, body.model_dump(mode="json") | {"license_expiry": body.license_expiry})
        out = fleet.present_driver(db, user, d)
    return out


@router.get("/drivers/candidates", response_model=list[DriverCandidateOut])
def driver_candidates(db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_MANAGE))):
    """Active users with the driver role and no driver profile yet (name + email only)."""
    has_profile = select(DriverProfile.user_id).where(DriverProfile.org_id == user.org_id)
    rows = db.scalars(select(User).where(User.org_id == user.org_id, User.role == Role.DRIVER, User.is_active,
                                         User.id.not_in(has_profile)).order_by(User.full_name)).all()
    return [{"user_id": u.id, "full_name": u.full_name, "email": u.email} for u in rows]


@router.get("/drivers/{driver_id}", response_model=DriverOut)
def get_driver(driver_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        out = fleet.present_driver(db, user, fleet.get_driver(db, user, driver_id))
    return out


@router.patch("/drivers/{driver_id}", response_model=DriverOut)
def update_driver(driver_id: int, body: DriverUpdate, db: Session = Depends(get_db),
                  user: User = Depends(require_permission(Perm.FLEET_MANAGE))):
    changes = body.model_dump(exclude_unset=True)
    if "authorized_vehicle_types" in changes and changes["authorized_vehicle_types"] is not None:
        changes["authorized_vehicle_types"] = [t.value for t in body.authorized_vehicle_types]
    with _tx(db):
        out = fleet.present_driver(db, user, fleet.update_driver(db, user, driver_id, changes))
    return out


@router.get("/drivers/{driver_id}/history", response_model=list[AssignmentEventOut])
def driver_history(driver_id: int, limit: int = Query(100, le=500), db: Session = Depends(get_db),
                   user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        d = fleet.get_driver(db, user, driver_id)
        rows = db.scalars(select(FleetAssignmentEvent).where(FleetAssignmentEvent.driver_user_id == d.user_id)
                          .order_by(FleetAssignmentEvent.id.desc()).limit(limit)).all()
    return rows


# --- overview / availability / queue / activity ------------------------------------------------------------

def _visible_transfer_ids(db: Session, user: User):
    return transfer_svc.visible_transfers_stmt(db, user).with_only_columns(StockTransfer.id)


@router.get("/fleet/overview", response_model=FleetOverviewOut)
def fleet_overview(db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    vehicles = db.scalars(fleet.visible_vehicles_stmt(db, user)).all()
    drivers = db.scalars(fleet.visible_drivers_stmt(db, user)).all()
    live = db.scalars(select(FleetAssignment).where(FleetAssignment.org_id == user.org_id,
                                                    FleetAssignment.status.in_(fleet.LIVE),
                                                    FleetAssignment.transfer_id.in_(_visible_transfer_ids(db, user)))).all()
    booked = {a.transfer_id for a in live}
    ready = db.scalars(transfer_svc.visible_transfers_stmt(db, user).where(StockTransfer.status.in_(fleet.ASSIGNABLE_TRANSFER))).all()
    compliance = []
    for v in vehicles:
        for i in fleet.vehicle_compliance(v):
            compliance.append({"kind": "vehicle", "id": v.id, "name": v.registration_number, **i})
    for d in drivers:
        for i in fleet.driver_compliance(d):
            compliance.append({"kind": "driver", "id": d.id, "name": d.driver_code, **i})
    compliance.sort(key=lambda c: (c["severity"] != "blocking", c["expires"]))
    return FleetOverviewOut(
        vehicles_total=len(vehicles), vehicles_by_status=dict(Counter(v.status.value for v in vehicles)),
        drivers_total=len(drivers), drivers_by_availability=dict(Counter(d.availability.value for d in drivers)),
        queue_unassigned=sum(1 for t in ready if t.id not in booked),
        planned_assignments=sum(1 for a in live if a.status == AssignmentStatus.PLANNED),
        dispatched_assignments=sum(1 for a in live if a.status == AssignmentStatus.DISPATCHED),
        compliance=compliance[:50])


def _load_out(load: dict) -> dict:
    return {"kg": str(load["kg"]), "m3": str(load["m3"]), "pallets": str(load["pallets"]), "missing": load["missing"]}


@router.get("/fleet/availability", response_model=AvailabilityOut)
def fleet_availability(transfer_id: int | None = None, location_id: int | None = None, db: Session = Depends(get_db),
                       user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        t = transfer_svc.get_visible(db, user, transfer_id) if transfer_id else None
        load = fleet.transfer_load(db, t) if t else None
        on = fleet._dispatch_date(None)
        vstmt = fleet.visible_vehicles_stmt(db, user).where(Vehicle.status == VehicleStatus.AVAILABLE)
        dstmt = fleet.visible_drivers_stmt(db, user).where(DriverProfile.availability == DriverAvailability.AVAILABLE)
        if location_id is not None:
            get_scoped_location(db, user, location_id)
            vstmt = vstmt.where(or_(Vehicle.home_location_id == location_id, Vehicle.home_location_id.is_(None)))
            dstmt = dstmt.where(or_(DriverProfile.home_location_id == location_id, DriverProfile.home_location_id.is_(None)))
        vehicles = []
        for v in db.scalars(vstmt.order_by(Vehicle.max_load_kg)):
            blockers = [i["label"] for i in fleet.blocking(fleet.vehicle_compliance(v, on))]
            cap = fleet.capacity_check(v, load) if load else None
            if cap and cap["status"] == "insufficient":
                blockers.append("Load exceeds vehicle capacity")
            vehicles.append({"vehicle": fleet.present_vehicle(v), "capacity": cap, "assignable": not blockers, "blockers": blockers})
        drivers = []
        for d in db.scalars(dstmt):
            u = db.get(User, d.user_id)
            blockers = [i["label"] for i in fleet.blocking(fleet.driver_compliance(d, on))]
            if not u.is_active:
                blockers.append("User account inactive")
            drivers.append({"driver": fleet.present_driver(db, user, d, u), "assignable": not blockers, "blockers": blockers})
    return AvailabilityOut(transfer_id=transfer_id, load=_load_out(load) if load else None, vehicles=vehicles, drivers=drivers)


@router.get("/fleet/queue", response_model=list[QueueItemOut])
def assignment_queue(view: str = Query("all", pattern="^(all|unassigned|planned)$"), location_id: int | None = None,
                     limit: int = Query(100, le=200), db: Session = Depends(get_db),
                     user: User = Depends(require_permission(Perm.FLEET_READ))):
    """Approved / ready-for-dispatch transfers (planned shipments) with their booking and readiness."""
    stmt = transfer_svc.visible_transfers_stmt(db, user).where(StockTransfer.status.in_(fleet.ASSIGNABLE_TRANSFER))
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(StockTransfer.source_location_id == location_id)
    out = []
    for t in db.scalars(stmt.order_by(StockTransfer.approved_at, StockTransfer.id).limit(limit)):
        a = fleet.live_assignment(db, t.id)
        if (view == "unassigned" and a) or (view == "planned" and not a):
            continue
        out.append(QueueItemOut(transfer=TransferOut.model_validate(t), load=_load_out(fleet.transfer_load(db, t)),
                                assignment=_assignment_out(db, a, with_readiness=False) if a else None,
                                readiness=fleet.readiness(db, t, a)))
    return out


@router.get("/fleet/assignments", response_model=list[AssignmentOut])
def fleet_assignments(status: AssignmentStatus | None = None, limit: int = Query(100, le=500), offset: int = 0,
                      db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    stmt = select(FleetAssignment).where(FleetAssignment.org_id == user.org_id,
                                         FleetAssignment.transfer_id.in_(_visible_transfer_ids(db, user)))
    if status is not None:
        stmt = stmt.where(FleetAssignment.status == status)
    return [_assignment_out(db, a) for a in db.scalars(stmt.order_by(FleetAssignment.updated_at.desc()).limit(limit).offset(offset))]


@router.patch("/fleet/assignments/schedule", response_model=list[AssignmentOut])
def schedule_dispatch(body: ScheduleIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_ASSIGN))):
    with _tx(db):
        rows = fleet.schedule(db, user, body.transfer_ids, body.scheduled_dispatch_at)
        out = [_assignment_out(db, a) for a in rows]
    return out


# --- assignment of a transfer's (planned) shipment -------------------------------------------------------

@router.get("/transfers/{transfer_id}/assignment", response_model=AssignmentOut | None)
def transfer_assignment(transfer_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        transfer_svc.get_visible(db, user, transfer_id)
        a = fleet.live_assignment(db, transfer_id)
        out = _assignment_out(db, a) if a else None
    return out


@router.post("/transfers/{transfer_id}/assign-vehicle", response_model=AssignmentOut)
def assign_vehicle(transfer_id: int, body: AssignVehicleIn, key: str | None = IdemKey, db: Session = Depends(get_db),
                   user: User = Depends(require_permission(Perm.FLEET_ASSIGN))):
    with _tx(db):
        a = fleet.assign_vehicle(db, user, transfer_id, body.vehicle_id, body.override_reason, body.scheduled_dispatch_at, key)
        out = _assignment_out(db, a)
    return out


@router.post("/transfers/{transfer_id}/assign-driver", response_model=AssignmentOut)
def assign_driver(transfer_id: int, body: AssignDriverIn, key: str | None = IdemKey, db: Session = Depends(get_db),
                  user: User = Depends(require_permission(Perm.FLEET_ASSIGN))):
    with _tx(db):
        a = fleet.assign_driver(db, user, transfer_id, body.driver_id, key)
        out = _assignment_out(db, a)
    return out


@router.post("/transfers/{transfer_id}/release-assignment", response_model=AssignmentOut)
def release_assignment(transfer_id: int, body: ReasonIn, db: Session = Depends(get_db),
                       user: User = Depends(require_permission(Perm.FLEET_ASSIGN))):
    with _tx(db):
        a = fleet.release(db, user, transfer_id, body.reason)
        out = _assignment_out(db, a, with_readiness=False)
    return out


@router.get("/transfers/{transfer_id}/assignment-history", response_model=list[AssignmentEventOut])
def transfer_assignment_history(transfer_id: int, db: Session = Depends(get_db),
                                user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        transfer_svc.get_visible(db, user, transfer_id)
        rows = db.scalars(select(FleetAssignmentEvent).where(FleetAssignmentEvent.transfer_id == transfer_id)
                          .order_by(FleetAssignmentEvent.id)).all()
    return rows


# Shipment-addressed variants: a shipment exists only after dispatch, so assignment through these routes is only
# possible while its transfer is still assignable (i.e. never, today); they exist for API symmetry and history.

def _shipment_transfer(db: Session, user: User, shipment_id: int) -> int:
    s = transfer_svc.get_shipment(db, user, shipment_id)
    return s.transfer_id


@router.post("/shipments/{shipment_id}/assign-vehicle", response_model=AssignmentOut)
def shipment_assign_vehicle(shipment_id: int, body: AssignVehicleIn, key: str | None = IdemKey, db: Session = Depends(get_db),
                            user: User = Depends(require_permission(Perm.FLEET_ASSIGN))):
    with _tx(db):
        a = fleet.assign_vehicle(db, user, _shipment_transfer(db, user, shipment_id), body.vehicle_id,
                                 body.override_reason, body.scheduled_dispatch_at, key)
        out = _assignment_out(db, a)
    return out


@router.post("/shipments/{shipment_id}/assign-driver", response_model=AssignmentOut)
def shipment_assign_driver(shipment_id: int, body: AssignDriverIn, key: str | None = IdemKey, db: Session = Depends(get_db),
                           user: User = Depends(require_permission(Perm.FLEET_ASSIGN))):
    with _tx(db):
        a = fleet.assign_driver(db, user, _shipment_transfer(db, user, shipment_id), body.driver_id, key)
        out = _assignment_out(db, a)
    return out


@router.get("/shipments/{shipment_id}/assignment-history", response_model=list[AssignmentEventOut])
def shipment_assignment_history(shipment_id: int, db: Session = Depends(get_db),
                                user: User = Depends(require_permission(Perm.FLEET_READ))):
    with _tx(db):
        tid = _shipment_transfer(db, user, shipment_id)
        rows = db.scalars(select(FleetAssignmentEvent).where(FleetAssignmentEvent.transfer_id == tid)
                          .order_by(FleetAssignmentEvent.id)).all()
    return rows

