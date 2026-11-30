"""Phase 3 mobile retail ("Deals on Wheels" / "Groceries on Wheels"): fleet vehicles that work as moving stores.

A mobile store is a fleet vehicle with its own inventory location (LocationType.VEHICLE). Its stock is held in the same
ledger as branches and godowns, so a unit on the van is never also sellable at the branch, online or at another till:
  load / replenish (branch or godown -> van)  VEHICLE_LOAD_OUT at the source, VEHICLE_LOAD_IN at the van
  unload (van -> branch or godown)            VEHICLE_LOAD_OUT at the van,    VEHICLE_LOAD_IN at the destination
  customer reservation at a stop              RESERVE / RELEASE at the van (billed through the Store POS)
  count: damaged / missing                    VEHICLE_DAMAGED / VEHICLE_MISSING at the van (after a second person approves)
Selling on the van is the Store POS (registers and sessions at the van's location).

Arrival windows are planned by people; actual arrival / departure times come from recorded events. Nothing estimates
or invents an arrival time.
"""
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Date, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


def _enum(e, length=20):
    return Enum(e, native_enum=False, length=length)


class MobileStoreClass(StrEnum):
    GROCERY = "grocery"            # groceries on wheels
    HOUSEHOLD = "household"
    GENERAL = "general"            # deals on wheels: approved general merchandise
    CHILLED = "chilled"            # refrigerated body: chilled / frozen goods allowed


class LoadDirection(StrEnum):
    LOAD = "load"                  # branch / godown -> van (initial load or replenishment)
    UNLOAD = "unload"              # van -> branch / godown


class LoadStatus(StrEnum):
    PREPARED = "prepared"          # picked; units reserved at the sending location
    COMPLETED = "completed"        # the receiving side confirmed what arrived
    CANCELLED = "cancelled"


class CountStatus(StrEnum):
    SUBMITTED = "submitted"        # counted by the crew; nothing written off yet
    APPROVED = "approved"          # a second person approved: damaged / missing written off
    REJECTED = "rejected"


class RunStatus(StrEnum):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class StopVisitStatus(StrEnum):
    SCHEDULED = "scheduled"
    ARRIVED = "arrived"
    DEPARTED = "departed"
    MISSED = "missed"
    CANCELLED = "cancelled"
    MOVED = "moved"                # reassigned to another run (see moved_to_id)


class ReservationStatus(StrEnum):
    RESERVED = "reserved"
    COLLECTED = "collected"        # billed at the van (Store POS sale)
    CANCELLED = "cancelled"        # by the customer or staff
    EXPIRED = "expired"            # not collected before the van left the stop
    MISSED = "missed"              # the van did not make the stop


LIVE_RUN = ("PLANNED", "IN_PROGRESS")     # stored enum names
OPEN_RESERVATION = ("RESERVED",)


class MobileStore(TimestampMixin, Base):
    """A registered mobile store: one fleet vehicle, one stock location, one base branch."""
    __tablename__ = "mobile_stores"
    __table_args__ = (
        UniqueConstraint("vehicle_id", name="uq_mobile_store_vehicle"),
        UniqueConstraint("location_id", name="uq_mobile_store_location"),
        UniqueConstraint("org_id", "code", name="uq_mobile_store_code"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(120))
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))          # LocationType.VEHICLE
    base_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))     # home branch (loads, unloads, cash)
    classification: Mapped[MobileStoreClass] = mapped_column(_enum(MobileStoreClass))
    approved_category_ids: Mapped[list] = mapped_column(JSON, default=list)       # empty = any active category
    min_shelf_life_days: Mapped[int] = mapped_column(Integer, default=0)          # expiry-tracked goods must keep this many days
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class VehicleLoad(TimestampMixin, Base):
    """Loading, replenishment or unloading between the van and a branch / godown. Two steps: the sender prepares (units
    reserved), the receiver confirms what actually arrived (shortfalls stay at the sender)."""
    __tablename__ = "vehicle_loads"
    __table_args__ = (
        UniqueConstraint("org_id", "idempotency_key", name="uq_vehicle_load_idempotency"),
        Index("ix_vehicle_loads_store_status", "store_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    store_id: Mapped[int] = mapped_column(ForeignKey("mobile_stores.id"), index=True)
    direction: Mapped[LoadDirection] = mapped_column(_enum(LoadDirection))
    other_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))    # the branch / godown side
    run_id: Mapped[int | None] = mapped_column(ForeignKey("mobile_runs.id"))      # replenishment for a run
    status: Mapped[LoadStatus] = mapped_column(_enum(LoadStatus), default=LoadStatus.PREPARED)
    note: Mapped[str | None] = mapped_column(String(500))
    load_check: Mapped[dict] = mapped_column(JSON, default=dict)                  # weight vs vehicle capacity at preparation
    prepared_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    completed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=0)
    lines: Mapped[list["VehicleLoadLine"]] = relationship(order_by="VehicleLoadLine.id", cascade="all, delete-orphan")


