"""Phase 6A: vehicles, driver profiles and vehicle/driver assignment of (planned) shipments."""
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, CheckConstraint, Date, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class VehicleType(StrEnum):
    VAN = "van"
    PICKUP = "pickup"
    LCV = "lcv"            # light commercial vehicle
    MCV = "mcv"            # medium commercial vehicle
    HCV = "hcv"            # heavy commercial vehicle
    CONTAINER = "container"


class VehicleStatus(StrEnum):
    AVAILABLE = "available"
    ASSIGNED = "assigned"              # booked for a planned shipment, not yet dispatched
    IN_TRANSIT = "in_transit"          # carrying a dispatched shipment
    UNDER_MAINTENANCE = "under_maintenance"
    INACTIVE = "inactive"


class DriverAvailability(StrEnum):
    AVAILABLE = "available"
    ASSIGNED = "assigned"
    ON_TRIP = "on_trip"
    OFF_DUTY = "off_duty"
    INACTIVE = "inactive"


class AssignmentStatus(StrEnum):
    PLANNED = "planned"        # transfer approved / ready; vehicle (and maybe driver) booked
    DISPATCHED = "dispatched"  # shipment left; vehicle and driver are on the trip
    COMPLETED = "completed"    # goods arrived (delivered / received / reconciled)
    RELEASED = "released"      # reassigned or the transfer was cancelled before dispatch


LIVE_ASSIGNMENT = ("PLANNED", "DISPATCHED")  # stored enum names (non-native enum stores the member name)


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class Vehicle(TimestampMixin, Base):
    __tablename__ = "vehicles"
    __table_args__ = (
        UniqueConstraint("org_id", "registration_jurisdiction", "registration_number", name="uq_vehicle_registration"),
        CheckConstraint("max_load_kg > 0", name="ck_vehicle_max_load_pos"),
        CheckConstraint("max_volume_m3 IS NULL OR max_volume_m3 > 0", name="ck_vehicle_volume_pos"),
        CheckConstraint("max_pallets IS NULL OR max_pallets > 0", name="ck_vehicle_pallets_pos"),
        Index("ix_vehicles_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    registration_number: Mapped[str] = mapped_column(String(20))         # normalised: upper case, no spaces
    registration_jurisdiction: Mapped[str] = mapped_column(String(10), default="IN")
    vehicle_type: Mapped[VehicleType] = mapped_column(_enum(VehicleType, 20))
    make_model: Mapped[str] = mapped_column(String(120))
    max_load_kg: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    max_volume_m3: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    max_pallets: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[VehicleStatus] = mapped_column(_enum(VehicleStatus), default=VehicleStatus.AVAILABLE)
    home_location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"), index=True)
    insurance_expiry: Mapped[date] = mapped_column(Date)
    fitness_expiry: Mapped[date] = mapped_column(Date)
    rc_number: Mapped[str | None] = mapped_column(String(60))
    rc_expiry: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(String(500))
    version: Mapped[int] = mapped_column(Integer, default=0)


class DriverProfile(TimestampMixin, Base):
    """Fleet details for an existing user with the `driver` role (no second identity)."""
    __tablename__ = "driver_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_driver_profile_user"),
        UniqueConstraint("org_id", "driver_code", name="uq_driver_code"),
        UniqueConstraint("org_id", "license_number", name="uq_driver_license"),
        Index("ix_driver_profiles_org_availability", "org_id", "availability"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    driver_code: Mapped[str] = mapped_column(String(40))
    contact_phone: Mapped[str | None] = mapped_column(String(30))
    license_number: Mapped[str] = mapped_column(String(40))
    license_expiry: Mapped[date] = mapped_column(Date)
    authorized_vehicle_types: Mapped[list] = mapped_column(JSON, default=list)
    home_location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"), index=True)
    availability: Mapped[DriverAvailability] = mapped_column(_enum(DriverAvailability), default=DriverAvailability.AVAILABLE)
    default_vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"))


class FleetAssignment(TimestampMixin, Base):
    """Vehicle/driver booked for the shipment of one transfer (one shipment per transfer, Phase 3)."""
    __tablename__ = "fleet_assignments"
    __table_args__ = (
        Index("uq_fleet_assignment_transfer_live", "transfer_id", unique=True,
              postgresql_where=text("status IN ('PLANNED', 'DISPATCHED')")),
        Index("uq_fleet_assignment_vehicle_live", "vehicle_id", unique=True,
              postgresql_where=text("status IN ('PLANNED', 'DISPATCHED')")),
        Index("uq_fleet_assignment_driver_live", "driver_user_id", unique=True,
              postgresql_where=text("status IN ('PLANNED', 'DISPATCHED') AND driver_user_id IS NOT NULL")),
        Index("ix_fleet_assignments_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    transfer_id: Mapped[int] = mapped_column(ForeignKey("stock_transfers.id"), index=True)
    shipment_id: Mapped[int | None] = mapped_column(ForeignKey("shipments.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    driver_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    status: Mapped[AssignmentStatus] = mapped_column(_enum(AssignmentStatus, 20), default=AssignmentStatus.PLANNED)
    scheduled_dispatch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    load: Mapped[dict] = mapped_column(JSON, default=dict)          # load + capacity check at assignment time
    override_reason: Mapped[str | None] = mapped_column(String(500))
    assigned_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_reason: Mapped[str | None] = mapped_column(String(300))


class FleetAssignmentEvent(Base):
    """Append-only assignment history; also stores Idempotency-Keys of assignment requests."""
    __tablename__ = "fleet_assignment_events"
    __table_args__ = (
        Index("uq_fleet_event_idempotency", "org_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("stock_transfers.id"), index=True)
    assignment_id: Mapped[int | None] = mapped_column(ForeignKey("fleet_assignments.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"), index=True)
    driver_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    request: Mapped[dict] = mapped_column(JSON, default=dict)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
