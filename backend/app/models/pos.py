"""Store POS: walk-in billing at DealsMart branches (services.pos).

Shares the inventory ledger with online orders and transfers (POS_SALE / RETURN_RESTOCK / RESERVE / RELEASE movements
with reference_type "pos_sale" / "pos_return" / "pos_offline_allocation"), so a branch's `available = on_hand - reserved`
is one number for the shop, transfers and the till. Money is Decimal(14, 2), like orders and invoices.

UPI and card tenders are recorded by the cashier from the terminal / UPI app (reference required) and stay UNVERIFIED
until finance matches them to an acquirer or bank statement: no provider confirmation is ever invented.
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


def _enum(e, length=20):
    return Enum(e, native_enum=False, length=length)


class PosSessionStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"            # counted by the cashier; variance outside tolerance waits for a supervisor review
    RECONCILED = "reconciled"    # within tolerance, or reviewed by a supervisor


class TenderMethod(StrEnum):
    CASH = "cash"
    UPI = "upi"
    CARD = "card"


class TenderStatus(StrEnum):
    RECEIVED = "received"        # cash counted into / paid out of the drawer
    UNVERIFIED = "unverified"    # UPI / card recorded from the terminal; not confirmed by any provider or statement
    MATCHED = "matched"          # matched by finance to an acquirer / bank statement line (reference kept)


class SaleSource(StrEnum):
    ONLINE = "online"            # billed while connected
    OFFLINE = "offline"          # billed offline on an enrolled register and synchronized later


class SaleStatus(StrEnum):
    COMPLETED = "completed"
    PARTIALLY_RETURNED = "partially_returned"
    RETURNED = "returned"


class ApprovalKind(StrEnum):
    DISCOUNT = "discount"        # line discounts / price overrides above the cashier limit
    RETURN = "return"            # a store return and its refund
    PAID_OUT = "paid_out"        # cash taken out of the drawer


class ConflictKind(StrEnum):
    PRICE_MISMATCH = "price_mismatch"          # offline price differs from the catalog price at sync
    OVER_ALLOCATION = "over_allocation"        # more units sold offline than allocated (covered by free stock)
    INSUFFICIENT_STOCK = "insufficient_stock"  # sold offline, but the ledger cannot take the units: stock pending
    SESSION_CLOSED = "session_closed"          # synchronized after its session was closed
    ENROLLMENT_REVOKED = "enrollment_revoked"  # synchronized after the register's offline enrollment was revoked
    REJECTED = "rejected"                      # not recorded (invalid totals, non-cash tender, unknown items): payload kept
    SEQUENCE_GAP = "sequence_gap"              # offline receipt numbers missing between synchronized ones


class PosSettings(TimestampMixin, Base):
    """Store POS configuration per branch. A branch without enabled settings cannot bill (no invented tax policy)."""
    __tablename__ = "pos_settings"
    __table_args__ = (
        UniqueConstraint("location_id", name="uq_pos_settings_location"),
        CheckConstraint("max_cashier_discount_pct >= 0 AND max_cashier_discount_pct <= 100", name="ck_pos_discount_pct"),
        CheckConstraint("cash_variance_tolerance >= 0", name="ck_pos_variance_tol"),
        CheckConstraint("offline_max_sale_total IS NULL OR offline_max_sale_total > 0", name="ck_pos_offline_max"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    prices_include_tax: Mapped[bool] = mapped_column(Boolean)                 # explicit, no default
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    max_cashier_discount_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal(0))
    cash_variance_tolerance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal(0))
    receipt_header: Mapped[str | None] = mapped_column(String(300))
    receipt_footer: Mapped[str | None] = mapped_column(String(300))
    offline_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    offline_max_sale_total: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    offline_pack_hours: Mapped[int] = mapped_column(Integer, default=12)     # how long an offline price / stock pack is valid
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))


class PosRegister(TimestampMixin, Base):
    """A till (tablet / counter) at a branch. Offline billing needs an explicit enrollment by pos:manage."""
    __tablename__ = "pos_registers"
    __table_args__ = (UniqueConstraint("org_id", "code", name="uq_pos_register_code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    offline_enrollment_id: Mapped[str | None] = mapped_column(String(36))   # current enrollment (uuid); null = not enrolled
    offline_receipt_prefix: Mapped[str | None] = mapped_column(String(40))
    offline_enrolled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    offline_enrolled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    offline_last_seq: Mapped[int] = mapped_column(Integer, default=0)       # highest synchronized sequence of the enrollment


class PosSession(Base):
    """A cashier's shift on one register: opening float, sales, cash movements, blind count, reconciliation."""
    __tablename__ = "pos_sessions"
    __table_args__ = (
        Index("uq_pos_session_register_open", "register_id", unique=True, postgresql_where=text("status = 'OPEN'")),
        Index("uq_pos_session_cashier_open", "cashier_id", unique=True, postgresql_where=text("status = 'OPEN'")),
        Index("ix_pos_sessions_org_location", "org_id", "location_id", "opened_at"),
        CheckConstraint("opening_float >= 0", name="ck_pos_session_float"),
        CheckConstraint("counted_cash IS NULL OR counted_cash >= 0", name="ck_pos_session_counted"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    register_id: Mapped[int] = mapped_column(ForeignKey("pos_registers.id"), index=True)
    cashier_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[PosSessionStatus] = mapped_column(_enum(PosSessionStatus), default=PosSessionStatus.OPEN)
    currency: Mapped[str] = mapped_column(String(3))
    opening_float: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    counted_cash: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    expected_cash: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    variance: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))        # counted - expected
    close_note: Mapped[str | None] = mapped_column(String(500))
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer, default=0)


