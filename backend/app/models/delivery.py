"""Customer home delivery by DealsMart drivers.

A `CustomerDelivery` is one attempt to bring a delivery order from its branch to the customer, by one driver. The order
keeps its own lifecycle (services.commerce); the driver's handover / departure / delivery move the order through the
same transitions staff use (dispatched -> out for delivery -> delivered), so stock, customer tracking history and
notifications stay single-sourced. A failed attempt puts the order on hold (delivery_failed exception) for the branch to
resolve and re-assign.
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import JSON, BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class CustomerDeliveryStatus(StrEnum):
    ASSIGNED = "assigned"                  # booked; goods still at the branch
    PICKED_UP = "picked_up"                # handed over to the driver at the branch (order dispatched)
    OUT_FOR_DELIVERY = "out_for_delivery"  # driver on the way (order out for delivery; location shared)
    DELIVERED = "delivered"
    FAILED = "failed"                      # attempt failed; order on hold until the branch resolves it
    RELEASED = "released"                  # unassigned / reassigned before pickup, or the order was cancelled


LIVE_DELIVERY = ("ASSIGNED", "PICKED_UP", "OUT_FOR_DELIVERY")   # stored enum names


class CodStatus(StrEnum):
    NOT_APPLICABLE = "not_applicable"      # prepaid / already paid
    DUE = "due"                            # cash to collect at the door (the order total)
    COLLECTED = "collected"                # collected by the driver: cash in the driver's custody
    SETTLED = "settled"                    # handed over at the branch; recorded as the order payment by staff


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class CustomerDelivery(TimestampMixin, Base):
    __tablename__ = "customer_deliveries"
    __table_args__ = (
        Index("uq_customer_delivery_order_live", "order_id", unique=True,
              postgresql_where=text("status IN ('ASSIGNED', 'PICKED_UP', 'OUT_FOR_DELIVERY')")),
        Index("ix_customer_deliveries_driver_status", "driver_user_id", "status"),
        Index("ix_customer_deliveries_org_location_status", "org_id", "location_id", "status"),
        CheckConstraint("cod_amount IS NULL OR cod_amount >= 0", name="ck_customer_delivery_cod_nonneg"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))             # the branch handing over
    driver_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[CustomerDeliveryStatus] = mapped_column(_enum(CustomerDeliveryStatus, 20), default=CustomerDeliveryStatus.ASSIGNED)
    assigned_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    out_for_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(String(40))
    failure_note: Mapped[str | None] = mapped_column(String(1000))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_reason: Mapped[str | None] = mapped_column(String(300))
    # proof of delivery
    recipient_name: Mapped[str | None] = mapped_column(String(120))
    recipient_relation: Mapped[str | None] = mapped_column(String(60))
    pod_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    pod_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    pod_notes: Mapped[str | None] = mapped_column(String(1000))
    photo_key: Mapped[str | None] = mapped_column(String(200))
    photo_type: Mapped[str | None] = mapped_column(String(40))
    signature_key: Mapped[str | None] = mapped_column(String(200))
    signature_type: Mapped[str | None] = mapped_column(String(40))
    # cash on delivery
    cod_status: Mapped[CodStatus] = mapped_column(_enum(CodStatus, 20), default=CodStatus.NOT_APPLICABLE)
    cod_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    cod_collected_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    cod_collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cod_settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cod_settled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cod_reference: Mapped[str | None] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=0)


class CustomerDeliveryEvent(Base):
    """Append-only history of every assignment and driver action (DB trigger). Also holds the Idempotency-Keys of
    driver and staff requests, so an offline replay returns the first result instead of acting twice."""
    __tablename__ = "customer_delivery_events"
    __table_args__ = (
        Index("uq_customer_delivery_event_idem", "org_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    delivery_id: Mapped[int] = mapped_column(ForeignKey("customer_deliveries.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DriverLocationEvent(Base):
    """Driver position while at least one of their customer deliveries is out for delivery (never otherwise).
    Purged with the trip GPS history (GPS_RETENTION_DAYS)."""
    __tablename__ = "driver_location_events"
    __table_args__ = (
        UniqueConstraint("driver_user_id", "event_id", name="uq_driver_location_event"),
        Index("ix_driver_location_events_driver_recorded", "driver_user_id", "recorded_at"),
        CheckConstraint("lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180", name="ck_driver_location_coords"),
    )
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    driver_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    lng: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    accuracy_m: Mapped[Decimal | None] = mapped_column(Numeric(8, 1))
    speed_kmh: Mapped[Decimal | None] = mapped_column(Numeric(6, 1))
    heading_deg: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    event_id: Mapped[str] = mapped_column(String(100))


class FailedReturnStatus(StrEnum):
    AWAITING_DRIVER = "awaiting_driver"    # branch chose a final return; the driver still holds the goods
    AT_BRANCH = "at_branch"                # the assigned driver handed the goods back at the originating branch
    REFUND_PENDING = "refund_pending"      # inspected (stock restored, order cancelled); a recorded payment awaits its refund
    REFUNDED = "refunded"
    CLOSED = "closed"                      # inspected and nothing to refund (e.g. cash on delivery never collected)


OPEN_FAILED_RETURN = ("AWAITING_DRIVER", "AT_BRANCH")   # stored enum names


class FailedDeliveryReturn(TimestampMixin, Base):
    """Final return of an undeliverable home-delivery order to its branch, after a failed attempt. Sellable units go
    back to stock exactly once at inspection; damaged and missing units are recorded and never restocked."""
    __tablename__ = "failed_delivery_returns"
    __table_args__ = (
        UniqueConstraint("delivery_id", name="uq_failed_return_delivery"),
        Index("uq_failed_return_order_open", "order_id", unique=True, postgresql_where=text("status IN ('AWAITING_DRIVER', 'AT_BRANCH')")),
        Index("ix_failed_returns_org_location_status", "org_id", "location_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    delivery_id: Mapped[int] = mapped_column(ForeignKey("customer_deliveries.id"))          # the failed attempt
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))                    # originating branch
    driver_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))                     # the driver holding the goods
    status: Mapped[FailedReturnStatus] = mapped_column(_enum(FailedReturnStatus, 20), default=FailedReturnStatus.AWAITING_DRIVER)
    decided_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decision_note: Mapped[str] = mapped_column(String(500))
    driver_returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inspected_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    inspected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inspection_note: Mapped[str | None] = mapped_column(String(1000))
    refund_method: Mapped[str | None] = mapped_column(String(20))                # online_provider | cash_offline
    refund_amount_minor: Mapped[int | None] = mapped_column(BigInteger().with_variant(Integer, "sqlite"))
    refund_request_id: Mapped[int | None] = mapped_column(ForeignKey("refund_requests.id"))
    offline_refund_reference: Mapped[str | None] = mapped_column(String(100))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=0)


class FailedDeliveryReturnLine(Base):
    __tablename__ = "failed_delivery_return_lines"
    __table_args__ = (
        UniqueConstraint("return_id", "order_item_id", name="uq_failed_return_line"),
        CheckConstraint("sellable_quantity >= 0 AND damaged_quantity >= 0 AND missing_quantity >= 0", name="ck_failed_return_line_nonneg"),
        CheckConstraint("restocked_quantity >= 0 AND restocked_quantity <= sellable_quantity", name="ck_failed_return_line_restock"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    return_id: Mapped[int] = mapped_column(ForeignKey("failed_delivery_returns.id", ondelete="CASCADE"), index=True)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("order_items.id"))
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    sku_code: Mapped[str] = mapped_column(String(100))
    product_name: Mapped[str] = mapped_column(String(300))
    expected_quantity: Mapped[int] = mapped_column(Integer)                    # units that left the branch with the driver
    sellable_quantity: Mapped[int] = mapped_column(Integer, default=0)
    damaged_quantity: Mapped[int] = mapped_column(Integer, default=0)
    missing_quantity: Mapped[int] = mapped_column(Integer, default=0)
    restocked_quantity: Mapped[int] = mapped_column(Integer, default=0)        # = sellable, set when the ledger movement is written
