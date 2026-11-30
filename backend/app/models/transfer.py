from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint, DateTime, Enum, ForeignKey, Integer, Numeric, String, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class TransferStatus(StrEnum):
    DRAFT = "draft"
    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    READY_FOR_DISPATCH = "ready_for_dispatch"
    DISPATCHED = "dispatched"
    IN_TRANSIT = "in_transit"
    PARTIALLY_RECEIVED = "partially_received"
    RECEIVED = "received"
    RECONCILED = "reconciled"
    CANCELLED = "cancelled"


class CapacityStatus(StrEnum):
    NOT_CHECKED = "not_checked"            # before approval
    OK = "ok"                              # measured, fits, capacity reserved
    INSUFFICIENT = "insufficient"          # measured, does not fit (approval blocked)
    UNCONFIGURED = "unconfigured"          # destination has no capacity configuration
    MISSING_SKU_DATA = "missing_sku_data"  # some SKU lacks the measurement for the destination unit
    REVIEWED = "reviewed"                  # unverifiable, approved with an authorized override


class ShipmentStatus(StrEnum):
    DISPATCHED = "dispatched"
    IN_TRANSIT = "in_transit"
    DELIVERED = "delivered"                # arrived at destination, awaiting goods receipt
    PARTIALLY_RECEIVED = "partially_received"
    RECEIVED = "received"


class ReceiptStatus(StrEnum):
    PARTIAL = "partial"
    COMPLETE = "complete"


class StockTransfer(TimestampMixin, Base):
    __tablename__ = "stock_transfers"
    __table_args__ = (
        CheckConstraint("source_location_id <> destination_location_id", name="ck_transfer_distinct_locations"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    source_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    destination_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    status: Mapped[TransferStatus] = mapped_column(
        Enum(TransferStatus, native_enum=False, length=30), default=TransferStatus.DRAFT, index=True
    )
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))  # approver or rejecter
    reconciled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancelled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(String(1000))
    decision_reason: Mapped[str | None] = mapped_column(String(1000))
    capacity_status: Mapped[CapacityStatus] = mapped_column(
        Enum(CapacityStatus, native_enum=False, length=30), default=CapacityStatus.NOT_CHECKED
    )
    capacity_unit: Mapped[str | None] = mapped_column(String(20))
    # Destination capacity held while APPROVED/READY_FOR_DISPATCH (in the destination's unit).
    capacity_required: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))
    capacity_override_reason: Mapped[str | None] = mapped_column(String(1000))

    items: Mapped[list["StockTransferItem"]] = relationship(
        back_populates="transfer", order_by="StockTransferItem.sku_id", cascade="all, delete-orphan"
    )


class StockTransferItem(Base):
    __tablename__ = "stock_transfer_items"
    __table_args__ = (
        UniqueConstraint("transfer_id", "sku_id"),
        CheckConstraint("requested_quantity > 0", name="ck_item_requested_pos"),
        CheckConstraint("approved_quantity >= 0 AND approved_quantity <= requested_quantity",
                        name="ck_item_approved_range"),
        CheckConstraint("dispatched_quantity >= 0 AND dispatched_quantity <= approved_quantity",
                        name="ck_item_dispatched_range"),
        CheckConstraint("received_quantity >= 0 AND damaged_quantity >= 0 AND missing_quantity >= 0",
                        name="ck_item_receipt_nonneg"),
        CheckConstraint("received_quantity + damaged_quantity + missing_quantity <= dispatched_quantity",
                        name="ck_item_receipt_le_dispatched"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("stock_transfers.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    requested_quantity: Mapped[int] = mapped_column(Integer)
    approved_quantity: Mapped[int] = mapped_column(Integer, default=0)
    dispatched_quantity: Mapped[int] = mapped_column(Integer, default=0)
    received_quantity: Mapped[int] = mapped_column(Integer, default=0)
    damaged_quantity: Mapped[int] = mapped_column(Integer, default=0)
    missing_quantity: Mapped[int] = mapped_column(Integer, default=0)

    transfer: Mapped[StockTransfer] = relationship(back_populates="items")

    @property
    def outstanding_quantity(self) -> int:
        return self.dispatched_quantity - self.received_quantity - self.damaged_quantity - self.missing_quantity


class Shipment(TimestampMixin, Base):
    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("org_id", "shipment_reference"),
        UniqueConstraint("org_id", "dispatch_idempotency_key"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("stock_transfers.id"), unique=True)
    shipment_reference: Mapped[str] = mapped_column(String(50))
    status: Mapped[ShipmentStatus] = mapped_column(
        Enum(ShipmentStatus, native_enum=False, length=30), default=ShipmentStatus.DISPATCHED, index=True
    )
    # Set from the fleet assignment at dispatch (Phase 6A).
    assigned_vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"))
    assigned_driver_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    dispatched_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    dispatch_idempotency_key: Mapped[str] = mapped_column(String(100))
    dispatched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    in_transit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"
    __table_args__ = (UniqueConstraint("org_id", "idempotency_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), index=True)
    received_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[ReceiptStatus] = mapped_column(Enum(ReceiptStatus, native_enum=False, length=20))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    notes: Mapped[str | None] = mapped_column(String(1000))

    lines: Mapped[list["GoodsReceiptLine"]] = relationship(
        order_by="GoodsReceiptLine.sku_id", cascade="all, delete-orphan"
    )


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (
        UniqueConstraint("receipt_id", "sku_id"),
        CheckConstraint("received_quantity >= 0 AND damaged_quantity >= 0 AND missing_quantity >= 0",
                        name="ck_receipt_line_nonneg"),
        CheckConstraint("received_quantity + damaged_quantity + missing_quantity > 0",
                        name="ck_receipt_line_nonzero"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("goods_receipts.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    received_quantity: Mapped[int] = mapped_column(Integer, default=0)
    damaged_quantity: Mapped[int] = mapped_column(Integer, default=0)
    missing_quantity: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str | None] = mapped_column(String(500))
