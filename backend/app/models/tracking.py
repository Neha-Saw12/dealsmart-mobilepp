"""Phase 6B: trips (one per dispatched shipment), GPS events, milestones, proof of delivery, exceptions, devices."""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String,
    UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class TripStatus(StrEnum):
    PLANNED = "planned"          # shipment dispatched, driver still missing
    READY = "ready"              # vehicle + driver known, not yet departed
    IN_PROGRESS = "in_progress"  # departed; GPS accepted
    ARRIVED = "arrived"          # at destination (recorded by a person, never by GPS alone)
    COMPLETED = "completed"      # proof of delivery + goods receipt complete
    EXCEPTION = "exception"
    CANCELLED = "cancelled"


class GpsSource(StrEnum):
    DRIVER_APP = "driver_app"
    TELEMATICS = "telematics"
    SYNTHETIC = "synthetic"      # local development / tests only; disabled unless ALLOW_SYNTHETIC_GPS


class ExceptionKind(StrEnum):
    DELAY = "delay"
    BREAKDOWN = "breakdown"
    DAMAGE = "damage"
    SHORTAGE = "shortage"
    REFUSED = "refused"
    WRONG_LOCATION = "wrong_location"
    OTHER = "other"


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class Trip(TimestampMixin, Base):
    __tablename__ = "fleet_trips"
    __table_args__ = (
        UniqueConstraint("shipment_id", name="uq_trip_shipment"),
        Index("ix_trips_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"))
    transfer_id: Mapped[int] = mapped_column(ForeignKey("stock_transfers.id"), index=True)
    assignment_id: Mapped[int | None] = mapped_column(ForeignKey("fleet_assignments.id"))
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    driver_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    source_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    destination_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    status: Mapped[TripStatus] = mapped_column(_enum(TripStatus, 20))
    status_before_exception: Mapped[TripStatus | None] = mapped_column(_enum(TripStatus, 20))
    planned_departure: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actual_departure: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estimated_arrival: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # only from a routing provider
    actual_arrival: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # latest accepted position (newest recorded_at wins; older/out-of-order events never overwrite it)
    last_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    last_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    last_accuracy_m: Mapped[Decimal | None] = mapped_column(Numeric(8, 1))
    last_speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    last_heading_deg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    last_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_source: Mapped[GpsSource | None] = mapped_column(_enum(GpsSource, 20))
    version: Mapped[int] = mapped_column(Integer, default=0)


class TripLocationEvent(Base):
    """High-volume GPS history. Purged after GPS_RETENTION_DAYS for finished trips (see services.tracking.purge)."""
    __tablename__ = "trip_location_events"
    __table_args__ = (
        UniqueConstraint("trip_id", "source", "source_event_id", name="uq_location_event_source"),
        Index("ix_location_events_trip_recorded", "trip_id", "recorded_at"),
        CheckConstraint("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name="ck_location_event_coords"),
    )
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("fleet_trips.id", ondelete="CASCADE"))
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"))
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    driver_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("telematics_devices.id"))
    lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    accuracy_m: Mapped[Decimal | None] = mapped_column(Numeric(8, 1))
    speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    heading_deg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[GpsSource] = mapped_column(_enum(GpsSource, 20))
    source_event_id: Mapped[str] = mapped_column(String(100))


REPEATABLE_MILESTONES = ("delivery_exception", "trip_paused", "trip_resumed")


class TripMilestone(Base):
    """Append-only (DB trigger). Single-occurrence milestones are unique per trip; exceptions and the driver's
    pause / resume can repeat."""
    __tablename__ = "trip_milestones"
    __table_args__ = (
        Index("uq_trip_milestone_once", "trip_id", "milestone", unique=True,
              postgresql_where=text("milestone NOT IN ('delivery_exception', 'trip_paused', 'trip_resumed')")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("fleet_trips.id"), index=True)
    milestone: Mapped[str] = mapped_column(String(40))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class DeliveryFile(Base):
    __tablename__ = "delivery_files"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("fleet_trips.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))           # photo | signature
    content_type: Mapped[str] = mapped_column(String(40))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(200))
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeliveryProof(Base):
    __tablename__ = "delivery_proofs"
    __table_args__ = (
        UniqueConstraint("trip_id", name="uq_delivery_proof_trip"),
        UniqueConstraint("org_id", "idempotency_key", name="uq_delivery_proof_idem"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("fleet_trips.id"))
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), index=True)
    recipient_name: Mapped[str] = mapped_column(String(120))
    recipient_phone: Mapped[str | None] = mapped_column(String(30))
    recipient_designation: Mapped[str | None] = mapped_column(String(80))
    delivered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    notes: Mapped[str | None] = mapped_column(String(1000))
    discrepancy_reference: Mapped[str | None] = mapped_column(String(200))
    photo_file_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_files.id"))
    signature_file_id: Mapped[int | None] = mapped_column(ForeignKey("delivery_files.id"))
    recorded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DeliveryException(Base):
    __tablename__ = "delivery_exceptions"
    __table_args__ = (
        # the driver app replays queued reports after being offline: same key = same report, never a duplicate
        Index("uq_delivery_exception_idem", "org_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("fleet_trips.id"), index=True)
    kind: Mapped[ExceptionKind] = mapped_column(_enum(ExceptionKind, 20))
    note: Mapped[str] = mapped_column(String(1000))
    reported_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str | None] = mapped_column(String(100))


class TelematicsDevice(TimestampMixin, Base):
    """Approved tracker bound to one vehicle. Only the SHA-256 of its key is stored."""
    __tablename__ = "telematics_devices"
    __table_args__ = (UniqueConstraint("key_hash", name="uq_device_key_hash"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    label: Mapped[str] = mapped_column(String(80))
    key_hash: Mapped[str] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