class PosApproval(Base):
    """Single-use supervisor approval for one session (discount above the cashier limit, return / refund, paid-out).
    Only a hash of the short code is stored; it expires after a few minutes."""
    __tablename__ = "pos_approvals"
    __table_args__ = (
        UniqueConstraint("session_id", "code_hash", name="uq_pos_approval_code"),
        CheckConstraint("max_discount_pct IS NULL OR (max_discount_pct > 0 AND max_discount_pct <= 100)", name="ck_pos_approval_pct"),
        CheckConstraint("max_amount IS NULL OR max_amount > 0", name="ck_pos_approval_amount"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    session_id: Mapped[int] = mapped_column(ForeignKey("pos_sessions.id"), index=True)
    kind: Mapped[ApprovalKind] = mapped_column(_enum(ApprovalKind))
    max_discount_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    max_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    reason: Mapped[str] = mapped_column(String(300))
    code_hash: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    used_for: Mapped[str | None] = mapped_column(String(60))                # "sale:12" / "return:3" / "cash:7"


class PosSale(Base):
    """A completed walk-in sale. Immutable once written (corrections are store returns); the receipt is rebuilt from it."""
    __tablename__ = "pos_sales"
    __table_args__ = (
        UniqueConstraint("org_id", "number", name="uq_pos_sale_number"),
        UniqueConstraint("org_id", "idempotency_key", name="uq_pos_sale_idempotency"),
        UniqueConstraint("register_id", "offline_client_id", name="uq_pos_sale_offline_client"),
        Index("ix_pos_sales_org_location_sold", "org_id", "location_id", "sold_at"),
        CheckConstraint("subtotal >= 0 AND discount_total >= 0 AND tax_total >= 0 AND grand_total >= 0", name="ck_pos_sale_amounts"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    register_id: Mapped[int] = mapped_column(ForeignKey("pos_registers.id"), index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("pos_sessions.id"), index=True)
    cashier_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    number: Mapped[str] = mapped_column(String(60))
    source: Mapped[SaleSource] = mapped_column(_enum(SaleSource), default=SaleSource.ONLINE)
    status: Mapped[SaleStatus] = mapped_column(_enum(SaleStatus, 30), default=SaleStatus.COMPLETED)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), index=True)   # registered customer, if chosen
    guest_name: Mapped[str | None] = mapped_column(String(120))
    guest_phone: Mapped[str | None] = mapped_column(String(30))
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2))           # catalog price x quantity
    discount_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))     # discounts and price overrides
    tax_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    grand_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    change_given: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal(0))
    currency: Mapped[str] = mapped_column(String(3))
    prices_include_tax: Mapped[bool] = mapped_column(Boolean)
    approval_id: Mapped[int | None] = mapped_column(ForeignKey("pos_approvals.id"))
    discount_approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    offline_client_id: Mapped[str | None] = mapped_column(String(36))
    offline_seq: Mapped[int | None] = mapped_column(Integer)
    offline_enrollment_id: Mapped[str | None] = mapped_column(String(36))
    reprint_count: Mapped[int] = mapped_column(Integer, default=0)
    sold_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=0)
    lines: Mapped[list["PosSaleLine"]] = relationship(order_by="PosSaleLine.id", cascade="all, delete-orphan")