class VehicleLoadLine(Base):
    __tablename__ = "vehicle_load_lines"
    __table_args__ = (
        UniqueConstraint("load_id", "sku_id", name="uq_vehicle_load_line"),
        CheckConstraint("planned_quantity > 0", name="ck_vehicle_load_planned"),
        CheckConstraint("received_quantity IS NULL OR (received_quantity >= 0 AND received_quantity <= planned_quantity)",
                        name="ck_vehicle_load_received"),
        CheckConstraint("damaged_quantity >= 0", name="ck_vehicle_load_damaged"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    load_id: Mapped[int] = mapped_column(ForeignKey("vehicle_loads.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    planned_quantity: Mapped[int] = mapped_column(Integer)
    received_quantity: Mapped[int | None] = mapped_column(Integer)
    damaged_quantity: Mapped[int] = mapped_column(Integer, default=0)            # arrived damaged (unload only): written off
    expiry_date: Mapped[date | None] = mapped_column(Date)                       # required for expiry-tracked products


class VehicleStockLot(Base):
    """Expiry-dated units on the van for expiry-tracked products (Product.track_batches). Sales and write-offs take the
    earliest expiry first; expired units are not sold."""
    __tablename__ = "vehicle_stock_lots"
    __table_args__ = (
        UniqueConstraint("store_id", "sku_id", "expiry_date", name="uq_vehicle_lot"),
        CheckConstraint("quantity >= 0", name="ck_vehicle_lot_qty"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    store_id: Mapped[int] = mapped_column(ForeignKey("mobile_stores.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    expiry_date: Mapped[date] = mapped_column(Date)
    quantity: Mapped[int] = mapped_column(Integer, default=0)


class VehicleCount(TimestampMixin, Base):
    """Stock reconciliation on the van: the crew counts; a second person approves the write-off of damaged and missing
    units. Surpluses are reported, never added automatically (use an inventory adjustment)."""
    __tablename__ = "vehicle_counts"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    store_id: Mapped[int] = mapped_column(ForeignKey("mobile_stores.id"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("mobile_runs.id"))
    status: Mapped[CountStatus] = mapped_column(_enum(CountStatus), default=CountStatus.SUBMITTED)
    note: Mapped[str | None] = mapped_column(String(500))
    counted_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(500))
    lines: Mapped[list["VehicleCountLine"]] = relationship(order_by="VehicleCountLine.id", cascade="all, delete-orphan")


class VehicleCountLine(Base):
    __tablename__ = "vehicle_count_lines"
    __table_args__ = (
        UniqueConstraint("count_id", "sku_id", name="uq_vehicle_count_line"),
        CheckConstraint("expected_quantity >= 0 AND counted_quantity >= 0 AND damaged_quantity >= 0 AND missing_quantity >= 0",
                        name="ck_vehicle_count_nonneg"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    count_id: Mapped[int] = mapped_column(ForeignKey("vehicle_counts.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    expected_quantity: Mapped[int] = mapped_column(Integer)     # on hand in the ledger when counted
    counted_quantity: Mapped[int] = mapped_column(Integer)      # good, sellable units found
    damaged_quantity: Mapped[int] = mapped_column(Integer, default=0)
    missing_quantity: Mapped[int] = mapped_column(Integer, default=0)   # expected - counted - damaged (when positive)
    surplus_quantity: Mapped[int] = mapped_column(Integer, default=0)   # found more than expected: reported only


class ServiceZone(TimestampMixin, Base):
    """A neighborhood the mobile stores serve (by postal codes), owned by a branch."""
    __tablename__ = "service_zones"
    __table_args__ = (UniqueConstraint("org_id", "code", name="uq_service_zone_code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    code: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(100))
    postal_codes: Mapped[list] = mapped_column(JSON, default=list)
    base_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class ServiceStop(TimestampMixin, Base):
    """An apartment complex, community or other place where the van parks and sells."""
    __tablename__ = "service_stops"
    __table_args__ = (
        CheckConstraint("max_bookings_per_visit > 0", name="ck_service_stop_capacity"),
        CheckConstraint("(lat IS NULL AND lng IS NULL) OR (lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180)", name="ck_service_stop_coords"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("service_zones.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(20))           # apartment | community | office | market | other
    address: Mapped[str] = mapped_column(String(300))
    postal_code: Mapped[str] = mapped_column(String(12))
    lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    max_bookings_per_visit: Mapped[int] = mapped_column(Integer, default=30)
    access_note: Mapped[str | None] = mapped_column(String(300))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class MobileRun(TimestampMixin, Base):
    """One day's route of a mobile store: driver, crew and the ordered stops (the route manifest)."""
    __tablename__ = "mobile_runs"
    __table_args__ = (
        Index("uq_mobile_run_store_day", "store_id", "run_date", unique=True, postgresql_where=text("status IN ('PLANNED', 'IN_PROGRESS')")),
        Index("uq_mobile_run_driver_day", "driver_user_id", "run_date", unique=True, postgresql_where=text("status IN ('PLANNED', 'IN_PROGRESS')")),
        Index("ix_mobile_runs_org_date", "org_id", "run_date"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    store_id: Mapped[int] = mapped_column(ForeignKey("mobile_stores.id"), index=True)
    run_date: Mapped[date] = mapped_column(Date)
    driver_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    crew_user_ids: Mapped[list] = mapped_column(JSON, default=list)      # staff selling on the van (Store POS cashiers)
    status: Mapped[RunStatus] = mapped_column(_enum(RunStatus), default=RunStatus.PLANNED)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(Integer, default=0)
    stops: Mapped[list["RunStop"]] = relationship(order_by="RunStop.sequence", cascade="all, delete-orphan")


class RunStop(Base):
    __tablename__ = "mobile_run_stops"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_run_stop_sequence"),
        CheckConstraint("window_end > window_start", name="ck_run_stop_window"),
        CheckConstraint("max_bookings > 0", name="ck_run_stop_capacity"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("mobile_runs.id", ondelete="CASCADE"), index=True)
    stop_id: Mapped[int] = mapped_column(ForeignKey("service_stops.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))   # planned by a person
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    max_bookings: Mapped[int] = mapped_column(Integer)
    status: Mapped[StopVisitStatus] = mapped_column(_enum(StopVisitStatus), default=StopVisitStatus.SCHEDULED)
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))     # recorded, never estimated
    departed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missed_reason: Mapped[str | None] = mapped_column(String(300))
    moved_to_id: Mapped[int | None] = mapped_column(ForeignKey("mobile_run_stops.id"))


class RunEvent(Base):
    """Append-only run history (DB trigger): start, arrive, depart, missed, positions, reassignment, completion. Device
    events carry an Idempotency-Key (offline replay) and the time recorded on the device."""
    __tablename__ = "mobile_run_events"
    __table_args__ = (
        Index("uq_mobile_run_event_key", "org_id", "idempotency_key", unique=True, postgresql_where=text("idempotency_key IS NOT NULL")),
        CheckConstraint("(lat IS NULL AND lng IS NULL) OR (lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180)", name="ck_run_event_coords"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    run_id: Mapped[int] = mapped_column(ForeignKey("mobile_runs.id"), index=True)
    run_stop_id: Mapped[int | None] = mapped_column(ForeignKey("mobile_run_stops.id"))
    event: Mapped[str] = mapped_column(String(40))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class MobileReservation(TimestampMixin, Base):
    """A customer's reservation of van stock for pickup at one stop visit. Units are reserved on the van's ledger."""
    __tablename__ = "mobile_reservations"
    __table_args__ = (
        UniqueConstraint("org_id", "reference", name="uq_mobile_reservation_reference"),
        UniqueConstraint("customer_id", "idempotency_key", name="uq_mobile_reservation_idempotency"),
        Index("ix_mobile_reservations_stop_status", "run_stop_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    reference: Mapped[str] = mapped_column(String(30))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("mobile_stores.id"))
    run_stop_id: Mapped[int] = mapped_column(ForeignKey("mobile_run_stops.id"))
    status: Mapped[ReservationStatus] = mapped_column(_enum(ReservationStatus), default=ReservationStatus.RESERVED)
    estimated_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))      # at reservation; the van bills current prices
    currency: Mapped[str] = mapped_column(String(3))
    pos_sale_id: Mapped[int | None] = mapped_column(ForeignKey("pos_sales.id"))
    closed_reason: Mapped[str | None] = mapped_column(String(300))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=0)
    lines: Mapped[list["MobileReservationLine"]] = relationship(order_by="MobileReservationLine.id", cascade="all, delete-orphan")


class MobileReservationLine(Base):
    __tablename__ = "mobile_reservation_lines"
    __table_args__ = (
        UniqueConstraint("reservation_id", "sku_id", name="uq_mobile_reservation_line"),
        CheckConstraint("quantity > 0 AND quantity <= 20", name="ck_mobile_reservation_qty"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("mobile_reservations.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    sku_code: Mapped[str] = mapped_column(String(100))
    product_name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))           # price list at reservation (estimate)


class RunCost(Base):
    """A cost of a run (fuel, crew, tolls...) with its document reference. Counted in cost reports only after a second
    person verified it: no cost is ever estimated."""
    __tablename__ = "mobile_run_costs"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_run_cost_amount"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    run_id: Mapped[int] = mapped_column(ForeignKey("mobile_runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))           # fuel | crew | toll | parking | maintenance | other
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    reference: Mapped[str] = mapped_column(String(100))     # bill / receipt / payroll reference
    recorded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
