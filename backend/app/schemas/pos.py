"""Store POS request / response models (services.pos). Money is Decimal (JSON strings), never floats."""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.models import ApprovalKind, TenderMethod

Money = Field(ge=0, max_digits=12, decimal_places=2)


class PosSettingsIn(BaseModel):
    enabled: bool
    prices_include_tax: bool
    currency: str = Field("INR", min_length=3, max_length=3)
    max_cashier_discount_pct: Decimal = Field(Decimal(0), ge=0, le=100, max_digits=5, decimal_places=2)
    cash_variance_tolerance: Decimal = Field(Decimal(0), ge=0, max_digits=12, decimal_places=2)
    receipt_header: str | None = Field(None, max_length=300)
    receipt_footer: str | None = Field(None, max_length=300)
    offline_enabled: bool = False
    offline_max_sale_total: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    offline_pack_hours: int = Field(12, ge=1, le=72)


class PosSettingsOut(PosSettingsIn):
    location_id: int
    updated_at: datetime


class RegisterIn(BaseModel):
    location_id: int
    code: str = Field(min_length=2, max_length=20, pattern=r"^[A-Za-z0-9-]+$")
    name: str = Field(min_length=2, max_length=100)


class RegisterPatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=100)
    is_active: bool | None = None


class RegisterOut(BaseModel):
    id: int
    location_id: int
    code: str
    name: str
    is_active: bool
    offline_enrolled: bool
    offline_receipt_prefix: str | None
    open_session_id: int | None
    open_session_cashier: str | None


class SessionOpenIn(BaseModel):
    register_id: int
    opening_float: Decimal = Money


class SessionCloseIn(BaseModel):
    counted_cash: Decimal = Money
    note: str | None = Field(None, max_length=500)


class PosReviewIn(BaseModel):
    note: str = Field(min_length=3, max_length=500)


class CashMovementIn(BaseModel):
    kind: Literal["paid_in", "paid_out"]
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=3, max_length=300)
    approval_code: str | None = Field(None, max_length=20)


class SessionOut(BaseModel):
    id: int
    location_id: int
    register_id: int
    register_code: str
    cashier_id: int
    cashier_name: str
    status: str
    currency: str
    opening_float: Decimal
    opened_at: datetime
    closed_at: datetime | None
    counted_cash: Decimal | None
    expected_cash: Decimal | None      # shown only after the blind count
    variance: Decimal | None
    close_note: str | None
    reviewed_by: int | None
    reviewed_at: datetime | None
    review_note: str | None
    totals: dict | None = None         # sales / refunds / by-method summary (supervisors, or after close)


class ApprovalIn(BaseModel):
    session_id: int
    kind: ApprovalKind
    max_discount_pct: Decimal | None = Field(None, gt=0, le=100, max_digits=5, decimal_places=2)
    max_amount: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=3, max_length=300)


class ApprovalOut(BaseModel):
    id: int
    kind: str
    code: str
    expires_at: datetime
    max_discount_pct: Decimal | None
    max_amount: Decimal | None


class LookupOut(BaseModel):
    sku_id: int
    sku_code: str
    barcode: str | None
    product_name: str
    attributes: dict
    unit_price: Decimal
    tax_rate_pct: Decimal
    available: int
    exact: bool


class PosCustomerOut(BaseModel):
    id: int
    full_name: str
    email_masked: str | None
    phone_masked: str | None


class LineIn(BaseModel):
    sku_id: int
    quantity: int = Field(ge=1, le=1000)
    discount_pct: Decimal | None = Field(None, gt=0, le=100, max_digits=5, decimal_places=2)
    discount_amount: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    override_unit_price: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    discount_reason: str | None = Field(None, max_length=200)


class QuoteIn(BaseModel):
    session_id: int
    lines: list[LineIn] = Field(min_length=1, max_length=200)
    reservation_reference: str | None = Field(None, max_length=30)    # mobile store: collect a customer's reservation


class PricedLineOut(BaseModel):
    sku_id: int
    sku_code: str
    barcode: str | None
    product_name: str
    quantity: int
    catalog_unit_price: Decimal
    unit_price: Decimal
    tax_rate_pct: Decimal
    line_subtotal: Decimal
    line_discount: Decimal
    line_tax: Decimal
    line_total: Decimal
    discount_pct: Decimal
    discount_reason: str | None
    available: int


