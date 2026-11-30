"""Phase 7 robotic delivery endpoints (services.robotics). Simulation-first: nothing here moves a physical robot.

Staff (robots:* permissions, branch scope):
  POST /robot-zones, GET /robot-zones
  POST /robots, GET /robots, GET /robots/{id}, POST /robots/{id}/credentials, POST /robots/{id}/service-state
  GET /robots/{id}/telemetry, GET /robots/{id}/eligibility/{mission_id}
  POST /robots/{id}/emergency-stop, POST /robot-zones/{id}/emergency-stop, POST /robots/{id}/resume
  POST /orders/{id}/robot-mission, GET /robot-missions[/{id}], POST /robot-missions/{id}/loaded|cancel|reassign|recover|intervention
  GET /robot-incidents, POST /robot-incidents/{id}/resolve|escalate-refund, POST /robot-ops/sweep
Robot (X-Robot-Key, own data only):
  POST /robot/telemetry, GET /robot/mission, GET /robot/commands, POST /robot/commands/{id}/ack,
  POST /robot/missions/{id}/report/{report} (Idempotency-Key), POST /robot/missions/{id}/keypad-code
Customer (own order only):
  GET /customer/orders/{id}/robot-delivery, POST .../robot-delivery/unlock|confirm-pickup|report-issue
"""
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.commerce import current_customer
from app.api.v1.tracking import _tx
from app.core.db import get_db
from app.core.deps import accessible_location_ids, require_permission
from app.core.permissions import Perm
from app.models import Customer, User
from app.models.robotics import MissionStatus, Robot, RobotIncident, RobotMission, RobotTelemetry, RobotZone
from app.services import robotics as svc
from app.services.transfers import TransferError

staff = APIRouter(tags=["robotic delivery"])
robot = APIRouter(prefix="/robot", tags=["robot channel"])
customer = APIRouter(prefix="/customer", tags=["customer"])
Key = Header(..., alias="Idempotency-Key", min_length=8, max_length=100)
OptKey = Header(None, alias="Idempotency-Key", min_length=8, max_length=100)
READ = Depends(require_permission(Perm.ROBOTS_READ))
MANAGE = Depends(require_permission(Perm.ROBOTS_MANAGE))
DISPATCH = Depends(require_permission(Perm.ROBOTS_DISPATCH))
SAFETY = Depends(require_permission(Perm.ROBOTS_SAFETY))


def current_robot(x_robot_key: str | None = Header(None, alias="X-Robot-Key"), db: Session = Depends(get_db)) -> Robot:
    try:
        return svc.authenticate_robot(db, x_robot_key)
    except TransferError as e:
        raise HTTPException(e.status_code, e.detail)


# --- request bodies -----------------------------------------------------------------------------------------------------

class ZoneIn(BaseModel):
    code: str = Field(min_length=2, max_length=30)
    name: str = Field(min_length=2, max_length=120)
    base_location_id: int
    center_lat: Decimal = Field(ge=-90, le=90)
    center_lng: Decimal = Field(ge=-180, le=180)
    radius_m: int = Field(gt=0, le=20000)
    postal_codes: list[str] = Field(min_length=1, max_length=500)
    max_speed_kmh: Decimal | None = Field(None, gt=0)


class RobotIn(BaseModel):
    zone_id: int
    code: str = Field(min_length=2, max_length=30)
    name: str = Field(min_length=2, max_length=120)
    oem: str | None = Field(None, max_length=80)
    model: str | None = Field(None, max_length=80)
    is_simulated: bool = True
    capabilities: list[str] = Field(default_factory=list, max_length=20)
    payload_capacity_kg: Decimal = Field(gt=0, le=1000)
    compartments: int = Field(1, ge=1, le=20)
    max_speed_kmh: Decimal | None = Field(None, gt=0)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class ServiceStateIn(ReasonIn):
    state: str


class MissionIn(BaseModel):
    payload_kg: Decimal = Field(gt=0, le=1000)
    required_capabilities: list[str] = Field(default_factory=list, max_length=20)
    robot_id: int | None = None
    scheduled_for: datetime | None = None


class ReassignIn(ReasonIn):
    robot_id: int


class RecoverIn(BaseModel):
    outcome: str
    note: str = Field(min_length=3, max_length=300)


class NoteIn(BaseModel):
    note: str = Field(min_length=3, max_length=1000)


