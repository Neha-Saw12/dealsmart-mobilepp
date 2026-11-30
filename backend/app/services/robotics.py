"""Phase 7: robotic delivery orchestration (simulation-first; physical deployment BLOCKED).

Generic delivery-agent rule: an order has ONE live delivery agent - a driver `CustomerDelivery` or a `RobotMission`.
A mission moves the order with `commerce.delivery_transition(..., via="robot")`: loaded at the branch -> dispatched
(stock leaves the branch), departed -> out for delivery, collected -> delivered; a failed handover / cancellation with
the goods aboard puts the order on hold (delivery_failed exception) exactly like a driver's failed attempt, so the
existing branch resolution, cancellation and refund rules apply unchanged. The accountable actor recorded on order
history is the operator who dispatched the mission.

Robot channel: a robot authenticates with its own API key (only a SHA-256 is stored; rotation revokes the old one). It
pushes telemetry/heartbeats and mission milestones, polls commands and acknowledges them with the command's nonce.
Commands carry an HMAC (key derived per robot + credential version, given to the robot once) so a robot can reject a
forged instruction. Every safety rule here is software policy on reported telemetry; it does not, and cannot, make a
physical robot safe - that requires certified on-board controls and supervised trials.
"""
import hashlib
import hmac
import json
import math
import secrets
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import accessible_location_ids, get_scoped_location
from app.core.permissions import Perm, has_permission
from app.models import (
    Customer, CustomerDelivery, FulfillmentType, Order, OrderExceptionKind, OrderStatus, PaymentMethod, PaymentStatus, User,
)
from app.models.common import utcnow
from app.models.robotics import (
    LIVE_MISSION, ROBOT_HOLDING, CommandKind, CommandStatus, IncidentKind, MissionStatus, Robot, RobotCommand, RobotIncident,
    RobotMission, RobotMissionEvent, RobotStatus, RobotTelemetry, RobotZone,
)
from app.services import audit, commerce
from app.services.transfers import TransferError

M, R, O = MissionStatus, RobotStatus, OrderStatus  # noqa: E741
ASSIGNABLE_ORDER = (O.CONFIRMED, O.PICKING, O.PACKED, O.READY_FOR_DISPATCH)
GOODS_ABOARD = (M.EN_ROUTE, M.ARRIVED, M.RETURNING)
SPEED_TOLERANCE_KMH = Decimal("0.5")
MAX_TELEMETRY_BATCH = 100
CAPABILITIES = {"sidewalk", "road_crossing", "insulated_compartment", "cold_compartment", "night_operation", "stairs", "lift"}
ROBOT_REPORTS = {"departed", "arrived", "pickup_confirmed", "handover_timeout", "returned_to_base", "at_base", "route_interrupted",
                 "intervention_requested"}


# --- small helpers ------------------------------------------------------------------------------------------------------

def _require(user: User, perm: Perm) -> None:
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _distance_m(lat1, lng1, lat2, lng2) -> float:
    """Haversine distance in metres."""
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp, dl = p2 - p1, math.radians(float(lng2) - float(lng1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(a))


def effective_speed_limit(robot: Robot, zone: RobotZone) -> Decimal:
    caps = [Decimal(str(settings.robot_default_max_speed_kmh)), Decimal(zone.max_speed_kmh)]
    if robot.max_speed_kmh is not None:
        caps.append(Decimal(robot.max_speed_kmh))
    return min(caps)


def _event(db: Session, org_id: int, action: str, actor_type: str, *, mission: RobotMission | None = None, robot_id: int | None = None,
           user: User | None = None, customer: Customer | None = None, key: str | None = None, **details) -> None:
    db.add(RobotMissionEvent(org_id=org_id, mission_id=mission.id if mission else None,
                             robot_id=robot_id if robot_id is not None else (mission.robot_id if mission else None), action=action,
                             actor_type=actor_type, actor_user_id=user.id if user else None,
                             actor_customer_id=customer.id if customer else None, idempotency_key=key,
                             details=json.loads(json.dumps(details, default=str))))


def _flush(db: Session) -> None:
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "This request was already processed or conflicts with a concurrent change; refresh and retry")


def _replay(db: Session, org_id: int, key: str | None) -> RobotMissionEvent | None:
    if not key:
        return None
    return db.scalar(select(RobotMissionEvent).where(RobotMissionEvent.org_id == org_id, RobotMissionEvent.idempotency_key == key))


def _notify_ops(db: Session, org_id: int, location_id: int | None, title: str, body: str, dedup: str, severity: str = "critical") -> None:
    """In-app notification to every active user who may act on robot safety in that branch's scope."""
    from app.models import User as U
    from app.services.alerts import _insert_notification
    for u in db.scalars(select(U).where(U.org_id == org_id, U.is_active.is_(True))):
        if not has_permission(u.role, Perm.ROBOTS_SAFETY):
            continue
        scope = accessible_location_ids(db, u)
        if scope is not None and location_id is not None and location_id not in scope:
            continue
        _insert_notification(db, u.id, org_id=org_id, kind="robot.incident", severity=severity, title=title[:200], body=body[:1000],
                             location_id=location_id, alert_id=None, dedup_key=dedup[:200])


def _incident(db: Session, org_id: int, kind: IncidentKind, severity: str, summary: str, *, robot: Robot | None = None,
              mission: RobotMission | None = None, location_id: int | None = None) -> RobotIncident | None:
    """One open incident per (kind, robot/mission); notifies operators once."""
    dedup = f"{kind.value}:{mission.id if mission else '-'}:{robot.id if robot else '-'}"
    if db.scalar(select(RobotIncident.id).where(RobotIncident.org_id == org_id, RobotIncident.dedup_key == dedup,
                                                RobotIncident.resolved_at.is_(None))):
        return None
    inc = RobotIncident(org_id=org_id, robot_id=robot.id if robot else None, mission_id=mission.id if mission else None,
                        order_id=mission.order_id if mission else None, kind=kind, severity=severity, summary=summary[:500], dedup_key=dedup)
    db.add(inc)
    db.flush()
    _event(db, org_id, "incident_opened", "system", mission=mission, robot_id=robot.id if robot else None, incident_id=inc.id,
           kind=kind.value, severity=severity)
    _notify_ops(db, org_id, location_id or (mission.location_id if mission else None),
                f"Robot incident: {kind.value.replace('_', ' ')}", summary, f"robot-incident:{inc.id}", severity)
    return inc


def _flag_intervention(db: Session, m: RobotMission | None, reason: str) -> None:
    if m is not None and m.status.name in LIVE_MISSION:
        m.intervention_required, m.intervention_reason, m.version = True, reason[:300], m.version + 1


# --- command channel ----------------------------------------------------------------------------------------------------

def command_signing_key(robot: Robot) -> str:
    """Per-robot key the robot uses to verify commands; derived (never stored) and changes on credential rotation."""
    return hmac.new(settings.jwt_secret.encode(), f"robot-cmd:{robot.id}:{robot.credential_version}".encode(), hashlib.sha256).hexdigest()


def _sign(robot: Robot, cmd: RobotCommand) -> str:
    msg = "|".join([str(robot.id), cmd.kind.value, cmd.nonce, cmd.expires_at.isoformat(), json.dumps(cmd.payload, sort_keys=True)])
    return hmac.new(command_signing_key(robot).encode(), msg.encode(), hashlib.sha256).hexdigest()