class QuoteOut(BaseModel):
    lines: list[PricedLineOut]
    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    grand_total: Decimal
    currency: str
    prices_include_tax: bool
    issues: list[dict]
    max_discount_pct: Decimal
    cashier_discount_limit_pct: Decimal
    approval_required: bool


class TenderIn(BaseModel):
    method: TenderMethod
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    tendered: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    reference: str | None = Field(None, max_length=100)


class SaleIn(QuoteIn):
    tenders: list[TenderIn] = Field(default_factory=list, max_length=5)
    customer_id: int | None = None
    guest_name: str | None = Field(None, max_length=120)
    guest_phone: str | None = Field(None, max_length=30)
    approval_code: str | None = Field(None, max_length=20)
    expected_grand_total: Decimal | None = Field(None, ge=0, max_digits=14, decimal_places=2)


class PaymentOut(BaseModel):
    id: int
    method: str
    direction: str
    amount: Decimal
    tendered: Decimal | None
    change: Decimal | None
    reference: str | None
    status: str
    statement_reference: str | None
    matched_at: datetime | None
    created_at: datetime


class SaleLineOut(BaseModel):
    id: int
    sku_id: int
    sku_code: str
    barcode: str | None
    product_name: str
    quantity: int
    catalog_unit_price: Decimal
    unit_price: Decimal
    tax_rate_pct: Decimal
    line_subtotal: Decimal
    line_discount: Decimal
    line_tax: Decimal
    line_total: Decimal
    discount_reason: str | None
    returned_quantity: int
    stock_deducted: bool


class SaleOut(BaseModel):
    id: int
    number: str
    location_id: int
    register_id: int
    register_code: str
    session_id: int
    cashier_id: int
    cashier_name: str
    source: str
    status: str
    customer_id: int | None
    customer_name: str | None
    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    grand_total: Decimal
    change_given: Decimal
    currency: str
    prices_include_tax: bool
    discount_approved_by: int | None
    reprint_count: int
    sold_at: datetime
    synced_at: datetime | None
    lines: list[SaleLineOut]
    payments: list[PaymentOut]
    replayed: bool = False


class PosReceiptOut(BaseModel):
    number: str
    sold_at: datetime
    source: str
    copy_number: int
    seller: dict | None
    branch: dict
    register_code: str
    cashier: str | None
    customer: str | None
    header: str | None
    footer: str | None
    currency: str
    prices_include_tax: bool
    lines: list[dict]
    subtotal: Decimal
    discount_total: Decimal
    tax_total: Decimal
    grand_total: Decimal
    tax_breakdown: list[dict]
    tenders: list[dict]
    change_given: Decimal


class PosReturnableLineOut(BaseModel):
    sale_line_id: int
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int
    returned_quantity: int
    returnable_quantity: int
    eligible: bool
    reason: str | None
    deadline: datetime | None
    unit_refund: Decimal


class PosReturnLookupOut(BaseModel):
    sale: SaleOut
    lines: list[PosReturnableLineOut]
    refundable_by_method: dict[str, Decimal]


class PosReturnLineIn(BaseModel):
    sale_line_id: int
    quantity: int = Field(ge=1, le=1000)
    condition: Literal["sellable", "damaged"]


class PosRefundIn(BaseModel):
    method: TenderMethod
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reference: str | None = Field(None, max_length=100)


class PosReturnIn(BaseModel):
    session_id: int
    sale_id: int
    reason: Literal["damaged", "defective", "wrong_item", "not_as_described", "changed_mind", "other"]
    note: str | None = Field(None, max_length=500)
    lines: list[PosReturnLineIn] = Field(min_length=1, max_length=200)
    refunds: list[PosRefundIn] = Field(default_factory=list, max_length=5)
    approval_code: str | None = Field(None, max_length=20)


class PosReturnLineOut(BaseModel):
    id: int
    sale_line_id: int
    sku_code: str
    product_name: str
    quantity: int
    condition: str
    refund_amount: Decimal
    restocked_quantity: int