class TelemetryEvent(BaseModel):
    seq: int = Field(ge=1)
    recorded_at: datetime
    lat: float | None = None
    lng: float | None = None
    battery_pct: int | None = Field(None, ge=0, le=100)
    speed_kmh: Decimal | None = Field(None, ge=0, le=100)
    charging: bool | None = None
    compartment_locked: bool | None = None
    fault_code: str | None = Field(None, max_length=60)
    estop_engaged: bool | None = None


class TelemetryIn(BaseModel):
    events: list[TelemetryEvent] = Field(min_length=1, max_length=svc.MAX_TELEMETRY_BATCH)


class AckIn(BaseModel):
    nonce: str = Field(min_length=8, max_length=64)
    accepted: bool = True
    message: str | None = Field(None, max_length=300)


class ReportIn(BaseModel):
    detail: str | None = Field(None, max_length=300)
    lat: float | None = None
    lng: float | None = None


class CodeIn(BaseModel):
    code: str = Field(min_length=4, max_length=12)


class IssueIn(BaseModel):
    detail: str = Field(min_length=3, max_length=500)


def _dump(model: BaseModel) -> dict:
    return model.model_dump(mode="json", exclude_none=True)


# --- staff: zones & robots ----------------------------------------------------------------------------------------------

@staff.post("/robot-zones", status_code=201)
def create_zone(body: ZoneIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        z = svc.create_zone(db, user, _dump(body))
        out = {"id": z.id, "code": z.code, "radius_m": z.radius_m, "max_speed_kmh": z.max_speed_kmh, "postal_codes": z.postal_codes}
    return out


@staff.get("/robot-zones")
def list_zones(db: Session = Depends(get_db), user: User = READ):
    allowed = accessible_location_ids(db, user)
    stmt = select(RobotZone).where(RobotZone.org_id == user.org_id)
    if allowed is not None:
        stmt = stmt.where(RobotZone.base_location_id.in_(allowed))
    return [{"id": z.id, "code": z.code, "name": z.name, "base_location_id": z.base_location_id, "radius_m": z.radius_m,
             "max_speed_kmh": z.max_speed_kmh, "postal_codes": z.postal_codes, "is_active": z.is_active} for z in db.scalars(stmt.order_by(RobotZone.id))]


@staff.post("/robots", status_code=201)
def register(body: RobotIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        r, cred = svc.register_robot(db, user, _dump(body))
        out = {**svc.robot_view(db, r), "credentials": cred, "credentials_note": "Shown once. Store them in the robot's secure element."}
    return out


@staff.get("/robots")
def list_robots(zone_id: int | None = None, db: Session = Depends(get_db), user: User = READ):
    allowed = accessible_location_ids(db, user)
    stmt = select(Robot).join(RobotZone, RobotZone.id == Robot.zone_id).where(Robot.org_id == user.org_id)
    if allowed is not None:
        stmt = stmt.where(RobotZone.base_location_id.in_(allowed))
    if zone_id is not None:
        stmt = stmt.where(Robot.zone_id == zone_id)
    return [svc.robot_view(db, r) for r in db.scalars(stmt.order_by(Robot.id))]


@staff.get("/robots/{robot_id}")
def get_robot(robot_id: int, db: Session = Depends(get_db), user: User = READ):
    with _tx(db):
        out = svc.robot_view(db, svc.get_robot(db, user, robot_id))
    return out


@staff.post("/robots/{robot_id}/credentials")
def rotate(robot_id: int, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        r, cred = svc.rotate_credentials(db, user, robot_id)
        out = {**svc.robot_view(db, r), "credentials": cred}
    return out


@staff.post("/robots/{robot_id}/service-state")
def service_state(robot_id: int, body: ServiceStateIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = svc.robot_view(db, svc.set_service_state(db, user, robot_id, body.state, body.reason))
    return out


@staff.get("/robots/{robot_id}/telemetry")
def telemetry(robot_id: int, limit: int = Query(100, le=500), db: Session = Depends(get_db), user: User = READ):
    with _tx(db):
        r = svc.get_robot(db, user, robot_id)
        rows = db.scalars(select(RobotTelemetry).where(RobotTelemetry.robot_id == r.id).order_by(RobotTelemetry.seq.desc()).limit(limit)).all()
        out = [{"seq": t.seq, "recorded_at": t.recorded_at, "lat": t.lat, "lng": t.lng, "battery_pct": t.battery_pct, "speed_kmh": t.speed_kmh,
                "charging": t.charging, "fault_code": t.fault_code, "estop_engaged": t.estop_engaged, "mission_id": t.mission_id} for t in rows]
    return out


@staff.get("/robots/{robot_id}/eligibility/{mission_id}")
def eligibility(robot_id: int, mission_id: int, db: Session = Depends(get_db), user: User = READ):
    with _tx(db):
        reason = svc.robot_ineligibility(db, svc.get_robot(db, user, robot_id), svc.get_mission(db, user, mission_id))
    return {"eligible": reason is None, "reason": reason}


# --- staff: safety ------------------------------------------------------------------------------------------------------

@staff.post("/robots/{robot_id}/emergency-stop")
def estop(robot_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = SAFETY):
    with _tx(db):
        out = svc.robot_view(db, svc.emergency_stop(db, user, robot_id, body.reason))
    return out


@staff.post("/robot-zones/{zone_id}/emergency-stop")
def estop_zone(zone_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = SAFETY):
    with _tx(db):
        out = {"stopped_robot_ids": svc.emergency_stop_zone(db, user, zone_id, body.reason)}
    return out


@staff.post("/robots/{robot_id}/resume")
def resume(robot_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = svc.robot_view(db, svc.resume(db, user, robot_id, body.reason))
    return out


# --- staff: missions ----------------------------------------------------------------------------------------------------

@staff.post("/orders/{order_id}/robot-mission", status_code=201)
def create_mission(order_id: int, body: MissionIn, key: str | None = OptKey, db: Session = Depends(get_db), user: User = DISPATCH):
    with _tx(db):
        out = svc.mission_view(db, svc.create_mission(db, user, order_id, _dump(body), key))
    return out


@staff.get("/robot-missions")
def list_missions(status: MissionStatus | None = None, intervention: bool | None = None, limit: int = Query(50, le=200), offset: int = 0,
                  db: Session = Depends(get_db), user: User = READ):
    stmt = select(RobotMission).where(RobotMission.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(RobotMission.location_id.in_(allowed))
    if status is not None:
        stmt = stmt.where(RobotMission.status == status)
    if intervention is not None:
        stmt = stmt.where(RobotMission.intervention_required.is_(intervention))
    return [svc.mission_view(db, m) for m in db.scalars(stmt.order_by(RobotMission.id.desc()).limit(limit).offset(offset))]


@staff.get("/robot-missions/{mission_id}")
def get_mission(mission_id: int, db: Session = Depends(get_db), user: User = READ):
    with _tx(db):
        out = svc.mission_view(db, svc.get_mission(db, user, mission_id), events=True)
    return out


@staff.post("/robot-missions/{mission_id}/loaded")
def loaded(mission_id: int, key: str = Key, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_FULFILL))):
    with _tx(db):
        out = svc.mission_view(db, svc.confirm_loaded(db, user, mission_id, key))
    return out


@staff.post("/robot-missions/{mission_id}/cancel")
def cancel(mission_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = DISPATCH):
    with _tx(db):
        out = svc.mission_view(db, svc.cancel_mission(db, user, mission_id, body.reason))
    return out


@staff.post("/robot-missions/{mission_id}/reassign")
def reassign(mission_id: int, body: ReassignIn, db: Session = Depends(get_db), user: User = DISPATCH):
    with _tx(db):
        out = svc.mission_view(db, svc.reassign(db, user, mission_id, body.robot_id, body.reason))
    return out


@staff.post("/robot-missions/{mission_id}/recover")
def recover(mission_id: int, body: RecoverIn, db: Session = Depends(get_db), user: User = DISPATCH):
    with _tx(db):
        out = svc.mission_view(db, svc.recover(db, user, mission_id, body.outcome, body.note))
    return out


@staff.post("/robot-missions/{mission_id}/intervention")
def intervention(mission_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = SAFETY):
    with _tx(db):
        out = svc.mission_view(db, svc.request_intervention(db, user, mission_id, body.reason))
    return out


@staff.get("/robot-incidents")
def incidents(open_only: bool = True, db: Session = Depends(get_db), user: User = READ):
    stmt = select(RobotIncident).where(RobotIncident.org_id == user.org_id)
    if open_only:
        stmt = stmt.where(RobotIncident.resolved_at.is_(None))
    allowed = accessible_location_ids(db, user)
    rows = []
    for i in db.scalars(stmt.order_by(RobotIncident.id.desc()).limit(200)):
        m = db.get(RobotMission, i.mission_id) if i.mission_id else None
        if allowed is not None and m is not None and m.location_id not in allowed:
            continue
        rows.append({"id": i.id, "kind": i.kind.value, "severity": i.severity, "summary": i.summary, "robot_id": i.robot_id,
                     "mission_id": i.mission_id, "order_id": i.order_id, "created_at": i.created_at, "resolved_at": i.resolved_at,
                     "refund_escalated": i.refund_escalated})
    return rows


@staff.post("/robot-incidents/{incident_id}/resolve")
def resolve(incident_id: int, body: NoteIn, db: Session = Depends(get_db), user: User = SAFETY):
    with _tx(db):
        i = svc.resolve_incident(db, user, incident_id, body.note)
        out = {"id": i.id, "resolved_at": i.resolved_at}
    return out


@staff.post("/robot-incidents/{incident_id}/escalate-refund")
def escalate_refund(incident_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_CANCEL))):
    with _tx(db):
        i = svc.escalate_refund(db, user, incident_id, body.reason)
        out = {"id": i.id, "refund_escalated": i.refund_escalated}
    return out


@staff.post("/robot-ops/sweep")
def sweep(db: Session = Depends(get_db), user: User = MANAGE):
    """Manual trigger of the safety sweep (normally run by scripts/robot_sweep.py)."""
    with _tx(db):
        out = svc.run_safety_sweep(db)
    return out


# --- robot channel ------------------------------------------------------------------------------------------------------

@robot.post("/telemetry")
def ingest(body: TelemetryIn, db: Session = Depends(get_db), r: Robot = Depends(current_robot)):
    with _tx(db):
        out = svc.ingest_telemetry(db, r, [e.model_dump() for e in body.events])
    return out


@robot.get("/mission")
def my_mission(db: Session = Depends(get_db), r: Robot = Depends(current_robot)):
    m = svc._holding_mission(db, r.id)
    if m is None:
        return None
    z = db.get(RobotZone, m.zone_id)
    return {"id": m.id, "status": m.status.value, "payload_kg": m.payload_kg, "intervention_required": m.intervention_required,
            "zone": {"center_lat": z.center_lat, "center_lng": z.center_lng, "radius_m": z.radius_m},
            "speed_limit_kmh": svc.effective_speed_limit(r, z)}


@robot.get("/commands")
def commands(db: Session = Depends(get_db), r: Robot = Depends(current_robot)):
    with _tx(db):
        out = svc.pending_commands(db, r)
    return out


@robot.post("/commands/{command_id}/ack")
def ack(command_id: int, body: AckIn, db: Session = Depends(get_db), r: Robot = Depends(current_robot)):
    with _tx(db):
        c = svc.acknowledge_command(db, r, command_id, body.nonce, body.accepted, body.message)
        out = {"id": c.id, "status": c.status.value}
    return out


@robot.post("/missions/{mission_id}/report/{report}")
def report(mission_id: int, report: str, body: ReportIn | None = None, key: str = Key, db: Session = Depends(get_db),
           r: Robot = Depends(current_robot)):
    with _tx(db):
        m = svc.robot_report(db, r, mission_id, report, _dump(body) if body else {}, key)
        out = {"id": m.id, "status": m.status.value}
    return out


@robot.post("/missions/{mission_id}/keypad-code")
def keypad(mission_id: int, body: CodeIn, db: Session = Depends(get_db), r: Robot = Depends(current_robot)):
    try:
        out = svc.verify_keypad_code(db, r, mission_id, body.code)
        db.commit()
        return out
    except TransferError as e:
        if e.status_code in (403, 423):
            db.commit()          # keep the wrong-attempt count / lockout: never roll it back
        else:
            db.rollback()
        raise HTTPException(e.status_code, e.detail)


# --- customer -----------------------------------------------------------------------------------------------------------

@customer.get("/orders/{order_id}/robot-delivery")
def customer_view(order_id: int, db: Session = Depends(get_db), c: Customer = Depends(current_customer)):
    with _tx(db):
        out = svc.customer_view(db, c, order_id)
    return out


@customer.post("/orders/{order_id}/robot-delivery/unlock")
def customer_unlock(order_id: int, db: Session = Depends(get_db), c: Customer = Depends(current_customer)):
    with _tx(db):
        out = svc.customer_unlock(db, c, order_id)
    return out


@customer.post("/orders/{order_id}/robot-delivery/confirm-pickup")
def customer_confirm(order_id: int, db: Session = Depends(get_db), c: Customer = Depends(current_customer)):
    with _tx(db):
        out = svc.customer_confirm_pickup(db, c, order_id)
    return out


@customer.post("/orders/{order_id}/robot-delivery/report-issue")
def customer_issue(order_id: int, body: IssueIn, db: Session = Depends(get_db), c: Customer = Depends(current_customer)):
    with _tx(db):
        out = svc.customer_report_issue(db, c, order_id, body.detail)
    return out
