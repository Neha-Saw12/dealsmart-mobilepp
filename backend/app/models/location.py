from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, Enum, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin


class LocationType(StrEnum):
    BRANCH = "branch"
    WAREHOUSE = "warehouse"
    VEHICLE = "vehicle"        # Phase 3: a mobile store's stock (services.mobile_retail); created with the mobile store


class CapacityUnit(StrEnum):
    PALLET_SLOTS = "pallet_slots"
    CUBIC_METERS = "cubic_meters"
    KILOGRAMS = "kilograms"


class Region(TimestampMixin, Base):
    __tablename__ = "regions"
    __table_args__ = (UniqueConstraint("org_id", "code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    code: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(200))
    country: Mapped[str] = mapped_column(String(100))
    state: Mapped[str | None] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Location(TimestampMixin, Base):
    """A branch or a warehouse (godown). Stock is held per location."""
    __tablename__ = "locations"
    __table_args__ = (
        UniqueConstraint("org_id", "code"),
        CheckConstraint("alert_threshold_pct > 0 AND alert_threshold_pct < critical_threshold_pct "
                        "AND critical_threshold_pct <= 100", name="ck_location_thresholds"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    region_id: Mapped[int] = mapped_column(ForeignKey("regions.id"), index=True)
    type: Mapped[LocationType] = mapped_column(Enum(LocationType, native_enum=False, length=20))
    code: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100))
    address: Mapped[str | None] = mapped_column(String(500))
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    capacity_unit: Mapped[CapacityUnit | None] = mapped_column(Enum(CapacityUnit, native_enum=False, length=20))
    capacity_total: Mapped[float | None] = mapped_column(Numeric(14, 3))
    alert_threshold_pct: Mapped[int] = mapped_column(default=80)
    critical_threshold_pct: Mapped[int] = mapped_column(default=90)
    # Phase 4: an alert only de-escalates/resolves once occupancy falls this many points below a threshold
    alert_hysteresis_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal(2), server_default="2")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