class PosReturnOut(BaseModel):
    id: int
    number: str
    sale_id: int
    sale_number: str
    location_id: int
    register_id: int
    session_id: int
    reason: str
    note: str | None
    refund_total: Decimal
    currency: str
    created_by: int
    created_by_name: str
    approved_by: int
    approved_by_name: str
    created_at: datetime
    lines: list[PosReturnLineOut]
    payments: list[PaymentOut]
    replayed: bool = False


class MatchIn(BaseModel):
    statement_reference: str = Field(min_length=3, max_length=100)


class TenderRowOut(PaymentOut):
    currency: str
    location_id: int
    session_id: int
    sale_id: int | None
    return_id: int | None
    document_number: str | None


class AllocationItemIn(BaseModel):
    sku_id: int
    quantity: int = Field(ge=1, le=10000)


class AllocateIn(BaseModel):
    items: list[AllocationItemIn] = Field(min_length=1, max_length=200)


class OfflineStatusOut(BaseModel):
    register_id: int
    enrolled: bool
    enrollment_id: str | None
    receipt_prefix: str | None
    enrolled_at: datetime | None
    last_synced_seq: int
    synced_sales: int
    open_conflicts: int
    allocations: list[dict]


class OfflinePackItem(BaseModel):
    sku_id: int
    sku_code: str
    barcode: str | None
    product_name: str
    unit_price: Decimal
    tax_rate_pct: Decimal
    allocated: int


class OfflinePackOut(BaseModel):
    register_id: int
    register_code: str
    enrollment_id: str
    receipt_prefix: str
    last_synced_seq: int
    session_id: int
    currency: str
    prices_include_tax: bool
    max_sale_total: Decimal | None
    generated_at: datetime
    valid_until: datetime
    items: list[OfflinePackItem]


class OfflineLineIn(BaseModel):
    sku_id: int
    quantity: int = Field(ge=1, le=1000)
    unit_price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    tax_rate_pct: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)


class OfflineTenderIn(BaseModel):
    method: TenderMethod
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    tendered: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)


class OfflineSaleIn(BaseModel):
    client_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    enrollment_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    seq: int = Field(ge=1, le=10_000_000)
    number: str = Field(max_length=60)
    session_id: int
    sold_at: datetime
    guest_name: str | None = Field(None, max_length=120)
    lines: list[OfflineLineIn] = Field(min_length=1, max_length=200)
    tenders: list[OfflineTenderIn] = Field(min_length=1, max_length=5)
    grand_total: Decimal = Field(ge=0, max_digits=14, decimal_places=2)


class SyncIn(BaseModel):
    sales: list[OfflineSaleIn] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_clients(self):
        ids = [s.client_id for s in self.sales]
        if len(set(ids)) != len(ids):
            raise ValueError("Each offline sale must be sent once per batch")
        return self


class SyncResultOut(BaseModel):
    client_id: str
    status: Literal["recorded", "duplicate", "rejected"]
    sale_id: int | None
    number: str | None
    conflicts: list[str]
    reason: str | None = None


class ConflictOut(BaseModel):
    id: int
    location_id: int
    register_id: int
    register_code: str
    sale_id: int | None
    sale_number: str | None
    offline_client_id: str | None
    kind: str
    details: dict
    created_at: datetime
    resolved_at: datetime | None
    resolution: str | None


class ResolveConflictIn(BaseModel):
    resolution: str = Field(min_length=3, max_length=500)
    retry_stock: bool = False


class PosEventOut(BaseModel):
    id: int
    event: str
    actor_user_id: int | None
    actor_name: str | None
    register_id: int | None
    session_id: int | None
    sale_id: int | None
    return_id: int | None
    details: dict
    created_at: datetime


class SummaryOut(BaseModel):
    start: datetime
    end: datetime
    sales_count: int
    gross: Decimal
    discounts: Decimal
    tax: Decimal
    net_sales: Decimal
    returns_count: int
    refunds: Decimal
    net_after_refunds: Decimal
    payments: list[dict]
    by_register: list[dict]
    by_cashier: list[dict]
    top_products: list[dict]
    sessions: list[dict]