class PosSaleLine(Base):
    __tablename__ = "pos_sale_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0 AND returned_quantity >= 0 AND returned_quantity <= quantity", name="ck_pos_line_qty"),
        CheckConstraint("line_discount >= 0 AND line_total >= 0", name="ck_pos_line_amounts"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    sale_id: Mapped[int] = mapped_column(ForeignKey("pos_sales.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    sku_code: Mapped[str] = mapped_column(String(100))
    barcode: Mapped[str | None] = mapped_column(String(100))
    product_name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(Integer)
    catalog_unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))  # price list at the time of sale
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))          # charged (differs only for an approved override)
    tax_rate_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    line_subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2))       # catalog_unit_price x quantity
    line_discount: Mapped[Decimal] = mapped_column(Numeric(14, 2))       # override reduction + discount
    line_tax: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    discount_reason: Mapped[str | None] = mapped_column(String(200))
    returned_quantity: Mapped[int] = mapped_column(Integer, default=0)
    stock_deducted: Mapped[bool] = mapped_column(Boolean, default=True)  # false only for an offline sale awaiting stock


class PosReturn(Base):
    """A receipt-based store return: per-line quantities and condition, refund split by the original tenders."""
    __tablename__ = "pos_returns"
    __table_args__ = (
        UniqueConstraint("org_id", "number", name="uq_pos_return_number"),
        UniqueConstraint("org_id", "idempotency_key", name="uq_pos_return_idempotency"),
        CheckConstraint("refund_total >= 0", name="ck_pos_return_total"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    register_id: Mapped[int] = mapped_column(ForeignKey("pos_registers.id"))
    session_id: Mapped[int] = mapped_column(ForeignKey("pos_sessions.id"), index=True)
    sale_id: Mapped[int] = mapped_column(ForeignKey("pos_sales.id"), index=True)
    number: Mapped[str] = mapped_column(String(60))
    reason: Mapped[str] = mapped_column(String(30))       # damaged | defective | wrong_item | not_as_described | changed_mind | other
    note: Mapped[str | None] = mapped_column(String(500))
    refund_total: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approval_id: Mapped[int | None] = mapped_column(ForeignKey("pos_approvals.id"))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["PosReturnLine"]] = relationship(order_by="PosReturnLine.id", cascade="all, delete-orphan")


class PosReturnLine(Base):
    __tablename__ = "pos_return_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0 AND restocked_quantity >= 0 AND restocked_quantity <= quantity", name="ck_pos_return_line_qty"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    return_id: Mapped[int] = mapped_column(ForeignKey("pos_returns.id", ondelete="CASCADE"), index=True)
    sale_line_id: Mapped[int] = mapped_column(ForeignKey("pos_sale_lines.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    sku_code: Mapped[str] = mapped_column(String(100))
    product_name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(Integer)
    condition: Mapped[str] = mapped_column(String(20))    # sellable (restocked) | damaged (recorded, never restocked)
    refund_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    restocked_quantity: Mapped[int] = mapped_column(Integer, default=0)


class PosPayment(Base):
    """Money in (sale tenders) or out (return refunds) of a session, by method. Drives drawer and tender reconciliation."""
    __tablename__ = "pos_payments"
    __table_args__ = (
        Index("ix_pos_payments_org_status", "org_id", "status", "method"),
        CheckConstraint("amount > 0", name="ck_pos_payment_amount"),
        CheckConstraint("direction IN ('in', 'out')", name="ck_pos_payment_direction"),
        CheckConstraint("(sale_id IS NOT NULL) <> (return_id IS NOT NULL)", name="ck_pos_payment_owner"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    session_id: Mapped[int] = mapped_column(ForeignKey("pos_sessions.id"), index=True)
    sale_id: Mapped[int | None] = mapped_column(ForeignKey("pos_sales.id"), index=True)
    return_id: Mapped[int | None] = mapped_column(ForeignKey("pos_returns.id"), index=True)
    direction: Mapped[str] = mapped_column(String(3))
    method: Mapped[TenderMethod] = mapped_column(_enum(TenderMethod))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))             # applied to the sale / refund (cash: net of change)
    tendered: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))    # cash handed over by the customer
    change: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    reference: Mapped[str | None] = mapped_column(String(100))          # UPI transaction id / card approval code (no card data)
    status: Mapped[TenderStatus] = mapped_column(_enum(TenderStatus))
    statement_reference: Mapped[str | None] = mapped_column(String(100))
    matched_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PosCashMovement(Base):
    """Paid-in / paid-out of the drawer outside sales (petty cash, bank drop). Paid-outs need a supervisor."""
    __tablename__ = "pos_cash_movements"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_pos_cash_amount"),
                      CheckConstraint("kind IN ('paid_in', 'paid_out')", name="ck_pos_cash_kind"))
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    session_id: Mapped[int] = mapped_column(ForeignKey("pos_sessions.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    reason: Mapped[str] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PosEvent(Base):
    """Append-only POS financial audit trail (DB trigger): sessions, sales, approvals, reprints, returns, cash, sync."""
    __tablename__ = "pos_events"
    __table_args__ = (Index("ix_pos_events_org_created", "org_id", "created_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    register_id: Mapped[int | None] = mapped_column(ForeignKey("pos_registers.id"))
    session_id: Mapped[int | None] = mapped_column(ForeignKey("pos_sessions.id"), index=True)
    sale_id: Mapped[int | None] = mapped_column(ForeignKey("pos_sales.id"), index=True)
    return_id: Mapped[int | None] = mapped_column(ForeignKey("pos_returns.id"))
    event: Mapped[str] = mapped_column(String(50))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PosOfflineAllocation(Base):
    """Units reserved for one enrolled register to sell while offline (RESERVE movements). Offline sales consume them at
    synchronization; whatever is left is released (RELEASE). Bounded: the register can never oversell its allocation."""
    __tablename__ = "pos_offline_allocations"
    __table_args__ = (
        UniqueConstraint("register_id", "sku_id", name="uq_pos_allocation"),
        CheckConstraint("held >= 0", name="ck_pos_allocation_held"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    register_id: Mapped[int] = mapped_column(ForeignKey("pos_registers.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    held: Mapped[int] = mapped_column(Integer, default=0)               # units currently reserved for the register
    seq: Mapped[int] = mapped_column(Integer, default=0)                # allocation change counter (ledger keys)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PosSyncConflict(Base):
    """Something an offline synchronization could not apply silently. Stays open until a supervisor resolves it."""
    __tablename__ = "pos_sync_conflicts"
    __table_args__ = (
        UniqueConstraint("register_id", "dedup_key", name="uq_pos_conflict"),
        Index("ix_pos_conflicts_open", "org_id", "resolved_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    register_id: Mapped[int] = mapped_column(ForeignKey("pos_registers.id"))
    sale_id: Mapped[int | None] = mapped_column(ForeignKey("pos_sales.id"))
    offline_client_id: Mapped[str | None] = mapped_column(String(36))
    kind: Mapped[ConflictKind] = mapped_column(_enum(ConflictKind, 30))
    dedup_key: Mapped[str] = mapped_column(String(120))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolution: Mapped[str | None] = mapped_column(String(500))