def issue_command(db: Session, robot: Robot, kind: CommandKind, *, mission: RobotMission | None = None, payload: dict | None = None,
                  issued_by: User | None = None, issued_by_type: str = "operator", reason: str | None = None,
                  ttl_seconds: int | None = None) -> RobotCommand:
    now = utcnow()
    if kind == CommandKind.EMERGENCY_STOP:   # an e-stop supersedes every other pending instruction
        for c in db.scalars(select(RobotCommand).where(RobotCommand.robot_id == robot.id, RobotCommand.status == CommandStatus.PENDING,
                                                       RobotCommand.kind != CommandKind.EMERGENCY_STOP)):
            c.status, c.resolved_at = CommandStatus.SUPERSEDED, now
    ttl = ttl_seconds or (24 * 3600 if kind == CommandKind.EMERGENCY_STOP else settings.robot_command_ttl_seconds)
    cmd = RobotCommand(org_id=robot.org_id, robot_id=robot.id, mission_id=mission.id if mission else None, kind=kind,
                       priority=100 if kind == CommandKind.EMERGENCY_STOP else 10 if kind == CommandKind.RETURN_TO_BASE else 0,
                       payload=payload or {}, nonce=secrets.token_hex(16), signature="", status=CommandStatus.PENDING,
                       issued_by_type=issued_by_type, issued_by=issued_by.id if issued_by else None, reason=(reason or "")[:300] or None,
                       issued_at=now, expires_at=now + timedelta(seconds=ttl))
    cmd.signature = _sign(robot, cmd)
    db.add(cmd)
    db.flush()
    _event(db, robot.org_id, f"command_{kind.value}", issued_by_type, mission=mission, robot_id=robot.id, user=issued_by,
           command_id=cmd.id, reason=reason)
    return cmd


def pending_commands(db: Session, robot: Robot) -> list[dict]:
    now = utcnow()
    out = []
    for c in db.scalars(select(RobotCommand).where(RobotCommand.robot_id == robot.id, RobotCommand.status == CommandStatus.PENDING)
                        .order_by(RobotCommand.priority.desc(), RobotCommand.issued_at)):
        if c.expires_at <= now:
            c.status, c.resolved_at = CommandStatus.EXPIRED, now
            continue
        c.delivered_at = c.delivered_at or now
        out.append({"id": c.id, "kind": c.kind.value, "mission_id": c.mission_id, "payload": c.payload, "nonce": c.nonce,
                    "expires_at": c.expires_at.isoformat(), "signature": c.signature})
    return out


def acknowledge_command(db: Session, robot: Robot, command_id: int, nonce: str, accepted: bool, message: str | None) -> RobotCommand:
    c = db.scalar(select(RobotCommand).where(RobotCommand.id == command_id, RobotCommand.robot_id == robot.id).with_for_update())
    if c is None or not hmac.compare_digest(c.nonce, nonce or ""):
        raise TransferError(404, "Command not found")
    if c.status in (CommandStatus.ACKNOWLEDGED, CommandStatus.REJECTED):
        return c                                                    # retried acknowledgement: no-op
    if c.status != CommandStatus.PENDING or c.expires_at <= utcnow():
        raise TransferError(410, "Command expired or superseded")
    if not accepted and not (message or "").strip():
        raise TransferError(422, "A rejected command must say why")
    c.status, c.resolved_at, c.robot_response = (CommandStatus.ACKNOWLEDGED if accepted else CommandStatus.REJECTED), utcnow(), (message or None)
    _event(db, robot.org_id, "command_acknowledged" if accepted else "command_rejected", "robot", robot_id=robot.id,
           mission=db.get(RobotMission, c.mission_id) if c.mission_id else None, command_id=c.id, kind=c.kind.value, message=message)
    if not accepted and c.kind in (CommandKind.EMERGENCY_STOP, CommandKind.RETURN_TO_BASE, CommandKind.CANCEL_MISSION):
        _incident(db, robot.org_id, IncidentKind.INTERVENTION_REQUESTED, "critical",
                  f"Robot {robot.code} rejected a {c.kind.value.replace('_', ' ')} command: {message}", robot=robot,
                  mission=db.get(RobotMission, c.mission_id) if c.mission_id else None)
    return c


# --- zones & robots -----------------------------------------------------------------------------------------------------

def create_zone(db: Session, user: User, body: dict) -> RobotZone:
    _require(user, Perm.ROBOTS_MANAGE)
    loc = get_scoped_location(db, user, body["base_location_id"])
    cap = Decimal(str(settings.robot_default_max_speed_kmh))
    speed = Decimal(str(body.get("max_speed_kmh") or cap))
    if speed <= 0 or speed > cap:
        raise TransferError(422, f"Zone speed limit must be above 0 and at most the platform limit of {cap} km/h")
    codes = sorted({str(p).strip() for p in body.get("postal_codes") or [] if str(p).strip()})
    if not codes:
        raise TransferError(422, "List the postal codes robots may deliver to")
    z = RobotZone(org_id=user.org_id, code=body["code"].strip().upper(), name=body["name"].strip(), base_location_id=loc.id,
                  center_lat=Decimal(str(body["center_lat"])), center_lng=Decimal(str(body["center_lng"])), radius_m=int(body["radius_m"]),
                  postal_codes=codes, max_speed_kmh=speed, created_by=user.id)
    db.add(z)
    _flush(db)
    audit.record(db, user, user.org_id, "robot_zone.created", "robot_zone", z.id, loc.id, {"code": z.code, "radius_m": z.radius_m})
    return z


def _zone(db: Session, user: User, zone_id: int) -> RobotZone:
    z = db.get(RobotZone, zone_id)
    if z is None or z.org_id != user.org_id:
        raise TransferError(404, "Robot zone not found")
    get_scoped_location(db, user, z.base_location_id)              # branch scope (404 outside it)
    return z


def _issue_credential(robot: Robot) -> str:
    secret = secrets.token_urlsafe(32)
    key = f"rbt_{robot.id}_{secret}"
    robot.credential_hash, robot.credential_version, robot.credential_issued_at = _hash(key), robot.credential_version + 1, utcnow()
    return key


def register_robot(db: Session, user: User, body: dict) -> tuple[Robot, dict]:
    _require(user, Perm.ROBOTS_MANAGE)
    zone = _zone(db, user, body["zone_id"])
    caps = list(dict.fromkeys(body.get("capabilities") or []))
    if set(caps) - CAPABILITIES:
        raise TransferError(422, f"Unknown capabilities: {', '.join(sorted(set(caps) - CAPABILITIES))}")
    cap = Decimal(str(settings.robot_default_max_speed_kmh))
    if body.get("max_speed_kmh") is not None and not (0 < Decimal(str(body["max_speed_kmh"])) <= cap):
        raise TransferError(422, f"Robot speed limit must be above 0 and at most {cap} km/h")
    r = Robot(org_id=user.org_id, zone_id=zone.id, code=body["code"].strip().upper(), name=body["name"].strip(), oem=body.get("oem"),
              model=body.get("model"), is_simulated=bool(body.get("is_simulated", True)), capabilities=caps,
              payload_capacity_kg=Decimal(str(body["payload_capacity_kg"])), compartments=int(body.get("compartments") or 1),
              max_speed_kmh=Decimal(str(body["max_speed_kmh"])) if body.get("max_speed_kmh") is not None else None,
              status=R.OFFLINE, status_reason="awaiting_first_heartbeat", registered_by=user.id, version=0)
    db.add(r)
    _flush(db)
    key = _issue_credential(r)
    audit.record(db, user, user.org_id, "robot.registered", "robot", r.id, zone.base_location_id,
                 {"code": r.code, "simulated": r.is_simulated, "capabilities": caps})
    return r, {"api_key": key, "command_signing_key": command_signing_key(r)}


