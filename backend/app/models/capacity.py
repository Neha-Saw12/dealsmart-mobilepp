"""Phase 4: capacity snapshots, alerts, notifications, outbox, stock levels, redistribution recommendations."""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class OccupancyStatus(StrEnum):
    KNOWN = "known"                        # every unit of stock and every inbound hold is measurable
    UNCONFIGURED = "unconfigured"          # godown has no capacity_unit / capacity_total
    MISSING_SKU_DATA = "missing_sku_data"  # some SKU lacks the measurement for the godown's unit


class CapacityLevel(StrEnum):
    NORMAL = "normal"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class AlertType(StrEnum):
    CAPACITY_THRESHOLD = "capacity_threshold"        # projected occupancy at/above the warning threshold
    CAPACITY_DATA_QUALITY = "capacity_data_quality"  # occupancy cannot be determined


class AlertSeverity(StrEnum):
    WARNING = "warning"
    CRITICAL = "critical"


class AlertStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


ACTIVE_ALERT_STATUSES = (AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED)


class OutboxStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    DEAD = "dead"        # gave up after max attempts; needs operator attention


class RecommendationStatus(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"        # a normal Phase 3 transfer request was created
    SUPERSEDED = "superseded"    # replaced by a newer evaluation (stock or capacity changed)


class RecommendationBasis(StrEnum):
    CONFIGURED_DEMAND = "configured_demand"  # destination below its configured reorder point
    CAPACITY_BASED = "capacity_based"        # no demand signal; only relieves an over-threshold source


def _enum(e, length=30):
    # stored like the rest of the schema: non-native enum holding the member NAME (e.g. 'OPEN')
    return Enum(e, native_enum=False, length=length)


class CapacitySnapshot(Base):
    """One row per capacity evaluation of a godown (history for trends / audits)."""
    __tablename__ = "warehouse_capacity_snapshots"
    __table_args__ = (Index("ix_capacity_snapshots_location_created", "location_id", "created_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    status: Mapped[OccupancyStatus] = mapped_column(_enum(OccupancyStatus))
    level: Mapped[CapacityLevel] = mapped_column(_enum(CapacityLevel, 20))
    unit: Mapped[str | None] = mapped_column(String(20))
    capacity_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    physical: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    inbound_in_transit: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    inbound_reserved: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    projected: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    physical_pct: Mapped[Decimal | None] = mapped_column(Numeric(9, 2))
    projected_pct: Mapped[Decimal | None] = mapped_column(Numeric(9, 2))
    missing_sku_ids: Mapped[list] = mapped_column(JSON, default=list)
    trigger: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CapacityAlert(TimestampMixin, Base):
    __tablename__ = "capacity_alerts"
    __table_args__ = (
        # at most one active alert per godown and condition
        Index("uq_capacity_alerts_active", "location_id", "alert_type", unique=True,
              postgresql_where=text("status IN ('OPEN', 'ACKNOWLEDGED')")),
        Index("ix_capacity_alerts_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    alert_type: Mapped[AlertType] = mapped_column(_enum(AlertType))
    severity: Mapped[AlertSeverity] = mapped_column(_enum(AlertSeverity, 20))
    status: Mapped[AlertStatus] = mapped_column(_enum(AlertStatus, 20), default=AlertStatus.OPEN)
    unit: Mapped[str | None] = mapped_column(String(20))
    physical_pct: Mapped[Decimal | None] = mapped_column(Numeric(9, 2))
    projected_pct: Mapped[Decimal | None] = mapped_column(Numeric(9, 2))
    physical: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    projected: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    trigger: Mapped[dict] = mapped_column(JSON, default=dict)
    escalation_count: Mapped[int] = mapped_column(Integer, default=0)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Notification(Base):
    """In-app notification for one user. `dedup_key` makes delivery retry-safe."""
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "dedup_key", name="uq_notifications_user_dedup"),
        Index("ix_notifications_user_unread", "user_id", "read_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(50))
    severity: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(String(2000))
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("capacity_alerts.id"))
    dedup_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NotificationDeliveryException(Base):
    """No eligible recipient existed for an alert notification."""
    __tablename__ = "notification_delivery_exceptions"
    __table_args__ = (UniqueConstraint("org_id", "dedup_key", name="uq_delivery_exceptions_dedup"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    alert_id: Mapped[int | None] = mapped_column(ForeignKey("capacity_alerts.id"), index=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    reason: Mapped[str] = mapped_column(String(500))
    required_roles: Mapped[list] = mapped_column(JSON, default=list)
    dedup_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OutboxEvent(Base):
    """Transactional outbox: written in the same transaction as the change, processed by the worker."""
    __tablename__ = "event_outbox"
    __table_args__ = (
        Index("ix_event_outbox_ready", "status", "available_at"),
        # notification events are deduplicated; capacity evaluations are coalesced by the worker instead
        Index("uq_event_outbox_dedup", "org_id", "dedup_key", unique=True,
              postgresql_where=text("dedup_key IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    topic: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    dedup_key: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[OutboxStatus] = mapped_column(_enum(OutboxStatus, 20), default=OutboxStatus.PENDING)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(2000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StockLevelSetting(TimestampMixin, Base):
    """Configured replenishment levels per location and SKU (the only demand signal in Phase 4)."""
    __tablename__ = "stock_level_settings"
    __table_args__ = (
        UniqueConstraint("location_id", "sku_id"),
        CheckConstraint("reorder_point >= 0", name="ck_stock_level_reorder_nonneg"),
        CheckConstraint("max_level IS NULL OR max_level >= reorder_point", name="ck_stock_level_max_ge_reorder"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    reorder_point: Mapped[int] = mapped_column(Integer)
    max_level: Mapped[int | None] = mapped_column(Integer)
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class RedistributionRecommendation(TimestampMixin, Base):
    __tablename__ = "redistribution_recommendations"
    __table_args__ = (
        Index("uq_redistribution_open", "source_location_id", "destination_location_id", "sku_id", unique=True,
              postgresql_where=text("status = 'OPEN'")),
        Index("ix_redistribution_org_status", "org_id", "status"),
        CheckConstraint("source_location_id <> destination_location_id", name="ck_redistribution_distinct"),
        CheckConstraint("suggested_quantity > 0", name="ck_redistribution_qty_pos"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    source_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    destination_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    suggested_quantity: Mapped[int] = mapped_column(Integer)
    source_available: Mapped[int] = mapped_column(Integer)
    destination_available_capacity: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    destination_unit: Mapped[str] = mapped_column(String(20))
    basis: Mapped[RecommendationBasis] = mapped_column(_enum(RecommendationBasis))
    reason: Mapped[str] = mapped_column(String(1000))
    capacity_impact: Mapped[dict] = mapped_column(JSON, default=dict)
    demand_evidence: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[RecommendationStatus] = mapped_column(_enum(RecommendationStatus, 20),
                                                         default=RecommendationStatus.OPEN)
    transfer_id: Mapped[int | None] = mapped_column(ForeignKey("stock_transfers.id"))
    accepted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
