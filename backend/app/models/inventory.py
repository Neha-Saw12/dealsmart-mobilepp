from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class MovementType(StrEnum):
    RECEIPT = "receipt"
    ADJUSTMENT = "adjustment"
    RESERVE = "reserve"
    RELEASE = "release"
    TRANSFER_OUT = "transfer_out"            # source: on_hand -q, reserved -q
    TRANSFER_IN_TRANSIT = "transfer_in_transit"  # destination: in_transit +q
    TRANSFER_IN = "transfer_in"              # destination: in_transit -q, on_hand +q
    TRANSFER_DAMAGED = "transfer_damaged"    # destination: in_transit -q (written off)
    TRANSFER_MISSING = "transfer_missing"    # destination: in_transit -q (shortage)
    ORDER_FULFILLED = "order_fulfilled"      # customer order handed over: on_hand -q, reserved -q (Phase 7A)
    RETURN_RESTOCK = "return_restock"        # accepted, resellable customer return: on_hand +q (Feedback & Returns)
    POS_SALE = "pos_sale"                    # store POS sale: on_hand -q (offline allocation consumed: reserved -q too)
    VEHICLE_LOAD_OUT = "vehicle_load_out"    # mobile store load / unload, sending side: on_hand -q, reserved -planned
    VEHICLE_LOAD_IN = "vehicle_load_in"      # mobile store load / unload, receiving side: on_hand +q
    VEHICLE_DAMAGED = "vehicle_damaged"      # van stock count: damaged units written off (approved), on_hand -q
    VEHICLE_MISSING = "vehicle_missing"      # van stock count: missing units written off (approved), on_hand -q


class AdjustmentStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class InventoryBalance(TimestampMixin, Base):
    """Current stock per (location, sku). Only changed via services.inventory."""
    __tablename__ = "inventory_balances"
    __table_args__ = (
        UniqueConstraint("location_id", "sku_id"),
        CheckConstraint("on_hand >= 0", name="ck_balance_on_hand_nonneg"),
        CheckConstraint("reserved >= 0", name="ck_balance_reserved_nonneg"),
        CheckConstraint("reserved <= on_hand", name="ck_balance_reserved_le_on_hand"),
        CheckConstraint("in_transit >= 0", name="ck_balance_in_transit_nonneg"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    on_hand: Mapped[int] = mapped_column(Integer, default=0)
    reserved: Mapped[int] = mapped_column(Integer, default=0)
    in_transit: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=0)

    @property
    def available(self) -> int:
        return self.on_hand - self.reserved


class InventoryMovement(Base):
    """Append-only stock ledger. Never updated or deleted."""
    __tablename__ = "inventory_movements"
    __table_args__ = (UniqueConstraint("org_id", "idempotency_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    type: Mapped[MovementType] = mapped_column(Enum(MovementType, native_enum=False, length=20))
    on_hand_delta: Mapped[int] = mapped_column(Integer, default=0)
    reserved_delta: Mapped[int] = mapped_column(Integer, default=0)
    on_hand_after: Mapped[int] = mapped_column(Integer)
    reserved_after: Mapped[int] = mapped_column(Integer)
    in_transit_delta: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    in_transit_after: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reference_type: Mapped[str | None] = mapped_column(String(50))
    reference_id: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    # null for system / customer-initiated movements (Phase 7A); reference_type + reference_id identify the cause
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class InventoryAdjustment(TimestampMixin, Base):
    """Manual stock corrections require a second user's approval before hitting the ledger."""
    __tablename__ = "inventory_adjustments"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    quantity_delta: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[AdjustmentStatus] = mapped_column(
        Enum(AdjustmentStatus, native_enum=False, length=20), default=AdjustmentStatus.PENDING
    )
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    movement_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_movements.id"))