def get_robot(db: Session, user: User, robot_id: int, lock: bool = False) -> Robot:
    stmt = select(Robot).where(Robot.id == robot_id, Robot.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    r = db.scalar(stmt)
    if r is None:
        raise TransferError(404, "Robot not found")
    _zone(db, user, r.zone_id)
    return r


def rotate_credentials(db: Session, user: User, robot_id: int) -> tuple[Robot, dict]:
    _require(user, Perm.ROBOTS_MANAGE)
    r = get_robot(db, user, robot_id, lock=True)
    if r.status == R.RETIRED:
        raise TransferError(409, "A retired robot cannot get new credentials")
    key = _issue_credential(r)
    for c in db.scalars(select(RobotCommand).where(RobotCommand.robot_id == r.id, RobotCommand.status == CommandStatus.PENDING)):
        c.status, c.resolved_at = CommandStatus.SUPERSEDED, utcnow()   # signed with the old key
    audit.record(db, user, user.org_id, "robot.credentials_rotated", "robot", r.id, None, {"credential_version": r.credential_version})
    return r, {"api_key": key, "command_signing_key": command_signing_key(r)}


def set_service_state(db: Session, user: User, robot_id: int, state: str, reason: str) -> Robot:
    """maintenance on/off, retire. A robot holding a mission cannot be taken out of service silently."""
    _require(user, Perm.ROBOTS_MANAGE)
    r = get_robot(db, user, robot_id, lock=True)
    if state not in ("maintenance", "in_service", "retired"):
        raise TransferError(422, "state must be maintenance, in_service or retired")
    if _holding_mission(db, r.id) is not None and state != "in_service":
        raise TransferError(409, "The robot is on a mission; recover or cancel the mission first")
    if state == "maintenance":
        r.status, r.status_reason = R.MAINTENANCE, reason
    elif state == "retired":
        r.status, r.status_reason, r.credential_hash, r.credential_version = R.RETIRED, reason, None, r.credential_version + 1
    else:
        if r.status != R.MAINTENANCE:
            raise TransferError(409, "Only a robot in maintenance can be returned to service this way")
        r.status, r.status_reason = R.OFFLINE, "awaiting_first_heartbeat"   # comes back only once it heartbeats
    r.version += 1
    _event(db, r.org_id, f"robot_{state}", "operator", robot_id=r.id, user=user, reason=reason)
    audit.record(db, user, user.org_id, f"robot.{state}", "robot", r.id, None, {"reason": reason})
    return r


def authenticate_robot(db: Session, api_key: str | None) -> Robot:
    """X-Robot-Key: rbt_<id>_<secret>. Constant-time hash comparison; retired / revoked robots are refused."""
    try:
        _, rid, _secret = (api_key or "").split("_", 2)
        robot_id = int(rid)
    except ValueError:
        raise TransferError(401, "Invalid robot credentials")
    r = db.get(Robot, robot_id)
    if r is None or r.credential_hash is None or r.status == R.RETIRED or not hmac.compare_digest(r.credential_hash, _hash(api_key)):
        raise TransferError(401, "Invalid robot credentials")
    return r


# --- telemetry, heartbeat & automatic safety rules ----------------------------------------------------------------------

def _holding_mission(db: Session, robot_id: int) -> RobotMission | None:
    return db.scalar(select(RobotMission).where(RobotMission.robot_id == robot_id,
                                                RobotMission.status.in_([M[n] for n in ROBOT_HOLDING])))


def _parse_ts(v) -> datetime:
    from datetime import timezone
    if not isinstance(v, datetime):
        try:
            v = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            raise TransferError(422, "Invalid timestamp")
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def ingest_telemetry(db: Session, robot: Robot, events: list[dict]) -> dict:
    if not events or len(events) > MAX_TELEMETRY_BATCH:
        raise TransferError(422, f"Send 1..{MAX_TELEMETRY_BATCH} telemetry events")
    r = db.scalar(select(Robot).where(Robot.id == robot.id).with_for_update().execution_options(populate_existing=True))
    zone = db.get(RobotZone, r.zone_id)
    mission = _holding_mission(db, r.id)
    now = utcnow()
    accepted = duplicates = 0
    for ev in sorted(events, key=lambda e: int(e["seq"])):
        seq = int(ev["seq"])
        if seq <= r.last_telemetry_seq:
            duplicates += 1                                          # replayed batch: idempotent
            continue
        at = _parse_ts(ev["recorded_at"])
        if at > now + timedelta(seconds=settings.gps_max_future_skew_seconds):
            raise TransferError(422, "recorded_at is in the future")
        lat, lng = ev.get("lat"), ev.get("lng")
        if (lat is None) != (lng is None) or (lat is not None and not (-90 <= float(lat) <= 90 and -180 <= float(lng) <= 180)):
            raise TransferError(422, "Invalid coordinates")
        battery = ev.get("battery_pct")
        if battery is not None and not 0 <= int(battery) <= 100:
            raise TransferError(422, "battery_pct must be 0..100")
        db.add(RobotTelemetry(org_id=r.org_id, robot_id=r.id, mission_id=mission.id if mission else None, seq=seq, recorded_at=at,
                              received_at=now, lat=lat, lng=lng, battery_pct=battery, speed_kmh=ev.get("speed_kmh"),
                              charging=ev.get("charging"), compartment_locked=ev.get("compartment_locked"),
                              fault_code=ev.get("fault_code"), estop_engaged=ev.get("estop_engaged")))
        r.last_telemetry_seq, accepted = seq, accepted + 1
        if lat is not None:
            r.last_lat, r.last_lng = Decimal(str(lat)), Decimal(str(lng))
        if battery is not None:
            r.battery_pct = int(battery)
        if ev.get("charging") is not None:
            r.charging = bool(ev["charging"])
        r.fault_code = ev.get("fault_code") or None
        _apply_safety_rules(db, r, zone, mission, ev)
    r.last_heartbeat_at = now
    if r.status == R.OFFLINE and r.status_reason in ("awaiting_first_heartbeat", "connectivity_lost_idle") and not r.fault_code:
        r.status, r.status_reason = (R.CHARGING if r.charging else R.AVAILABLE), None
        _event(db, r.org_id, "robot_online", "robot", robot_id=r.id)
    elif r.status in (R.AVAILABLE, R.CHARGING):
        r.status = R.CHARGING if r.charging else R.AVAILABLE
    r.version += 1
    db.flush()
    return {"accepted": accepted, "duplicates": duplicates, "status": r.status.value, "commands_pending": db.scalar(
        select(func.count()).select_from(RobotCommand).where(RobotCommand.robot_id == r.id, RobotCommand.status == CommandStatus.PENDING))}


def _apply_safety_rules(db: Session, r: Robot, zone: RobotZone, m: RobotMission | None, ev: dict) -> None:
    if ev.get("estop_engaged") and r.status != R.EMERGENCY_STOPPED:          # physical e-stop pressed on the robot
        r.status, r.status_reason = R.EMERGENCY_STOPPED, "physical_estop_engaged"
        _flag_intervention(db, m, "Robot emergency stop engaged")
        _incident(db, r.org_id, IncidentKind.EMERGENCY_STOP, "critical", f"Robot {r.code}: on-board emergency stop engaged", robot=r,
                  mission=m, location_id=zone.base_location_id)
    if ev.get("fault_code") and r.status not in (R.FAULT, R.EMERGENCY_STOPPED):
        r.status, r.status_reason = R.FAULT, ev["fault_code"][:300]
        _flag_intervention(db, m, f"Robot fault {ev['fault_code']}")
        _incident(db, r.org_id, IncidentKind.ROBOT_FAULT, "high", f"Robot {r.code} reported fault {ev['fault_code']}", robot=r, mission=m,
                  location_id=zone.base_location_id)
    lat, lng = ev.get("lat"), ev.get("lng")
    if lat is not None and _distance_m(lat, lng, zone.center_lat, zone.center_lng) > zone.radius_m:
        if r.status != R.EMERGENCY_STOPPED:
            r.status, r.status_reason = R.EMERGENCY_STOPPED, "geofence_breach"
            issue_command(db, r, CommandKind.EMERGENCY_STOP, mission=m, issued_by_type="system", reason="Geofence breach")
            _flag_intervention(db, m, "Geofence breach")
        _incident(db, r.org_id, IncidentKind.GEOFENCE_BREACH, "critical",
                  f"Robot {r.code} left zone {zone.code} ({lat}, {lng}); emergency stop issued", robot=r, mission=m,
                  location_id=zone.base_location_id)
    speed = ev.get("speed_kmh")
    limit = effective_speed_limit(r, zone)
    if speed is not None and Decimal(str(speed)) > limit + SPEED_TOLERANCE_KMH:
        if _incident(db, r.org_id, IncidentKind.OVERSPEED, "high", f"Robot {r.code} at {speed} km/h (limit {limit})", robot=r, mission=m,
                     location_id=zone.base_location_id):
            issue_command(db, r, CommandKind.SET_SPEED_LIMIT, mission=m, payload={"max_speed_kmh": str(limit)}, issued_by_type="system",
                          reason="Over the operating speed limit")
    battery = ev.get("battery_pct")
    if m is not None and battery is not None and int(battery) <= settings.robot_critical_battery_pct and m.status in GOODS_ABOARD:
        _flag_intervention(db, m, f"Critical battery {battery}%")
        _incident(db, r.org_id, IncidentKind.LOW_BATTERY, "high", f"Robot {r.code} at {battery}% battery with goods aboard", robot=r,
                  mission=m, location_id=zone.base_location_id)


def purge_telemetry(db: Session) -> int:
    from sqlalchemy import delete, text
    cutoff = utcnow() - timedelta(days=settings.robot_telemetry_retention_days)
    db.execute(text("SET LOCAL dealsmart.retention_purge = 'on'"))
    n = db.execute(delete(RobotTelemetry).where(RobotTelemetry.received_at < cutoff)).rowcount
    return n or 0


# --- safety controls (operator) -----------------------------------------------------------------------------------------

def emergency_stop(db: Session, user: User, robot_id: int, reason: str) -> Robot:
    _require(user, Perm.ROBOTS_SAFETY)
    r = get_robot(db, user, robot_id, lock=True)
    m = _holding_mission(db, r.id)
    r.status, r.status_reason, r.version = R.EMERGENCY_STOPPED, f"operator: {reason}"[:300], r.version + 1
    issue_command(db, r, CommandKind.EMERGENCY_STOP, mission=m, issued_by=user, reason=reason)
    _flag_intervention(db, m, f"Operator emergency stop: {reason}")
    _incident(db, r.org_id, IncidentKind.EMERGENCY_STOP, "critical", f"Operator stopped robot {r.code}: {reason}", robot=r, mission=m)
    audit.record(db, user, user.org_id, "robot.emergency_stop", "robot", r.id, None, {"reason": reason, "mission_id": m.id if m else None})
    return r


def emergency_stop_zone(db: Session, user: User, zone_id: int, reason: str) -> list[int]:
    """Fleet-wide stop for one zone (e.g. a public-safety event)."""
    _require(user, Perm.ROBOTS_SAFETY)
    z = _zone(db, user, zone_id)
    stopped = []
    for r in db.scalars(select(Robot).where(Robot.zone_id == z.id, Robot.status != R.RETIRED)):
        emergency_stop(db, user, r.id, f"Zone stop: {reason}")
        stopped.append(r.id)
    return stopped


def resume(db: Session, user: User, robot_id: int, reason: str) -> Robot:
    """Clear an emergency stop / fault / lost-connectivity state. Needs ROBOTS_MANAGE, a fresh heartbeat, and the robot
    reporting no fault and no engaged e-stop - software never clears a physical hazard by itself."""
    _require(user, Perm.ROBOTS_MANAGE)
    r = get_robot(db, user, robot_id, lock=True)
    if r.status not in (R.EMERGENCY_STOPPED, R.FAULT, R.OFFLINE):
        raise TransferError(409, f"A {r.status.value.replace('_', ' ')} robot has nothing to resume")
    if r.last_heartbeat_at is None or r.last_heartbeat_at < utcnow() - timedelta(seconds=settings.robot_heartbeat_timeout_seconds):
        raise TransferError(409, "The robot is not connected; it must heartbeat before it can be resumed")
    last = db.scalar(select(RobotTelemetry).where(RobotTelemetry.robot_id == r.id).order_by(RobotTelemetry.seq.desc()).limit(1))
    if r.fault_code or (last is not None and (last.estop_engaged or last.fault_code)):
        raise TransferError(409, "The robot still reports a fault or an engaged emergency stop; clear it on site first")
    if r.zone_id and last is not None and last.lat is not None:
        z = db.get(RobotZone, r.zone_id)
        if _distance_m(last.lat, last.lng, z.center_lat, z.center_lng) > z.radius_m:
            raise TransferError(409, "The robot is outside its geofence; recover it physically first")
    m = _holding_mission(db, r.id)
    r.status = R.ON_MISSION if m is not None else (R.CHARGING if r.charging else R.AVAILABLE)
    r.status_reason, r.version = None, r.version + 1
    if m is not None:
        m.intervention_required, m.intervention_reason, m.version = False, None, m.version + 1
    issue_command(db, r, CommandKind.RESUME, mission=m, issued_by=user, reason=reason)
    audit.record(db, user, user.org_id, "robot.resumed", "robot", r.id, None, {"reason": reason})
    return r


def request_intervention(db: Session, user: User, mission_id: int, reason: str) -> RobotMission:
    _require(user, Perm.ROBOTS_SAFETY)
    m = get_mission(db, user, mission_id)
    _flag_intervention(db, m, reason)
    _incident(db, m.org_id, IncidentKind.INTERVENTION_REQUESTED, "high", f"Intervention requested by operator: {reason}", mission=m,
              robot=db.get(Robot, m.robot_id) if m.robot_id else None)
    _event(db, m.org_id, "intervention_requested", "operator", mission=m, user=user, reason=reason)
    return m


def resolve_incident(db: Session, user: User, incident_id: int, note: str) -> RobotIncident:
    _require(user, Perm.ROBOTS_SAFETY)
    inc = db.scalar(select(RobotIncident).where(RobotIncident.id == incident_id, RobotIncident.org_id == user.org_id).with_for_update())
    if inc is None:
        raise TransferError(404, "Incident not found")
    if inc.resolved_at is None:
        inc.resolved_at, inc.resolved_by, inc.resolution_note = utcnow(), user.id, note
        _event(db, inc.org_id, "incident_resolved", "operator", mission=db.get(RobotMission, inc.mission_id) if inc.mission_id else None,
               robot_id=inc.robot_id, user=user, incident_id=inc.id, note=note)
    return inc


# --- missions: dispatch -------------------------------------------------------------------------------------------------

def live_mission(db: Session, order_id: int, lock: bool = False) -> RobotMission | None:
    stmt = select(RobotMission).where(RobotMission.order_id == order_id, RobotMission.status.in_([M[n] for n in LIVE_MISSION]))
    if lock:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def get_mission(db: Session, user: User, mission_id: int, lock: bool = False) -> RobotMission:
    stmt = select(RobotMission).where(RobotMission.id == mission_id, RobotMission.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    m = db.scalar(stmt)
    if m is None:
        raise TransferError(404, "Robot mission not found")
    get_scoped_location(db, user, m.location_id)                    # branch scope
    return m


def _zone_for_order(db: Session, o: Order) -> RobotZone | None:
    postal = str((o.delivery_address or {}).get("postal_code") or "").strip()
    for z in db.scalars(select(RobotZone).where(RobotZone.org_id == o.org_id, RobotZone.base_location_id == o.location_id,
                                                RobotZone.is_active.is_(True)).order_by(RobotZone.id)):
        if postal and postal in (z.postal_codes or []):
            return z
    return None


def robot_ineligibility(db: Session, r: Robot, m: RobotMission) -> str | None:
    """Why this robot cannot take this mission (None = eligible)."""
    if r.zone_id != m.zone_id:
        return "operates in another zone"
    if r.status != R.AVAILABLE:
        return f"is {r.status.value.replace('_', ' ')}"
    if r.last_heartbeat_at is None or r.last_heartbeat_at < utcnow() - timedelta(seconds=settings.robot_heartbeat_timeout_seconds):
        return "has no recent heartbeat"
    if r.charging:
        return "is charging"
    if r.battery_pct is None or r.battery_pct < settings.robot_min_dispatch_battery_pct:
        return f"battery below {settings.robot_min_dispatch_battery_pct}%"
    if Decimal(r.payload_capacity_kg) < Decimal(m.payload_kg):
        return f"payload capacity {r.payload_capacity_kg} kg < {m.payload_kg} kg"
    missing = set(m.required_capabilities or []) - set(r.capabilities or [])
    if missing:
        return f"lacks {', '.join(sorted(missing))}"
    if _holding_mission(db, r.id) is not None:
        return "already holds a mission"
    return None


def _candidates(db: Session, m: RobotMission) -> list[Robot]:
    robots = db.scalars(select(Robot).where(Robot.zone_id == m.zone_id, Robot.status == R.AVAILABLE).order_by(Robot.id)).all()
    ok = [r for r in robots if robot_ineligibility(db, r, m) is None]
    return sorted(ok, key=lambda r: (-(r.battery_pct or 0), r.id))     # battery-aware: fullest battery first


def _assign(db: Session, m: RobotMission, r: Robot, actor: User | None, actor_type: str) -> None:
    locked = db.scalar(select(Robot).where(Robot.id == r.id).with_for_update().execution_options(populate_existing=True))
    reason = robot_ineligibility(db, locked, m)
    if reason:
        raise TransferError(409, f"Robot {locked.code} {reason}")
    m.robot_id, m.status, m.assigned_at, m.version = locked.id, M.ASSIGNED, utcnow(), m.version + 1
    locked.status, locked.version = R.ON_MISSION, locked.version + 1
    _flush(db)
    _event(db, m.org_id, "assigned", actor_type, mission=m, user=actor, robot_code=locked.code, battery_pct=locked.battery_pct)


def create_mission(db: Session, user: User, order_id: int, body: dict, key: str | None) -> RobotMission:
    _require(user, Perm.ROBOTS_DISPATCH)
    if (prior := _replay(db, user.org_id, key)) is not None and prior.mission_id:
        return db.get(RobotMission, prior.mission_id)
    o = commerce.get_order(db, user, order_id, lock=True)            # branch scope; serializes agent assignment
    if o.fulfillment_type != FulfillmentType.DELIVERY:
        raise TransferError(409, "Pickup orders are collected at the store, not delivered")
    if o.status not in ASSIGNABLE_ORDER:
        raise TransferError(409, f"A {o.status.value.replace('_', ' ')} order cannot be given to a robot")
    if o.payment_method == PaymentMethod.CASH_ON_DELIVERY and o.payment_status == PaymentStatus.PENDING:
        raise TransferError(409, "Robots cannot collect cash; cash-on-delivery orders go to a driver")
    if db.scalar(select(CustomerDelivery.id).where(CustomerDelivery.order_id == o.id, CustomerDelivery.status.in_(
            ["ASSIGNED", "PICKED_UP", "OUT_FOR_DELIVERY"]))):
        raise TransferError(409, "The order already has a driver")
    if live_mission(db, o.id) is not None:
        raise TransferError(409, "The order already has a robot mission")
    zone = _zone_for_order(db, o)
    if zone is None:
        raise TransferError(409, "The delivery address is outside every robot service zone of this branch")
    payload = Decimal(str(body.get("payload_kg") or 0))
    if payload <= 0:
        raise TransferError(422, "Enter the parcel weight (payload_kg)")
    caps = list(dict.fromkeys(body.get("required_capabilities") or []))
    if set(caps) - CAPABILITIES:
        raise TransferError(422, "Unknown required capability")
    attempts = db.scalar(select(func.count()).select_from(RobotMission).where(RobotMission.order_id == o.id)) or 0
    scheduled = _parse_ts(body["scheduled_for"]) if body.get("scheduled_for") else utcnow()
    m = RobotMission(org_id=o.org_id, order_id=o.id, location_id=o.location_id, zone_id=zone.id, status=M.QUEUED, attempt=attempts + 1,
                     payload_kg=payload, required_capabilities=caps, dispatched_by=user.id, scheduled_for=scheduled, version=0)
    db.add(m)
    _flush(db)
    _event(db, m.org_id, "created", "operator", mission=m, user=user, key=key, order_reference=o.reference, zone=zone.code)
    _flush(db)
    if body.get("robot_id"):
        r = get_robot(db, user, int(body["robot_id"]))
        _assign(db, m, r, user, "operator")
    elif scheduled <= utcnow():
        best = _candidates(db, m)
        if best:
            _assign(db, m, best[0], user, "operator")
    audit.record(db, user, user.org_id, "robot_mission.created", "robot_mission", m.id, o.location_id,
                 {"order_id": o.id, "robot_id": m.robot_id, "status": m.status.value})
    return m


def run_dispatch(db: Session) -> int:
    """Scheduler: give queued, due missions an eligible robot (oldest first)."""
    n = 0
    for m in db.scalars(select(RobotMission).where(RobotMission.status == M.QUEUED, RobotMission.scheduled_for <= utcnow())
                        .order_by(RobotMission.scheduled_for, RobotMission.id).with_for_update(skip_locked=True)).all():
        best = _candidates(db, m)
        if best:
            try:
                _assign(db, m, best[0], None, "system")
                n += 1
            except TransferError:
                continue
    return n


def reassign(db: Session, user: User, mission_id: int, robot_id: int, reason: str) -> RobotMission:
    """Operator reassignment while the goods are still at the branch (queued / assigned)."""
    _require(user, Perm.ROBOTS_DISPATCH)
    m = get_mission(db, user, mission_id, lock=True)
    if m.status not in (M.QUEUED, M.ASSIGNED):
        raise TransferError(409, "Only a mission whose goods are still at the branch can be reassigned; recover it instead")
    new = get_robot(db, user, robot_id)
    old_id = m.robot_id
    if old_id == new.id:
        return m
    if old_id:
        old = db.scalar(select(Robot).where(Robot.id == old_id).with_for_update())
        issue_command(db, old, CommandKind.CANCEL_MISSION, mission=m, issued_by=user, reason=f"Reassigned: {reason}")
        old.status, old.version = (R.CHARGING if old.charging else R.AVAILABLE) if old.status == R.ON_MISSION else old.status, old.version + 1
        m.robot_id, m.status = None, M.QUEUED
        _flush(db)
    _assign(db, m, new, user, "operator")
    _event(db, m.org_id, "reassigned", "operator", mission=m, user=user, from_robot_id=old_id, to_robot_id=new.id, reason=reason)
    return m


# --- missions: progress -------------------------------------------------------------------------------------------------

def _order_for(db: Session, m: RobotMission) -> Order:
    return db.scalar(select(Order).where(Order.id == m.order_id).with_for_update().execution_options(populate_existing=True))


def _operator(db: Session, m: RobotMission) -> User:
    return db.get(User, m.dispatched_by)


def _hold_order(db: Session, m: RobotMission, o: Order, note: str) -> None:
    if o.status in (O.DISPATCHED, O.OUT_FOR_DELIVERY):
        commerce.raise_exception(db, o, OrderExceptionKind.DELIVERY_FAILED, f"Robot delivery: {note}"[:1000], user=_operator(db, m))


def confirm_loaded(db: Session, user: User, mission_id: int, key: str) -> RobotMission:
    """Branch staff put the goods in the compartment: the order is dispatched (stock leaves the branch)."""
    if not has_permission(user.role, Perm.ORDERS_FULFILL):
        raise TransferError(403, "Insufficient permissions")
    if (prior := _replay(db, user.org_id, key)) is not None and prior.mission_id:
        return db.get(RobotMission, prior.mission_id)
    m = get_mission(db, user, mission_id)
    o = commerce.get_order(db, user, m.order_id, lock=True)
    m = get_mission(db, user, mission_id, lock=True)
    if m.status != M.ASSIGNED:
        raise TransferError(409, f"Load the robot once it is assigned (the mission is {m.status.value})")
    r = db.get(Robot, m.robot_id)
    if r.status != R.ON_MISSION:
        raise TransferError(409, f"The robot is {r.status.value.replace('_', ' ')}; resolve that first")
    if o.status == O.EXCEPTION:
        raise TransferError(409, "The order is on hold at the branch; resolve it first")
    if o.status != O.READY_FOR_DISPATCH:
        raise TransferError(409, "Mark the order ready for dispatch before loading the robot")
    commerce.delivery_transition(db, user, o, O.DISPATCHED, via="robot", robot_mission_id=m.id, robot_id=m.robot_id)
    m.status, m.loaded_at, m.version = M.LOADED, utcnow(), m.version + 1
    _event(db, m.org_id, "loaded", "operator", mission=m, user=user, key=key)
    _flush(db)
    return m


def _issue_unlock_code(m: RobotMission) -> str:
    code = f"{secrets.randbelow(10**6):06d}"
    m.unlock_code_hash = _hash(f"{m.id}:{code}")
    m.unlock_code_expires_at = utcnow() + timedelta(minutes=settings.robot_unlock_code_ttl_minutes)
    m.unlock_attempts = 0
    return code


def robot_report(db: Session, robot: Robot, mission_id: int, report: str, body: dict, key: str) -> RobotMission:
    """Milestones the robot reports over its authenticated channel."""
    if report not in ROBOT_REPORTS:
        raise TransferError(422, "Unknown report")
    if (prior := _replay(db, robot.org_id, key)) is not None and prior.mission_id == mission_id:
        return db.get(RobotMission, mission_id)
    m0 = db.scalar(select(RobotMission).where(RobotMission.id == mission_id, RobotMission.robot_id == robot.id))
    if m0 is None:
        raise TransferError(404, "Mission not found")
    o = _order_for(db, m0)
    m = db.scalar(select(RobotMission).where(RobotMission.id == mission_id).with_for_update().execution_options(populate_existing=True))
    r = db.scalar(select(Robot).where(Robot.id == robot.id).with_for_update().execution_options(populate_existing=True))
    halted = r.status in (R.EMERGENCY_STOPPED, R.FAULT, R.OFFLINE)
    now = utcnow()
    if report == "departed":
        if m.status != M.LOADED:
            raise TransferError(409, f"Depart after loading (the mission is {m.status.value})")
        if halted or m.intervention_required:
            raise TransferError(409, "The robot may not depart: it is halted or awaiting operator intervention")
        if o.status == O.EXCEPTION:
            raise TransferError(409, "The order is on hold at the branch")
        commerce.delivery_transition(db, _operator(db, m), o, O.OUT_FOR_DELIVERY, via="robot", robot_mission_id=m.id, robot_id=r.id)
        m.status, m.departed_at = M.EN_ROUTE, now
    elif report == "arrived":
        if m.status != M.EN_ROUTE:
            raise TransferError(409, f"Arrival is reported once, while en route (the mission is {m.status.value})")
        m.status, m.arrived_at = M.ARRIVED, now
        code = _issue_unlock_code(m)
        from app.services import customer_notifications
        customer_notifications.notify(db, o.org_id, o.customer_id, "order.robot_arrived", "Your delivery robot has arrived",
                                      f"Order {o.reference}: open the compartment in the app, or enter code {code} on the robot "
                                      f"within {settings.robot_unlock_code_ttl_minutes} minutes.",
                                      {"order_id": o.id}, f"robot-arrived:{m.id}:{m.version}")
    elif report == "pickup_confirmed":
        if m.status != M.ARRIVED or m.unlock_authorized_at is None:
            raise TransferError(409, "Collection is confirmed only after an authorized compartment unlock")
        _deliver(db, m, o, r, "robot_sensor")
    elif report == "handover_timeout":
        if m.status != M.ARRIVED:
            raise TransferError(409, "A handover can only time out after arrival")
        _fail_handover(db, m, o, r, "Customer did not collect the parcel", issued_by_type="robot")
    elif report == "returned_to_base":
        if m.status != M.RETURNING:
            raise TransferError(409, "Only a returning mission can come back with the goods")
        m.status, m.returned_at, m.closed_at = M.RETURNED, now, now
        m.close_reason = m.close_reason or "Returned to base with the goods"
        if not halted:
            r.status = R.CHARGING if r.charging else R.AVAILABLE
    elif report == "at_base":
        if _holding_mission(db, r.id) is not None and _holding_mission(db, r.id).id == m.id:
            raise TransferError(409, "The mission is still open")
        if r.status == R.ON_MISSION:
            r.status = R.CHARGING if r.charging else R.AVAILABLE
    elif report == "route_interrupted":
        if m.status not in GOODS_ABOARD:
            raise TransferError(409, "Only a mission on the road can be interrupted")
        _flag_intervention(db, m, f"Route interrupted: {body.get('detail') or 'blocked'}")
        _incident(db, m.org_id, IncidentKind.ROUTE_INTERRUPTED, "high", f"Robot {r.code}: route interrupted ({body.get('detail') or 'blocked'})",
                  robot=r, mission=m)
    elif report == "intervention_requested":
        _flag_intervention(db, m, f"Robot requested help: {body.get('detail') or ''}")
        _incident(db, m.org_id, IncidentKind.INTERVENTION_REQUESTED, "high", f"Robot {r.code} requested intervention: {body.get('detail') or ''}",
                  robot=r, mission=m)
    m.version += 1
    r.version += 1
    _event(db, m.org_id, report, "robot", mission=m, key=key, **{k: v for k, v in body.items() if k in ("detail", "lat", "lng")})
    _flush(db)
    return m


def _deliver(db: Session, m: RobotMission, o: Order, r: Robot, confirmed_by: str) -> None:
    commerce.delivery_transition(db, _operator(db, m), o, O.DELIVERED, via="robot", robot_mission_id=m.id, robot_id=r.id,
                                 confirmed_by=confirmed_by)
    now = utcnow()
    m.status, m.delivered_at, m.closed_at, m.pickup_confirmed_by = M.DELIVERED, now, now, confirmed_by
    m.unlock_code_hash = None                                        # single use


def _fail_handover(db: Session, m: RobotMission, o: Order, r: Robot, note: str, issued_by_type: str = "system") -> None:
    m.status, m.close_reason, m.unlock_code_hash = M.RETURNING, note, None
    _hold_order(db, m, o, note)
    issue_command(db, r, CommandKind.RETURN_TO_BASE, mission=m, issued_by_type=issued_by_type, reason=note)
    _incident(db, m.org_id, IncidentKind.HANDOVER_FAILED, "medium", f"Order {o.reference}: {note}; robot returning to base", robot=r, mission=m)
    from app.services import customer_notifications
    customer_notifications.notify(db, o.org_id, o.customer_id, "order.robot_handover_failed", "Delivery not completed",
                                  f"Order {o.reference}: the robot could not hand over your parcel and is returning it to the store. "
                                  "The store will contact you.", {"order_id": o.id}, f"robot-failed:{m.id}")


def cancel_mission(db: Session, user: User, mission_id: int, reason: str) -> RobotMission:
    """Manual cancellation. Goods still at the branch -> cancelled. Goods aboard -> return to base; the order goes on
    hold for the branch (existing delivery_failed handling)."""
    _require(user, Perm.ROBOTS_DISPATCH)
    m0 = get_mission(db, user, mission_id)
    o = commerce.get_order(db, user, m0.order_id, lock=True)
    m = get_mission(db, user, mission_id, lock=True)
    return _cancel(db, m, o, user, reason)


def _cancel(db: Session, m: RobotMission, o: Order, user: User | None, reason: str) -> RobotMission:
    r = db.scalar(select(Robot).where(Robot.id == m.robot_id).with_for_update()) if m.robot_id else None
    now = utcnow()
    if m.status in (M.QUEUED, M.ASSIGNED, M.LOADED):
        if m.status == M.LOADED:
            _hold_order(db, m, o, f"Mission cancelled after loading: {reason} (unload the robot at the branch)")
        m.status, m.closed_at, m.close_reason = M.CANCELLED, now, reason[:300]
        if r is not None:
            issue_command(db, r, CommandKind.CANCEL_MISSION, mission=m, issued_by=user, issued_by_type="operator" if user else "system", reason=reason)
            if r.status == R.ON_MISSION:
                r.status = R.CHARGING if r.charging else R.AVAILABLE
    elif m.status in (M.EN_ROUTE, M.ARRIVED):
        m.status, m.close_reason, m.unlock_code_hash = M.RETURNING, f"Cancelled: {reason}"[:300], None
        _hold_order(db, m, o, f"Mission cancelled en route: {reason}")
        issue_command(db, r, CommandKind.RETURN_TO_BASE, mission=m, issued_by=user, issued_by_type="operator" if user else "system", reason=reason)
    else:
        raise TransferError(409, f"A {m.status.value} mission cannot be cancelled")
    m.version += 1
    _event(db, m.org_id, "cancelled", "operator" if user else "system", mission=m, user=user, reason=reason)
    if user is not None:
        audit.record(db, user, user.org_id, "robot_mission.cancelled", "robot_mission", m.id, m.location_id, {"reason": reason})
    return m


def on_order_cancelled(db: Session, o: Order, user: User | None, reason: str) -> None:
    m = live_mission(db, o.id, lock=True)
    if m is not None and m.status != M.RETURNING:
        _cancel(db, m, o, user, f"Order cancelled: {reason}")


def recover(db: Session, user: User, mission_id: int, outcome: str, note: str) -> RobotMission:
    """Failed-task recovery after a fault / e-stop / lost connectivity, once staff physically retrieved the robot or goods.
    The order stays on hold; the branch can then re-dispatch (robot or driver) or cancel/refund via the existing flows."""
    _require(user, Perm.ROBOTS_DISPATCH)
    if outcome not in ("goods_returned_to_branch", "goods_lost_or_damaged"):
        raise TransferError(422, "outcome must be goods_returned_to_branch or goods_lost_or_damaged")
    m0 = get_mission(db, user, mission_id)
    o = commerce.get_order(db, user, m0.order_id, lock=True)
    m = get_mission(db, user, mission_id, lock=True)
    if m.status not in (M.LOADED, M.EN_ROUTE, M.ARRIVED, M.RETURNING) or not (m.intervention_required or m.status == M.RETURNING):
        raise TransferError(409, "Only a mission awaiting intervention (or returning) can be recovered")
    _hold_order(db, m, o, f"Robot mission recovered: {outcome}")
    now = utcnow()
    m.status, m.closed_at, m.close_reason, m.unlock_code_hash = M.ABORTED, now, f"{outcome}: {note}"[:300], None
    m.intervention_required, m.version = False, m.version + 1
    _event(db, m.org_id, "recovered", "operator", mission=m, user=user, outcome=outcome, note=note)
    if outcome == "goods_lost_or_damaged":
        _incident(db, m.org_id, IncidentKind.INTERVENTION_REQUESTED, "high", f"Order {o.reference}: goods lost/damaged in robot mission {m.id}",
                  mission=m, robot=db.get(Robot, m.robot_id) if m.robot_id else None)
    audit.record(db, user, user.org_id, "robot_mission.recovered", "robot_mission", m.id, m.location_id, {"outcome": outcome})
    return m


def escalate_refund(db: Session, user: User, incident_id: int, reason: str) -> RobotIncident:
    """Incident -> refund: cancels the on-hold order through the existing staff cancellation (orders:cancel), which marks
    a paid order refund_required for the existing refund process. No refund is fabricated here."""
    inc = db.scalar(select(RobotIncident).where(RobotIncident.id == incident_id, RobotIncident.org_id == user.org_id).with_for_update())
    if inc is None or inc.order_id is None:
        raise TransferError(404, "Incident not found")
    m = db.get(RobotMission, inc.mission_id)
    if m is not None and m.status.name in LIVE_MISSION:
        raise TransferError(409, "Close the robot mission (returned / recovered) before escalating a refund")
    why = f"Robot delivery incident #{inc.id}: {reason}"
    o = commerce.get_order(db, user, inc.order_id, lock=True)
    if o.status == OrderStatus.EXCEPTION and o.status_before_exception not in commerce.PRE_DISPATCH:
        # the goods left the store on the robot: only once they are back (returned / recovered) is the order closed as
        # undeliverable - the same ending as a failed human delivery (refund request / refund_required, notification)
        if not has_permission(user.role, Perm.ORDERS_CANCEL):
            raise TransferError(403, "Insufficient permissions")
        if m is None or not (m.status == M.RETURNED or m.status == M.ABORTED):
            raise TransferError(409, "The goods are not back at the branch yet")
        commerce.cancel_undeliverable(db, user, o, why)
    else:
        o = commerce.cancel_by_staff(db, user, inc.order_id, why)
    inc.refund_escalated = True
    _event(db, inc.org_id, "refund_escalated", "operator", mission=m, robot_id=inc.robot_id, user=user, incident_id=inc.id,
           refund_required=bool(o.refund_required))
    return inc


# --- customer handover --------------------------------------------------------------------------------------------------

def _customer_mission(db: Session, c: Customer, order_id: int) -> tuple[RobotMission, Order]:
    o = commerce.customer_order(db, c, order_id, lock=True)
    m = db.scalar(select(RobotMission).where(RobotMission.order_id == o.id).order_by(RobotMission.id.desc())
                  .with_for_update().execution_options(populate_existing=True))
    if m is None:
        raise TransferError(404, "This order is not on a robot delivery")
    return m, o


def _authorize_unlock(db: Session, m: RobotMission, r: Robot, by: str, customer: Customer | None) -> RobotCommand:
    if m.status != M.ARRIVED:
        raise TransferError(409, "The robot has not arrived yet" if m.status in (M.ASSIGNED, M.LOADED, M.EN_ROUTE)
                            else "This delivery can no longer be collected")
    if r.status != R.ON_MISSION or m.intervention_required:
        raise TransferError(409, "The robot is paused for safety; please wait for the store to contact you")
    if r.last_heartbeat_at is None or r.last_heartbeat_at < utcnow() - timedelta(seconds=settings.robot_heartbeat_timeout_seconds):
        raise TransferError(409, "The robot is not reachable right now; please try again shortly")
    m.unlock_authorized_at, m.version = utcnow(), m.version + 1
    cmd = issue_command(db, r, CommandKind.UNLOCK_COMPARTMENT, mission=m, issued_by_type="customer" if customer else "system",
                        reason=f"Unlock authorized by {by}", ttl_seconds=120)
    _event(db, m.org_id, "unlock_authorized", "customer" if customer else "robot", mission=m, customer=customer, by=by)
    return cmd


def customer_unlock(db: Session, c: Customer, order_id: int) -> dict:
    m, _o = _customer_mission(db, c, order_id)
    r = db.scalar(select(Robot).where(Robot.id == m.robot_id).with_for_update())
    _authorize_unlock(db, m, r, "customer_app", c)
    return {"status": "unlock_sent", "mission_status": m.status.value}


def verify_keypad_code(db: Session, robot: Robot, mission_id: int, code: str) -> dict:
    """Code typed on the robot's keypad. Wrong codes count; the compartment locks out after robot_unlock_max_attempts."""
    m = db.scalar(select(RobotMission).where(RobotMission.id == mission_id, RobotMission.robot_id == robot.id)
                  .with_for_update().execution_options(populate_existing=True))
    if m is None:
        raise TransferError(404, "Mission not found")
    if m.status != M.ARRIVED or m.unlock_code_hash is None:
        raise TransferError(409, "No collection is pending for this mission")
    if m.unlock_attempts >= settings.robot_unlock_max_attempts:
        raise TransferError(423, "Compartment locked after too many wrong codes; the store has been alerted")
    if m.unlock_code_expires_at is None or m.unlock_code_expires_at <= utcnow():
        raise TransferError(410, "The code has expired; the customer can unlock from the app or contact the store")
    if not hmac.compare_digest(m.unlock_code_hash, _hash(f"{m.id}:{(code or '').strip()}")):
        m.unlock_attempts, m.version = m.unlock_attempts + 1, m.version + 1
        _event(db, m.org_id, "unlock_code_rejected", "robot", mission=m, attempts=m.unlock_attempts)
        if m.unlock_attempts >= settings.robot_unlock_max_attempts:
            _flag_intervention(db, m, "Compartment locked out after wrong codes")
            _incident(db, m.org_id, IncidentKind.COMPARTMENT_LOCKOUT, "high", f"Mission {m.id}: compartment locked after wrong codes",
                      robot=robot, mission=m)
        db.flush()
        raise TransferError(403, "Incorrect code")
    r = db.scalar(select(Robot).where(Robot.id == robot.id).with_for_update())
    cmd = _authorize_unlock(db, m, r, "keypad_code", None)
    m.unlock_code_hash = None                                        # single use
    return {"authorized": True, "command_id": cmd.id, "nonce": cmd.nonce, "signature": cmd.signature, "expires_at": cmd.expires_at.isoformat()}


def customer_confirm_pickup(db: Session, c: Customer, order_id: int) -> dict:
    m, o = _customer_mission(db, c, order_id)
    if m.status == M.DELIVERED:
        return {"status": "delivered"}
    if m.status != M.ARRIVED or m.unlock_authorized_at is None:
        raise TransferError(409, "Unlock the compartment before confirming collection")
    r = db.scalar(select(Robot).where(Robot.id == m.robot_id).with_for_update())
    _deliver(db, m, o, r, "customer")
    _event(db, m.org_id, "pickup_confirmed", "customer", mission=m, customer=c)
    return {"status": "delivered"}


def customer_report_issue(db: Session, c: Customer, order_id: int, detail: str) -> dict:
    m, _o = _customer_mission(db, c, order_id)
    _incident(db, m.org_id, IncidentKind.CUSTOMER_REPORTED, "medium", f"Customer reported: {detail}"[:500], mission=m,
              robot=db.get(Robot, m.robot_id) if m.robot_id else None)
    _event(db, m.org_id, "customer_reported_issue", "customer", mission=m, customer=c, detail=detail[:300])
    return {"status": "reported"}


def customer_view(db: Session, c: Customer, order_id: int) -> dict | None:
    o = commerce.customer_order(db, c, order_id)
    m = db.scalar(select(RobotMission).where(RobotMission.order_id == o.id).order_by(RobotMission.id.desc()))
    if m is None:
        return None
    return {"mission_status": m.status.value, "arrived_at": m.arrived_at, "delivered_at": m.delivered_at,
            "can_unlock": m.status == M.ARRIVED and not m.intervention_required,
            "unlock_code_expires_at": m.unlock_code_expires_at if m.status == M.ARRIVED else None,
            "paused_for_safety": m.intervention_required}


# --- monitoring sweep ---------------------------------------------------------------------------------------------------

def run_safety_sweep(db: Session) -> dict:
    """Run every few seconds by the worker (scripts/robot_sweep.py): heartbeat loss, unacknowledged e-stops, command
    expiry, customer no-shows, then dispatch of queued missions."""
    now = utcnow()
    out = {"connectivity_lost": 0, "estop_unacknowledged": 0, "commands_expired": 0, "handovers_failed": 0, "dispatched": 0}
    stale = now - timedelta(seconds=settings.robot_heartbeat_timeout_seconds)
    for r in db.scalars(select(Robot).where(Robot.status.in_([R.AVAILABLE, R.CHARGING, R.ON_MISSION, R.EMERGENCY_STOPPED, R.FAULT]),
                                            Robot.last_heartbeat_at.is_not(None), Robot.last_heartbeat_at < stale).with_for_update(skip_locked=True)).all():
        m = _holding_mission(db, r.id)
        prev = r.status
        if prev in (R.EMERGENCY_STOPPED, R.FAULT) and m is None:
            continue                                                  # already halted and idle; stays halted
        if prev not in (R.EMERGENCY_STOPPED, R.FAULT):
            r.status = R.OFFLINE
            r.status_reason = "connectivity_lost_on_mission" if m is not None else "connectivity_lost_idle"
        r.version += 1
        if m is not None:
            _flag_intervention(db, m, "Robot connectivity lost")
            _incident(db, r.org_id, IncidentKind.CONNECTIVITY_LOST, "critical" if m.status in GOODS_ABOARD else "high",
                      f"Robot {r.code} lost connectivity (last heartbeat {r.last_heartbeat_at.isoformat()}); on-board "
                      "loss-of-link behaviour must bring it to a safe stop", robot=r, mission=m)
        _event(db, r.org_id, "connectivity_lost", "system", mission=m, robot_id=r.id, last_heartbeat_at=r.last_heartbeat_at)
        out["connectivity_lost"] += 1
    for c in db.scalars(select(RobotCommand).where(RobotCommand.status == CommandStatus.PENDING,
                                                   RobotCommand.kind == CommandKind.EMERGENCY_STOP,
                                                   RobotCommand.issued_at < now - timedelta(seconds=settings.robot_estop_ack_seconds))).all():
        r = db.get(Robot, c.robot_id)
        if _incident(db, c.org_id, IncidentKind.ESTOP_NOT_ACKNOWLEDGED, "critical",
                     f"Robot {r.code} has not acknowledged an emergency stop; dispatch a field team / use the physical stop",
                     robot=r, mission=db.get(RobotMission, c.mission_id) if c.mission_id else None):
            out["estop_unacknowledged"] += 1
    for c in db.scalars(select(RobotCommand).where(RobotCommand.status == CommandStatus.PENDING, RobotCommand.expires_at <= now)).all():
        c.status, c.resolved_at = CommandStatus.EXPIRED, now
        out["commands_expired"] += 1
    wait = now - timedelta(minutes=settings.robot_handover_wait_minutes)
    for m in db.scalars(select(RobotMission).where(RobotMission.status == M.ARRIVED, RobotMission.arrived_at < wait)
                        .with_for_update(skip_locked=True)).all():
        o = _order_for(db, m)
        r = db.scalar(select(Robot).where(Robot.id == m.robot_id).with_for_update())
        _fail_handover(db, m, o, r, f"Not collected within {settings.robot_handover_wait_minutes} minutes")
        m.version += 1
        _event(db, m.org_id, "handover_timeout", "system", mission=m)
        out["handovers_failed"] += 1
    out["dispatched"] = run_dispatch(db)
    return out


# --- views --------------------------------------------------------------------------------------------------------------

def robot_view(db: Session, r: Robot) -> dict:
    z = db.get(RobotZone, r.zone_id)
    m = _holding_mission(db, r.id)
    return {"id": r.id, "code": r.code, "name": r.name, "zone_id": r.zone_id, "oem": r.oem, "model": r.model, "is_simulated": r.is_simulated,
            "capabilities": r.capabilities, "payload_capacity_kg": r.payload_capacity_kg, "compartments": r.compartments,
            "status": r.status.value, "status_reason": r.status_reason, "battery_pct": r.battery_pct, "charging": r.charging,
            "last_heartbeat_at": r.last_heartbeat_at, "last_lat": r.last_lat, "last_lng": r.last_lng, "fault_code": r.fault_code,
            "effective_speed_limit_kmh": effective_speed_limit(r, z) if z else None, "mission_id": m.id if m else None,
            "credential_version": r.credential_version}


def mission_view(db: Session, m: RobotMission, events: bool = False) -> dict:
    out = {"id": m.id, "order_id": m.order_id, "location_id": m.location_id, "zone_id": m.zone_id, "robot_id": m.robot_id,
           "status": m.status.value, "attempt": m.attempt, "payload_kg": m.payload_kg, "required_capabilities": m.required_capabilities,
           "dispatched_by": m.dispatched_by, "scheduled_for": m.scheduled_for, "assigned_at": m.assigned_at, "loaded_at": m.loaded_at,
           "departed_at": m.departed_at, "arrived_at": m.arrived_at, "delivered_at": m.delivered_at, "returned_at": m.returned_at,
           "closed_at": m.closed_at, "close_reason": m.close_reason, "intervention_required": m.intervention_required,
           "intervention_reason": m.intervention_reason, "unlock_attempts": m.unlock_attempts, "pickup_confirmed_by": m.pickup_confirmed_by}
    if events:
        out["events"] = [{"action": e.action, "actor_type": e.actor_type, "actor_user_id": e.actor_user_id, "details": e.details,
                          "at": e.created_at} for e in db.scalars(select(RobotMissionEvent).where(RobotMissionEvent.mission_id == m.id)
                                                                   .order_by(RobotMissionEvent.id))]
    return out
