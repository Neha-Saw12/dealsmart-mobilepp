"""Phase 7: robotic delivery orchestration (simulation-first).

Robots are a delivery agent alongside human drivers, never a replacement of the human flow: a `RobotMission` moves
the order through the same `commerce.delivery_transition` rules a `CustomerDelivery` uses (dispatched -> out for
delivery -> delivered / delivery_failed exception), so stock, order history and customer notifications stay
single-sourced. An order has at most one live delivery agent: a live robot mission OR a live driver delivery.

Nothing here moves a physical robot. Control commands are queued for an authenticated robot to fetch and acknowledge;
whether a real robot obeys them is the OEM / hardware's responsibility and must be validated in supervised field
trials (see DEALSMART_PHASE_7_ROBOTIC_DELIVERY_REPORT.md). Physical deployment is BLOCKED.
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class RobotStatus(StrEnum):
    AVAILABLE = "available"          # idle at/near base, heartbeating, may be dispatched
    ON_MISSION = "on_mission"
    CHARGING = "charging"
    MAINTENANCE = "maintenance"      # taken out of service by an operator
    FAULT = "fault"                  # robot-reported fault; operator must clear
    OFFLINE = "offline"              # heartbeat timeout (connectivity lost); operator must clear
    EMERGENCY_STOPPED = "emergency_stopped"
    RETIRED = "retired"              # credentials revoked permanently


class MissionStatus(StrEnum):
    QUEUED = "queued"                # waiting for an eligible robot (dispatch scheduling)
    ASSIGNED = "assigned"            # robot reserved, travelling to / waiting at the branch
    LOADED = "loaded"                # branch staff put the goods in the compartment (order dispatched)
    EN_ROUTE = "en_route"            # order out for delivery
    ARRIVED = "arrived"              # at the customer; compartment code issued
    DELIVERED = "delivered"          # customer collected (order delivered)
    RETURNING = "returning"          # failed handover / cancellation with goods aboard -> back to base
    RETURNED = "returned"            # back at the branch with the goods (order on hold for the branch)
    CANCELLED = "cancelled"          # cancelled before goods left the branch
    ABORTED = "aborted"              # fault / e-stop / connectivity loss ended it; operator recovers manually


LIVE_MISSION = ("QUEUED", "ASSIGNED", "LOADED", "EN_ROUTE", "ARRIVED", "RETURNING")          # stored enum names
ROBOT_HOLDING = ("ASSIGNED", "LOADED", "EN_ROUTE", "ARRIVED", "RETURNING")                    # missions that tie up a robot


class CommandKind(StrEnum):
    EMERGENCY_STOP = "emergency_stop"
    RESUME = "resume"
    RETURN_TO_BASE = "return_to_base"
    CANCEL_MISSION = "cancel_mission"
    UNLOCK_COMPARTMENT = "unlock_compartment"
    SET_SPEED_LIMIT = "set_speed_limit"


class CommandStatus(StrEnum):
    PENDING = "pending"
    ACKNOWLEDGED = "acknowledged"
    REJECTED = "rejected"            # the robot refused (it must say why)
    EXPIRED = "expired"
    SUPERSEDED = "superseded"


class IncidentKind(StrEnum):
    CONNECTIVITY_LOST = "connectivity_lost"
    EMERGENCY_STOP = "emergency_stop"
    ESTOP_NOT_ACKNOWLEDGED = "estop_not_acknowledged"
    GEOFENCE_BREACH = "geofence_breach"
    OVERSPEED = "overspeed"
    ROBOT_FAULT = "robot_fault"
    LOW_BATTERY = "low_battery"
    HANDOVER_FAILED = "handover_failed"
    COMPARTMENT_LOCKOUT = "compartment_lockout"
    ROUTE_INTERRUPTED = "route_interrupted"
    CUSTOMER_REPORTED = "customer_reported"
    INTERVENTION_REQUESTED = "intervention_requested"


class RobotZone(TimestampMixin, Base):
    """Where robots of a branch may operate: a geofence circle around the base, the postal codes it serves (the same
    postal-code serviceability the branch already uses) and a speed cap that can only be lower than the platform cap."""
    __tablename__ = "robot_zones"
    __table_args__ = (
        UniqueConstraint("org_id", "code", name="uq_robot_zone_code"),
        CheckConstraint("center_lat BETWEEN -90 AND 90 AND center_lng BETWEEN -180 AND 180", name="ck_robot_zone_coords"),
        CheckConstraint("radius_m > 0 AND radius_m <= 20000", name="ck_robot_zone_radius"),
        CheckConstraint("max_speed_kmh > 0", name="ck_robot_zone_speed"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    code: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(120))
    base_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    center_lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    center_lng: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    radius_m: Mapped[int] = mapped_column(Integer)
    postal_codes: Mapped[list] = mapped_column(JSON, default=list)
    max_speed_kmh: Mapped[Decimal] = mapped_column(Numeric(5, 1))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class Robot(TimestampMixin, Base):
    __tablename__ = "robots"
    __table_args__ = (
        UniqueConstraint("org_id", "code", name="uq_robot_code"),
        CheckConstraint("payload_capacity_kg > 0", name="ck_robot_payload"),
        CheckConstraint("battery_pct IS NULL OR (battery_pct BETWEEN 0 AND 100)", name="ck_robot_battery"),
        CheckConstraint("compartments >= 1", name="ck_robot_compartments"),
        Index("ix_robots_org_zone_status", "org_id", "zone_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    zone_id: Mapped[int] = mapped_column(ForeignKey("robot_zones.id"))
    code: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(120))
    oem: Mapped[str | None] = mapped_column(String(80))                  # hardware not selected yet: free text, no SDK assumed
    model: Mapped[str | None] = mapped_column(String(80))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)    # every robot is simulated until hardware exists
    capabilities: Mapped[list] = mapped_column(JSON, default=list)        # e.g. ["sidewalk", "insulated_compartment"]
    payload_capacity_kg: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    compartments: Mapped[int] = mapped_column(Integer, default=1)
    max_speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))  # robot-specific cap (lowest cap wins)
    status: Mapped[RobotStatus] = mapped_column(_enum(RobotStatus, 20), default=RobotStatus.OFFLINE)
    status_reason: Mapped[str | None] = mapped_column(String(300))
    battery_pct: Mapped[int | None] = mapped_column(Integer)
    charging: Mapped[bool] = mapped_column(Boolean, default=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    last_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    last_telemetry_seq: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), default=0)
    fault_code: Mapped[str | None] = mapped_column(String(60))
    # authentication: robot API key (only its SHA-256 is stored); credential_version bumps on rotation / revocation
    credential_hash: Mapped[str | None] = mapped_column(String(64))
    credential_version: Mapped[int] = mapped_column(Integer, default=0)
    credential_issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    registered_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(Integer, default=0)


class RobotTelemetry(Base):
    """Append-only, robot-reported (never fabricated server-side). Purged after robot_telemetry_retention_days."""
    __tablename__ = "robot_telemetry"
    __table_args__ = (
        UniqueConstraint("robot_id", "seq", name="uq_robot_telemetry_seq"),
        Index("ix_robot_telemetry_robot_recorded", "robot_id", "recorded_at"),
        CheckConstraint("lat IS NULL OR (lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180)", name="ck_robot_telemetry_coords"),
    )
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    robot_id: Mapped[int] = mapped_column(ForeignKey("robots.id"))
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("robot_missions.id"))
    seq: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    battery_pct: Mapped[int | None] = mapped_column(Integer)
    speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    charging: Mapped[bool | None] = mapped_column(Boolean)
    compartment_locked: Mapped[bool | None] = mapped_column(Boolean)
    fault_code: Mapped[str | None] = mapped_column(String(60))
    estop_engaged: Mapped[bool | None] = mapped_column(Boolean)


class RobotMission(TimestampMixin, Base):
    __tablename__ = "robot_missions"
    __table_args__ = (
        Index("uq_robot_mission_order_live", "order_id", unique=True,
              postgresql_where=text("status IN ('QUEUED', 'ASSIGNED', 'LOADED', 'EN_ROUTE', 'ARRIVED', 'RETURNING')")),
        Index("uq_robot_mission_robot_live", "robot_id", unique=True,
              postgresql_where=text("status IN ('ASSIGNED', 'LOADED', 'EN_ROUTE', 'ARRIVED', 'RETURNING')")),
        Index("ix_robot_missions_org_status", "org_id", "status"),
        CheckConstraint("payload_kg > 0", name="ck_robot_mission_payload"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))     # the branch the goods leave from
    zone_id: Mapped[int] = mapped_column(ForeignKey("robot_zones.id"))
    robot_id: Mapped[int | None] = mapped_column(ForeignKey("robots.id"))
    status: Mapped[MissionStatus] = mapped_column(_enum(MissionStatus, 20), default=MissionStatus.QUEUED)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    payload_kg: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    required_capabilities: Mapped[list] = mapped_column(JSON, default=list)
    dispatched_by: Mapped[int] = mapped_column(ForeignKey("users.id"))       # the accountable operator
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    loaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    departed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_reason: Mapped[str | None] = mapped_column(String(300))
    intervention_required: Mapped[bool] = mapped_column(Boolean, default=False)
    intervention_reason: Mapped[str | None] = mapped_column(String(300))
    # compartment handover: a short code (only its hash is stored), single use, expiring, attempt-limited
    unlock_code_hash: Mapped[str | None] = mapped_column(String(64))
    unlock_code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unlock_attempts: Mapped[int] = mapped_column(Integer, default=0)
    unlock_authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pickup_confirmed_by: Mapped[str | None] = mapped_column(String(20))    # customer | robot_sensor
    version: Mapped[int] = mapped_column(Integer, default=0)


class RobotMissionEvent(Base):
    """Immutable mission audit history (append-only DB trigger). Also holds request Idempotency-Keys."""
    __tablename__ = "robot_mission_events"
    __table_args__ = (
        Index("uq_robot_mission_event_idem", "org_id", "idempotency_key", unique=True, postgresql_where=text("idempotency_key IS NOT NULL")),
        Index("ix_robot_mission_events_mission", "mission_id", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("robot_missions.id"))
    robot_id: Mapped[int | None] = mapped_column(ForeignKey("robots.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    actor_type: Mapped[str] = mapped_column(String(12))              # operator | robot | customer | system
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    actor_customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RobotCommand(Base):
    """A control instruction for one robot. Delivered only over the robot's authenticated channel, carries a nonce and
    an expiry, and must be acknowledged with that nonce. An emergency stop supersedes any other pending command."""
    __tablename__ = "robot_commands"
    __table_args__ = (
        UniqueConstraint("nonce", name="uq_robot_command_nonce"),
        Index("ix_robot_commands_robot_status", "robot_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    robot_id: Mapped[int] = mapped_column(ForeignKey("robots.id"))
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("robot_missions.id"))
    kind: Mapped[CommandKind] = mapped_column(_enum(CommandKind, 30))
    priority: Mapped[int] = mapped_column(Integer, default=0)                 # 100 = emergency stop
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    nonce: Mapped[str] = mapped_column(String(64))
    signature: Mapped[str] = mapped_column(String(64))                       # HMAC the robot can verify
    status: Mapped[CommandStatus] = mapped_column(_enum(CommandStatus, 20), default=CommandStatus.PENDING)
    issued_by_type: Mapped[str] = mapped_column(String(12))                  # operator | system | customer
    issued_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str | None] = mapped_column(String(300))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    robot_response: Mapped[str | None] = mapped_column(String(300))


class RobotIncident(TimestampMixin, Base):
    __tablename__ = "robot_incidents"
    __table_args__ = (
        Index("ix_robot_incidents_org_open", "org_id", "resolved_at"),
        Index("uq_robot_incident_open_dedup", "org_id", "dedup_key", unique=True, postgresql_where=text("resolved_at IS NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    robot_id: Mapped[int | None] = mapped_column(ForeignKey("robots.id"))
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("robot_missions.id"))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    kind: Mapped[IncidentKind] = mapped_column(_enum(IncidentKind, 30))
    severity: Mapped[str] = mapped_column(String(10))                        # critical | high | medium
    summary: Mapped[str] = mapped_column(String(500))
    dedup_key: Mapped[str] = mapped_column(String(120))
    refund_escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolution_note: Mapped[str | None] = mapped_column(String(1000))
