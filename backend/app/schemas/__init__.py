from datetime import datetime
from decimal import Decimal

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from app.core.permissions import Role
from app.models import (
    AdjustmentStatus, CapacityUnit, LocationType, MovementType, ProductStatus,
)


def _bcrypt_limit(v: str) -> str:
    if len(v.encode()) > 72:
        raise ValueError("Password is too long (at most 72 bytes; fewer characters if they are non-ASCII)")
    return v


# New passwords: 10-128 characters as before, and at most 72 bytes (the bcrypt limit; longer input used to fail with a 500)
NewPassword = Annotated[str, Field(min_length=10, max_length=128), AfterValidator(_bcrypt_limit)]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- auth / users ---
class LoginIn(BaseModel):
    org_code: str = Field(max_length=50)
    email: EmailStr
    password: str = Field(max_length=256)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class MfaChallengeOut(BaseModel):
    """Password accepted; the account has two-factor authentication. POST /auth/login/mfa with this token and a code."""
    mfa_required: bool = True
    mfa_token: str
    methods: list[str] = ["totp", "recovery_code"]
    expires_in: int


_Code = Annotated[str, Field(min_length=6, max_length=12, pattern=r"^[0-9 ]+$")]
_RecoveryCode = Annotated[str, Field(min_length=10, max_length=20, pattern=r"^[A-Za-z0-9 -]+$")]


class MfaLoginIn(BaseModel):
    mfa_token: str = Field(max_length=2000)
    code: _Code | None = None
    recovery_code: _RecoveryCode | None = None


class MfaPasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class MfaCodeIn(BaseModel):
    code: _Code


class MfaFactorIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    code: _Code | None = None
    recovery_code: _RecoveryCode | None = None


class MfaResetIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class UserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    phone: str | None = None
    password: NewPassword
    role: Role
    region_ids: list[int] = []
    location_ids: list[int] = []


class UserUpdate(BaseModel):
    full_name: str | None = Field(None, min_length=1, max_length=200)
    phone: str | None = Field(None, max_length=30)
    is_active: bool | None = None


class UserRoleIn(BaseModel):
    """Role change; the new role's assignments are sent together because the rules depend on the role."""
    role: Role
    region_ids: list[int] = []
    location_ids: list[int] = []
    reason: str | None = Field(None, max_length=500)


class UserAssignmentsIn(BaseModel):
    region_ids: list[int] = []
    location_ids: list[int] = []
    reason: str | None = Field(None, max_length=500)


class UserOut(ORM):
    id: int
    email: str
    full_name: str
    phone: str | None
    role: Role
    is_active: bool
    region_ids: list[int]
    location_ids: list[int]
    created_at: datetime | None = None
    updated_at: datetime | None = None


def user_out(u) -> UserOut:
    return UserOut(id=u.id, email=u.email, full_name=u.full_name, phone=u.phone, role=u.role,
                   is_active=u.is_active, region_ids=[r.id for r in u.regions],
                   location_ids=[loc.id for loc in u.locations], created_at=u.created_at, updated_at=u.updated_at)


# --- locations ---
class RegionCreate(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str
    country: str
    state: str | None = None


class RegionOut(ORM):
    id: int
    code: str
    name: str
    country: str
    state: str | None
    is_active: bool


class LocationCreate(BaseModel):
    region_id: int
    type: LocationType
    code: str = Field(min_length=1, max_length=50)
    name: str
    city: str
    address: str | None = None
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)
    capacity_unit: CapacityUnit | None = None
    capacity_total: Decimal | None = Field(None, gt=0)
    alert_threshold_pct: int = Field(80, ge=1, le=100)
    critical_threshold_pct: int = Field(90, ge=1, le=100)
    alert_hysteresis_pct: Decimal = Field(Decimal(2), ge=0, le=20, max_digits=5, decimal_places=2)


class LocationUpdate(BaseModel):
    name: str | None = None
    address: str | None = None
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)
    capacity_unit: CapacityUnit | None = None
    capacity_total: Decimal | None = Field(None, gt=0)
    alert_threshold_pct: int | None = Field(None, ge=1, le=100)
    critical_threshold_pct: int | None = Field(None, ge=1, le=100)
    alert_hysteresis_pct: Decimal | None = Field(None, ge=0, le=20, max_digits=5, decimal_places=2)
    is_active: bool | None = None


class LocationOut(ORM):
    id: int
    region_id: int
    type: LocationType
    code: str
    name: str
    city: str
    address: str | None
    latitude: float | None
    longitude: float | None
    capacity_unit: CapacityUnit | None
    capacity_total: Decimal | None
    alert_threshold_pct: int
    critical_threshold_pct: int
    alert_hysteresis_pct: Decimal
    is_active: bool


# --- catalog ---
class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=200)
    parent_id: int | None = None


class CategoryOut(ORM):
    id: int
    name: str
    slug: str
    parent_id: int | None
    is_active: bool = True
    sort_order: int = 0
    image_url: str | None = None


class CategoryUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    slug: str | None = Field(None, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=200)
    parent_id: int | None = None
    is_active: bool | None = None
    sort_order: int | None = Field(None, ge=0, le=100000)


class ImageUploadIn(BaseModel):
    """Base64 image (same transport as Phase 6B evidence uploads). Validated and re-encoded server-side."""
    data_base64: str = Field(min_length=8, max_length=11_000_000)
    alt_text: str | None = Field(None, max_length=200)


class ProductImageOut(ORM):
    id: int
    width: int
    height: int
    bytes: int
    alt_text: str | None
    sort_order: int
    is_primary: bool
    url: str
    thumb_url: str
    created_at: datetime


class ProductImageUpdate(BaseModel):
    is_primary: bool | None = None
    alt_text: str | None = Field(None, max_length=200)
    sort_order: int | None = Field(None, ge=0, le=1000)


class BulkImageUploadIn(BaseModel):
    file_name: str = Field(min_length=1, max_length=200)
    data_base64: str = Field(min_length=8)
    replace_existing: bool = False


class BulkImagePreviewItem(BaseModel):
    filename: str
    status: Literal["matched", "unmatched", "duplicate", "invalid"]
    product_id: int | None = None
    product_name: str | None = None
    sku_code: str | None = None
    file_bytes: int
    width: int | None = None
    height: int | None = None
    will_be_primary: bool = False
    message: str | None = None


class BulkImagePreviewOut(BaseModel):
    file_name: str
    total_files: int
    matched_files: int
    unmatched_files: int
    duplicate_files: int
    invalid_files: int
    items: list[BulkImagePreviewItem]


class BulkImageImportResultItem(BaseModel):
    filename: str
    product_id: int | None = None
    product_name: str | None = None
    image_id: int | None = None
    is_primary: bool = False
    status: Literal["imported", "skipped", "failed"]
    message: str | None = None


class BulkImageImportOut(BaseModel):
    file_name: str
    total_files: int
    imported_count: int
    skipped_count: int
    failed_count: int
    products_updated: int
    items: list[BulkImageImportResultItem]


class ProductUpdate(BaseModel):
    category_id: int | None = None
    name: str | None = Field(None, min_length=1, max_length=300)
    description: str | None = Field(None, max_length=5000)
    tax_rate_pct: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    track_batches: bool | None = None
    status: ProductStatus | None = None
    is_visible: bool | None = None


class SkuUpdate(BaseModel):
    barcode: str | None = Field(None, pattern=r"^[0-9A-Za-z-]{4,64}$")
    attributes: dict | None = None
    is_active: bool | None = None


class PriceChangeIn(BaseModel):
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    currency: str = Field(min_length=3, max_length=3)
    effective_from: datetime | None = None     # future = scheduled; omitted = now
    reason: str | None = Field(None, max_length=500)


class PriceChangeOut(ORM):
    id: int
    sku_id: int
    old_price: Decimal | None
    new_price: Decimal
    currency: str
    effective_from: datetime
    status: str
    reason: str | None
    source: str
    created_by: int
    created_at: datetime
    applied_at: datetime | None


class ImportUploadIn(BaseModel):
    file_name: str = Field(min_length=1, max_length=200)
    data_base64: str = Field(min_length=4, max_length=7_000_000)


class ImportConfirmIn(BaseModel):
    mode: Literal["create", "update", "upsert"]
    allow_overwrite: bool = False


class ImportOut(ORM):
    id: int
    file_name: str
    file_format: str
    mode: str | None
    status: str
    total_rows: int
    valid_rows: int
    error_rows: int
    errors: list
    result: dict
    created_by: int
    created_at: datetime
    confirmed_at: datetime | None
    finished_at: datetime | None
    preview: list = []


class SkuCreate(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    barcode: str | None = Field(None, max_length=100)
    attributes: dict = {}
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    storage_units_per_item: Decimal | None = Field(None, gt=0)
    weight_kg: Decimal | None = Field(None, gt=0)
    volume_m3: Decimal | None = Field(None, gt=0)
    units_per_pallet: int | None = Field(None, gt=0)


class SkuMeasurementsIn(BaseModel):
    """Correction of physical measurements; send null to mark a value unknown."""
    weight_kg: Decimal | None = Field(None, gt=0)
    volume_m3: Decimal | None = Field(None, gt=0)
    units_per_pallet: int | None = Field(None, gt=0)
    reason: str = Field(min_length=3, max_length=500)


class SkuOut(ORM):
    id: int
    product_id: int
    code: str
    barcode: str | None
    attributes: dict
    price: Decimal
    storage_units_per_item: Decimal | None
    weight_kg: Decimal | None
    volume_m3: Decimal | None
    units_per_pallet: int | None
    is_active: bool


class ProductCreate(BaseModel):
    category_id: int
    name: str = Field(min_length=1, max_length=300)
    description: str | None = None
    tax_rate_pct: Decimal = Field(Decimal(0), ge=0, le=100)
    track_batches: bool = False
    status: ProductStatus = ProductStatus.DRAFT
    skus: list[SkuCreate] = []


class ProductOut(ORM):
    id: int
    category_id: int
    name: str
    description: str | None
    tax_rate_pct: Decimal
    track_batches: bool
    status: ProductStatus
    is_visible: bool = True
    primary_image_url: str | None = None


# --- inventory ---
class StockQtyIn(BaseModel):
    location_id: int
    sku_id: int
    quantity: int = Field(gt=0)
    reference_type: str | None = Field(None, max_length=50)
    reference_id: str | None = Field(None, max_length=100)
    reason: str | None = Field(None, max_length=500)


class MovementOut(ORM):
    id: int
    location_id: int
    sku_id: int
    type: MovementType
    on_hand_delta: int
    reserved_delta: int
    on_hand_after: int
    reserved_after: int
    in_transit_delta: int
    in_transit_after: int
    reference_type: str | None
    reference_id: str | None
    reason: str | None
    actor_id: int | None  # null for customer-order / system movements (Phase 7A)
    created_at: datetime


class BalanceOut(ORM):
    location_id: int
    sku_id: int
    on_hand: int
    reserved: int
    in_transit: int
    available: int
    version: int


class AdjustmentCreate(BaseModel):
    location_id: int
    sku_id: int
    quantity_delta: int = Field(description="Non-zero; negative for write-offs")
    reason: str = Field(min_length=3, max_length=500)


class AdjustmentOut(ORM):
    id: int
    location_id: int
    sku_id: int
    quantity_delta: int
    reason: str
    status: AdjustmentStatus
    requested_by: int
    decided_by: int | None
    decided_at: datetime | None
    movement_id: int | None


class AuditOut(ORM):
    id: int
    actor_id: int | None
    action: str
    entity_type: str
    entity_id: str
    location_id: int | None
    data: dict
    created_at: datetime


# --- transfers / shipments ---
from app.models import CapacityStatus, ReceiptStatus, ShipmentStatus, TransferStatus  # noqa: E402


class TransferItemIn(BaseModel):
    sku_id: int
    quantity: int = Field(gt=0)


class TransferCreate(BaseModel):
    source_location_id: int
    destination_location_id: int
    items: list[TransferItemIn] = Field(min_length=1, max_length=500)
    notes: str | None = Field(None, max_length=1000)
    submit: bool = True


class SkuQty(BaseModel):
    sku_id: int
    quantity: int = Field(ge=0)


class TransferApprove(BaseModel):
    items: list[SkuQty] | None = Field(None, description="Override approved quantities; default = requested")
    capacity_override_reason: str | None = Field(None, min_length=5, max_length=1000)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)


class OptionalReasonIn(BaseModel):
    reason: str | None = Field(None, min_length=3, max_length=1000)


class DispatchIn(BaseModel):
    items: list[SkuQty] | None = Field(None, description="Dispatched quantities; default = approved")
    assigned_driver_id: int | None = None


class TransferItemOut(ORM):
    sku_id: int
    requested_quantity: int
    approved_quantity: int
    dispatched_quantity: int
    received_quantity: int
    damaged_quantity: int
    missing_quantity: int
    outstanding_quantity: int


class TransferOut(ORM):
    id: int
    source_location_id: int
    destination_location_id: int
    status: TransferStatus
    requested_by: int
    approved_by: int | None
    decided_by: int | None
    requested_at: datetime | None
    approved_at: datetime | None
    dispatched_at: datetime | None
    received_at: datetime | None
    reconciled_at: datetime | None
    cancelled_at: datetime | None
    notes: str | None
    decision_reason: str | None
    capacity_status: CapacityStatus
    capacity_unit: str | None
    capacity_required: Decimal | None
    capacity_override_reason: str | None
    items: list[TransferItemOut]


class ShipmentStatusIn(BaseModel):
    status: ShipmentStatus


class ShipmentOut(ORM):
    id: int
    transfer_id: int
    shipment_reference: str
    status: ShipmentStatus
    assigned_vehicle_id: int | None
    assigned_driver_id: int | None
    dispatched_by: int
    dispatched_at: datetime
    in_transit_at: datetime | None
    delivered_at: datetime | None


class ManifestLine(BaseModel):
    sku_id: int
    sku_code: str
    barcode: str | None
    dispatched_quantity: int
    received_quantity: int
    damaged_quantity: int
    missing_quantity: int
    outstanding_quantity: int


class ManifestOut(BaseModel):
    shipment: ShipmentOut
    transfer_id: int
    transfer_status: TransferStatus
    source_location_id: int
    destination_location_id: int
    lines: list[ManifestLine]


class ReceiptLineIn(BaseModel):
    sku_id: int
    received_quantity: int = Field(0, ge=0)
    damaged_quantity: int = Field(0, ge=0)
    missing_quantity: int = Field(0, ge=0)
    notes: str | None = Field(None, max_length=500)


class ReceiptIn(BaseModel):
    lines: list[ReceiptLineIn] = Field(min_length=1, max_length=500)
    notes: str | None = Field(None, max_length=1000)


class ReceiptLineOut(ORM):
    sku_id: int
    received_quantity: int
    damaged_quantity: int
    missing_quantity: int
    notes: str | None


class ReceiptOut(ORM):
    id: int
    shipment_id: int
    received_by: int
    received_at: datetime
    status: ReceiptStatus
    notes: str | None
    lines: list[ReceiptLineOut]


class DiscrepancyOut(BaseModel):
    transfer_id: int
    status: TransferStatus
    items: list[TransferItemOut]
    ledger: dict[int, dict[str, int]]
    ledger_problems: list[str]


# --- Phase 4: capacity, alerts, notifications, redistribution -------------------------------------

from app.models import (  # noqa: E402
    AlertSeverity, AlertStatus, AlertType, CapacityLevel, OccupancyStatus, RecommendationBasis, RecommendationStatus,
)

class AlertOut(ORM):
    id: int
    org_id: int
    location_id: int
    alert_type: AlertType
    severity: AlertSeverity
    status: AlertStatus
    unit: str | None
    physical: Decimal | None
    projected: Decimal | None
    physical_pct: Decimal | None
    projected_pct: Decimal | None
    details: dict
    trigger: dict
    escalation_count: int
    escalated_at: datetime | None
    acknowledged_by: int | None
    acknowledged_at: datetime | None
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DeliveryExceptionOut(ORM):
    id: int
    reason: str
    required_roles: list
    created_at: datetime


class AlertDetailOut(AlertOut):
    notifications_delivered: int = 0
    delivery_exceptions: list[DeliveryExceptionOut] = []


class WarehouseCapacityOut(BaseModel):
    location_id: int
    code: str
    name: str
    region_id: int
    status: OccupancyStatus
    level: CapacityLevel
    unit: str | None
    capacity_total: Decimal | None
    physical: Decimal | None
    inbound_in_transit: Decimal | None
    inbound_reserved: Decimal | None
    projected: Decimal | None
    physical_pct: Decimal | None
    projected_pct: Decimal | None
    available_capacity: Decimal | None
    warning_threshold_pct: int
    critical_threshold_pct: int
    hysteresis_pct: Decimal
    missing_sku_ids: list[int]
    active_alerts: list[AlertOut] = []


class NotificationOut(ORM):
    id: int
    kind: str
    severity: str
    title: str
    body: str
    location_id: int | None
    alert_id: int | None
    created_at: datetime
    read_at: datetime | None


class LocationSummaryOut(BaseModel):
    """Minimal location identity. Contains no stock, capacity or utilization data."""
    id: int
    code: str
    name: str
    type: LocationType
    region_id: int
    region_name: str


class RecommendationAccess(BaseModel):
    source: Literal["full", "summary"]
    destination: Literal["full", "summary"]


class RecommendationOut(BaseModel):
    """Viewer-specific. Figures for a location outside the viewer's scope are null and listed in redacted_fields."""
    id: int
    source_location_id: int
    destination_location_id: int
    source: LocationSummaryOut
    destination: LocationSummaryOut
    access: RecommendationAccess
    sku_id: int
    suggested_quantity: int
    basis: RecommendationBasis
    reason: str
    source_available: int | None
    destination_available_capacity: Decimal | None
    destination_unit: str | None
    capacity_impact: dict
    demand_evidence: dict | None
    redacted_fields: list[str]
    status: RecommendationStatus
    transfer_id: int | None
    accepted_by: int | None
    accepted_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RecommendationAcceptIn(BaseModel):
    quantity: int | None = Field(None, gt=0)


class RecommendationAcceptOut(BaseModel):
    recommendation: RecommendationOut
    transfer: TransferOut


class TransferDestinationOut(BaseModel):
    """Permission-safe transfer destination directory entry (no inventory or utilization data)."""
    id: int
    code: str
    name: str
    type: LocationType
    region_id: int
    region_name: str
    transfer_eligible: bool
    in_your_scope: bool


class StockLevelIn(BaseModel):
    location_id: int
    sku_id: int
    reorder_point: int = Field(ge=0)
    max_level: int | None = Field(None, ge=0)


class StockLevelOut(ORM):
    id: int
    location_id: int
    sku_id: int
    reorder_point: int
    max_level: int | None
    updated_by: int
    updated_at: datetime


# --- Phase 6A: fleet -----------------------------------------------------------------------------

from datetime import date  # noqa: E402

from app.models import AssignmentStatus, DriverAvailability, VehicleStatus, VehicleType  # noqa: E402


class VehicleIn(BaseModel):
    registration_number: str = Field(min_length=4, max_length=20)
    registration_jurisdiction: str = Field("IN", min_length=2, max_length=10)
    vehicle_type: VehicleType
    make_model: str = Field(min_length=2, max_length=120)
    max_load_kg: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    max_volume_m3: Decimal | None = Field(None, gt=0, max_digits=10, decimal_places=3)
    max_pallets: int | None = Field(None, gt=0)
    home_location_id: int | None = None
    insurance_expiry: date
    fitness_expiry: date
    rc_number: str | None = Field(None, max_length=60)
    rc_expiry: date | None = None
    notes: str | None = Field(None, max_length=500)


class VehicleUpdate(BaseModel):
    registration_number: str | None = Field(None, min_length=4, max_length=20)
    registration_jurisdiction: str | None = Field(None, min_length=2, max_length=10)
    vehicle_type: VehicleType | None = None
    make_model: str | None = Field(None, min_length=2, max_length=120)
    max_load_kg: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    max_volume_m3: Decimal | None = Field(None, gt=0, max_digits=10, decimal_places=3)
    max_pallets: int | None = Field(None, gt=0)
    home_location_id: int | None = None
    insurance_expiry: date | None = None
    fitness_expiry: date | None = None
    rc_number: str | None = Field(None, max_length=60)
    rc_expiry: date | None = None
    notes: str | None = Field(None, max_length=500)
    status: VehicleStatus | None = Field(None, description="Only available / under_maintenance / inactive can be set manually")


class ComplianceIssue(BaseModel):
    code: str
    label: str
    expires: str
    severity: Literal["blocking", "warning"]


class VehicleOut(BaseModel):
    id: int
    registration_number: str
    registration_jurisdiction: str
    vehicle_type: VehicleType
    make_model: str
    max_load_kg: Decimal
    max_volume_m3: Decimal | None
    max_pallets: int | None
    status: VehicleStatus
    home_location_id: int | None
    insurance_expiry: date
    fitness_expiry: date
    rc_number: str | None
    rc_expiry: date | None
    notes: str | None
    version: int
    compliance: list[ComplianceIssue]
    created_at: datetime
    updated_at: datetime


class DriverIn(BaseModel):
    user_id: int
    driver_code: str = Field(min_length=2, max_length=40)
    contact_phone: str | None = Field(None, max_length=30)
    license_number: str = Field(min_length=5, max_length=40)
    license_expiry: date
    authorized_vehicle_types: list[VehicleType] = Field(min_length=1)
    home_location_id: int | None = None
    default_vehicle_id: int | None = None


class DriverUpdate(BaseModel):
    driver_code: str | None = Field(None, min_length=2, max_length=40)
    contact_phone: str | None = Field(None, max_length=30)
    license_number: str | None = Field(None, min_length=5, max_length=40)
    license_expiry: date | None = None
    authorized_vehicle_types: list[VehicleType] | None = Field(None, min_length=1)
    home_location_id: int | None = None
    default_vehicle_id: int | None = None
    availability: DriverAvailability | None = Field(None, description="Only available / off_duty / inactive manually")


class DriverOut(BaseModel):
    """license_number, license_expiry and contact_phone are null unless the viewer has drivers:pii."""
    id: int
    user_id: int
    display_name: str
    driver_code: str
    user_active: bool
    home_location_id: int | None
    availability: DriverAvailability
    authorized_vehicle_types: list[str]
    default_vehicle_id: int | None
    license_status: Literal["valid", "expiring", "expired"]
    license_number: str | None
    license_expiry: date | None
    contact_phone: str | None
    restricted: bool
    compliance: list[ComplianceIssue]
    created_at: datetime
    updated_at: datetime


class DriverCandidateOut(BaseModel):
    user_id: int
    full_name: str
    email: str


class AssignVehicleIn(BaseModel):
    vehicle_id: int
    override_reason: str | None = Field(None, min_length=5, max_length=500)
    scheduled_dispatch_at: datetime | None = None


class AssignDriverIn(BaseModel):
    driver_id: int = Field(description="Driver profile id")


class ScheduleIn(BaseModel):
    transfer_ids: list[int] = Field(min_length=1, max_length=100)
    scheduled_dispatch_at: datetime | None


class ReadinessCheck(BaseModel):
    key: str
    label: str
    ok: bool
    note: str | None = None


class Readiness(BaseModel):
    ready: bool
    checks: list[ReadinessCheck]


class AssignmentOut(BaseModel):
    id: int
    transfer_id: int
    shipment_id: int | None
    vehicle_id: int
    vehicle_registration: str
    vehicle_type: VehicleType
    driver_user_id: int | None
    driver_name: str | None
    status: AssignmentStatus
    scheduled_dispatch_at: datetime | None
    load: dict
    override_reason: str | None
    assigned_by: int
    released_at: datetime | None
    release_reason: str | None
    created_at: datetime
    updated_at: datetime
    readiness: Readiness | None = None


class AssignmentEventOut(ORM):
    id: int
    transfer_id: int
    assignment_id: int | None
    action: str
    vehicle_id: int | None
    driver_user_id: int | None
    actor_id: int | None
    details: dict
    created_at: datetime


class QueueItemOut(BaseModel):
    transfer: TransferOut
    load: dict
    assignment: AssignmentOut | None
    readiness: Readiness


class AvailabilityVehicle(BaseModel):
    vehicle: VehicleOut
    capacity: dict | None
    assignable: bool
    blockers: list[str]


class AvailabilityDriver(BaseModel):
    driver: DriverOut
    assignable: bool
    blockers: list[str]


class AvailabilityOut(BaseModel):
    transfer_id: int | None
    load: dict | None
    vehicles: list[AvailabilityVehicle]
    drivers: list[AvailabilityDriver]


class FleetOverviewOut(BaseModel):
    vehicles_total: int
    vehicles_by_status: dict[str, int]
    drivers_total: int
    drivers_by_availability: dict[str, int]
    queue_unassigned: int
    planned_assignments: int
    dispatched_assignments: int
    compliance: list[dict]


# --- Phase 6B: tracking ----------------------------------------------------------------------------

from app.models import ExceptionKind, GpsSource, TripStatus  # noqa: E402


class GpsEventIn(BaseModel):
    event_id: str = Field(min_length=1, max_length=100, description="Sender-unique id; resubmits are deduplicated")
    lat: Decimal = Field(ge=-90, le=90, max_digits=9, decimal_places=6)
    lng: Decimal = Field(ge=-180, le=180, max_digits=9, decimal_places=6)
    accuracy_m: Decimal | None = Field(None, ge=0, le=5000)
    speed_kmh: Decimal | None = Field(None, ge=0, le=250)
    heading_deg: Decimal | None = Field(None, ge=0, lt=360)
    recorded_at: datetime = Field(description="Device fix time, ISO-8601 with timezone")


class GpsBatchIn(BaseModel):
    trip_id: int | None = Field(None, description="Optional; must match the sender's active trip")
    events: list[GpsEventIn] = Field(min_length=1, max_length=100)


class GpsIngestOut(BaseModel):
    trip_id: int
    accepted: int
    duplicates: int
    rejected: list[dict]


class GpsPointOut(BaseModel):
    lat: Decimal
    lng: Decimal
    accuracy_m: Decimal | None = None
    speed_kmh: Decimal | None = None
    heading_deg: Decimal | None = None
    recorded_at: datetime
    source: GpsSource


class TripOut(BaseModel):
    id: int
    shipment_id: int
    shipment_reference: str
    transfer_id: int
    vehicle_id: int
    vehicle_registration: str
    driver_user_id: int | None
    driver_name: str | None
    source_location_id: int
    destination_location_id: int
    status: TripStatus
    planned_departure: datetime | None
    actual_departure: datetime | None
    estimated_arrival: datetime | None
    actual_arrival: datetime | None
    completed_at: datetime | None
    freshness: Literal["live", "stale", "no_signal"]
    last_location: GpsPointOut | None = Field(None, description="null when the viewer may not see GPS")
    gps_visible: bool
    open_exceptions: int
    version: int
    created_at: datetime
    updated_at: datetime


class MilestoneOut(ORM):
    id: int
    milestone: str
    actor_id: int | None
    occurred_at: datetime
    details: dict


class DeliveryIn(BaseModel):
    recipient_name: str = Field(min_length=2, max_length=120)
    recipient_phone: str | None = Field(None, max_length=30, pattern=r"^[+\d\s()-]*$")
    recipient_designation: str | None = Field(None, max_length=80)
    delivered_at: datetime | None = None
    lat: Decimal | None = Field(None, ge=-90, le=90, max_digits=9, decimal_places=6)
    lng: Decimal | None = Field(None, ge=-180, le=180, max_digits=9, decimal_places=6)
    notes: str | None = Field(None, max_length=1000)
    discrepancy_reference: str | None = Field(None, max_length=200)
    photo_base64: str | None = Field(None, max_length=7_000_000)
    photo_content_type: Literal["image/jpeg", "image/png", "image/webp"] | None = None
    signature_base64: str | None = Field(None, max_length=7_000_000)
    signature_content_type: Literal["image/png", "image/jpeg", "image/webp"] | None = None


class DeliveryOut(BaseModel):
    """Recipient details and location are null unless the viewer may see them (restricted=true)."""
    id: int
    trip_id: int
    shipment_id: int
    recipient_name: str | None
    recipient_phone: str | None
    recipient_designation: str | None
    delivered_at: datetime
    lat: Decimal | None
    lng: Decimal | None
    notes: str | None
    discrepancy_reference: str | None
    photo_file_id: int | None
    signature_file_id: int | None
    recorded_by: int
    restricted: bool
    created_at: datetime


class ExceptionIn(BaseModel):
    kind: ExceptionKind
    note: str = Field(min_length=3, max_length=1000)


class ExceptionOut(ORM):
    id: int
    trip_id: int
    kind: ExceptionKind
    note: str
    reported_by: int
    created_at: datetime
    resolved_by: int | None
    resolved_at: datetime | None
    resolution: str | None


class ResolveIn(BaseModel):
    resolution: str = Field(min_length=3, max_length=500)


class FileLinkOut(BaseModel):
    url: str
    expires_at: int


class DeviceIn(BaseModel):
    label: str = Field(min_length=2, max_length=80)


class DeviceOut(BaseModel):
    id: int
    vehicle_id: int
    label: str
    device_key: str = Field(description="Shown once; only its hash is stored")


# --- Phase 7A: commerce ----------------------------------------------------------------------------

from app.models import FulfillmentType, OrderExceptionKind, OrderStatus, PaymentMethod, PaymentStatus  # noqa: E402


class CustomerRegisterIn(BaseModel):
    org_code: str = Field(min_length=1, max_length=50)
    full_name: str = Field(min_length=2, max_length=200)
    email: EmailStr
    phone: str | None = Field(None, max_length=30, pattern=r"^[+\d\s()-]*$")
    password: NewPassword


class CustomerLoginIn(BaseModel):
    org_code: str = Field(max_length=50)
    email: EmailStr
    password: str = Field(max_length=256)


class CustomerOut(ORM):
    id: int
    full_name: str
    email: str
    phone: str | None
    email_verified: bool
    phone_verified: bool
    created_at: datetime


class CustomerUpdate(BaseModel):
    full_name: str | None = Field(None, min_length=2, max_length=200)
    phone: str | None = Field(None, max_length=30, pattern=r"^[+\d\s()-]*$")


class AddressIn(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    recipient_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=6, max_length=30, pattern=r"^[+\d\s()-]*$")
    line1: str = Field(min_length=3, max_length=200)
    line2: str | None = Field(None, max_length=200)
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    postal_code: str = Field(min_length=4, max_length=12, pattern=r"^[A-Za-z0-9 -]+$")
    is_default: bool = False


class AddressOut(ORM):
    id: int
    label: str
    recipient_name: str
    phone: str
    line1: str
    line2: str | None
    city: str
    state: str
    postal_code: str
    is_default: bool


class ShopBranchOut(BaseModel):
    id: int
    name: str
    city: str
    pickup: bool
    delivery: bool
    currency: str


class ShopSkuOut(BaseModel):
    id: int
    code: str
    barcode: str | None
    attributes: dict
    price: Decimal
    availability: Literal["available", "out_of_stock", "unknown"] = Field(description="'unknown' when no store chosen")


class ShopImageOut(BaseModel):
    url: str
    thumb_url: str
    alt_text: str | None
    width: int
    height: int


class ShopProductOut(BaseModel):
    id: int
    name: str
    description: str | None
    category_id: int
    tax_rate_pct: Decimal
    skus: list[ShopSkuOut]
    images: list[ShopImageOut] = []   # additive: primary first; public, only for visible products
    primary_image_url: str | None = None
    rating_avg: Decimal | None = None   # additive: published, verified-purchase reviews only
    rating_count: int = 0


class ShopCategoryOut(BaseModel):
    id: int
    name: str
    slug: str
    parent_id: int | None
    image_url: str | None = None      # additive (Phase 8A clients ignore unknown fields)
    sort_order: int = 0


class CampaignBannerIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    subtitle: str | None = Field(None, max_length=300)
    tag: str | None = Field(None, max_length=100)
    cta_label: str = Field("Shop Now", max_length=100)
    destination_type: str = Field("category", max_length=50)
    destination_target: str | None = Field(None, max_length=255)
    image_url: str | None = Field(None, max_length=500)
    badge_text: str | None = Field(None, max_length=100)
    is_active: bool = True
    priority: int = 0
    location_id: int | None = None
    region_id: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None


class CampaignBannerPatch(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    subtitle: str | None = Field(None, max_length=300)
    tag: str | None = Field(None, max_length=100)
    cta_label: str | None = Field(None, max_length=100)
    destination_type: str | None = Field(None, max_length=50)
    destination_target: str | None = Field(None, max_length=255)
    image_url: str | None = Field(None, max_length=500)
    badge_text: str | None = Field(None, max_length=100)
    is_active: bool | None = None
    priority: int | None = None
    location_id: int | None = None
    region_id: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None


class CampaignBannerOut(BaseModel):
    id: int
    title: str
    subtitle: str | None = None
    tag: str | None = None
    cta_label: str
    destination_type: str
    destination_target: str | None = None
    image_url: str | None = None
    badge_text: str | None = None
    is_active: bool
    priority: int
    location_id: int | None = None
    region_id: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None


class SearchSuggestionItem(BaseModel):
    id: int
    text: str
    type: str = "product"  # "product" or "category"
    category_id: int | None = None


class SearchSuggestionsOut(BaseModel):
    query: str
    suggestions: list[SearchSuggestionItem]



class CartItemIn(BaseModel):
    sku_id: int
    quantity: int = Field(ge=1, le=1000)


class CartQtyIn(BaseModel):
    quantity: int = Field(ge=1, le=1000)


class CartLocationIn(BaseModel):
    location_id: int


class CheckoutIn(BaseModel):
    fulfillment_type: FulfillmentType
    address_id: int | None = None
    payment_method: PaymentMethod
    coupon_code: str | None = None


class PlaceOrderIn(CheckoutIn):
    checkout_token: str = Field(min_length=10, max_length=300)
    note: str | None = Field(None, max_length=500)
    household_id: int | None = None


class OrderItemOut(ORM):
    id: int | None = None       # additive: order line id (used to request returns)
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int
    unit_price: Decimal
    tax_rate_pct: Decimal
    line_subtotal: Decimal
    line_tax: Decimal
    line_discount: Decimal
    line_total: Decimal
    picked_quantity: int
    attributed_customer_id: int | None = None
    item_notes: str | None = None


class OrderOut(BaseModel):
    """Customer contact fields (customer_email/phone, delivery_address) are null unless the viewer may fulfil orders."""
    id: int
    reference: str
    channel: str
    location_id: int
    fulfillment_type: FulfillmentType
    status: OrderStatus
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    payment_reference: str | None
    refund_required: bool
    subtotal: Decimal
    tax_total: Decimal
    discount_total: Decimal
    delivery_fee: Decimal
    grand_total: Decimal
    currency: str
    prices_include_tax: bool
    reservation_state: str
    reservation_expires_at: datetime | None
    customer_id: int
    customer_name: str | None
    customer_email: str | None
    customer_phone: str | None
    delivery_address: dict | None
    customer_note: str | None
    cancel_reason: str | None
    items: list[OrderItemOut]
    open_exceptions: int
    household_id: int | None = None
    subscription_id: int | None = None
    created_at: datetime
    updated_at: datetime
    version: int
    membership_benefit: dict | None = None


class OrderEventOut(ORM):
    id: int
    event: str
    from_status: str | None
    to_status: str | None
    actor_user_id: int | None
    actor_customer_id: int | None
    details: dict
    created_at: datetime


class OrderExceptionIn(BaseModel):
    kind: OrderExceptionKind
    note: str = Field(min_length=3, max_length=1000)


class OrderExceptionOut(ORM):
    id: int
    order_id: int
    kind: OrderExceptionKind
    note: str
    raised_by_user_id: int | None
    raised_by_customer_id: int | None
    created_at: datetime
    resolved_at: datetime | None
    resolution: str | None


class OrderAdvanceIn(BaseModel):
    to: OrderStatus
    picks: list[SkuQty] | None = Field(None, description="Picked quantities, used when moving to packed")


class PicksIn(BaseModel):
    picks: list[SkuQty]


class PaymentRecordIn(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    reference: str = Field(min_length=3, max_length=100, description="Receipt / cash-book reference")


class CommerceSettingsIn(BaseModel):
    online_orders_enabled: bool
    pickup_enabled: bool
    delivery_enabled: bool
    delivery_fee: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2)
    serviceable_postal_codes: list[str] = Field(default_factory=list, max_length=2000)
    min_order_value: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2)
    prices_include_tax: bool
    currency: str = Field("INR", min_length=3, max_length=3)
    online_payments_enabled: bool = False   # Phase 7B: Razorpay checkout (needs provider credentials)


class CommerceSettingsOut(CommerceSettingsIn):
    location_id: int
    updated_at: datetime


class OrderSummaryOut(BaseModel):
    total: int
    by_status: dict[str, int]
    pending_confirmation: int
    awaiting_fulfillment: int
    in_progress: int
    completed: int
    cancelled: int
    exceptions_open: int


# --- Phase 7B payments, refunds, invoices, reconciliation ---------------------------------------------------------

class CheckoutPaymentOut(BaseModel):
    """Everything Razorpay Checkout needs on the client. key_id is the public key; secrets are never returned."""
    attempt_id: int
    status: str
    provider: str
    key_id: str | None
    provider_order_id: str | None
    amount_minor: int
    currency: str
    order_id: int
    order_reference: str
    merchant_name: str
    prefill: dict
    expires_at: datetime
    failure_code: str | None = None
    failure_reason: str | None = None


class VerifyPaymentIn(BaseModel):
    razorpay_order_id: str = Field(min_length=6, max_length=64)
    razorpay_payment_id: str = Field(min_length=6, max_length=64)
    razorpay_signature: str = Field(min_length=16, max_length=200)


class PaymentAttemptOut(ORM):
    id: int
    provider: str
    provider_order_id: str | None
    amount_minor: int
    currency: str
    status: str
    expires_at: datetime
    failure_code: str | None
    failure_reason: str | None
    created_at: datetime


class PaymentTxnOut(ORM):
    id: int
    attempt_id: int
    provider: str
    provider_payment_id: str
    amount_minor: int
    currency: str
    status: str
    method: str | None
    failure_code: str | None
    failure_reason: str | None
    verified_at: datetime | None
    captured_at: datetime | None
    created_at: datetime


class RefundTxnOut(ORM):
    id: int
    receipt: str
    provider_refund_id: str | None
    amount_minor: int
    status: str
    failure_reason: str | None
    created_at: datetime


class RefundOut(ORM):
    id: int
    order_id: int
    transaction_id: int
    amount_minor: int
    currency: str
    reason: str
    status: str
    provider_refund_id: str | None
    failure_reason: str | None
    requested_by_user_id: int | None
    requested_by_customer_id: int | None
    initiated_by: int | None
    processed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    transactions: list[RefundTxnOut] = []
    order_reference: str | None = None


class CustomerRefundOut(BaseModel):
    id: int
    amount_minor: int
    currency: str
    reason: str
    status: str
    processed_at: datetime | None
    created_at: datetime


class PaymentEventOut(ORM):
    id: int
    event: str
    source: str
    attempt_id: int | None
    transaction_id: int | None
    refund_id: int | None
    actor_user_id: int | None
    actor_customer_id: int | None
    details: dict
    created_at: datetime


class InvoiceBriefOut(ORM):
    id: int
    order_id: int
    kind: str
    number: str
    issued_at: datetime
    currency: str
    grand_total: Decimal
    original_invoice_id: int | None
    refund_request_id: int | None


class OrderPaymentOut(BaseModel):
    order_id: int
    order_reference: str
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    amount_minor: int
    currency: str
    captured_minor: int
    refunded_minor: int
    refundable_minor: int
    refund_required: bool
    online_payments_available: bool
    attempts: list[PaymentAttemptOut]
    transactions: list[PaymentTxnOut]
    refunds: list[RefundOut]
    invoices: list[InvoiceBriefOut]
    events: list[PaymentEventOut] = []


class CustomerPaymentStatusOut(BaseModel):
    order_id: int
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    amount_minor: int
    currency: str
    attempts: list[PaymentAttemptOut]
    refunds: list[CustomerRefundOut]
    final: bool          # True only once the status is provider-verified (paid / failed / refunded / cancelled)


class TxnListItemOut(PaymentTxnOut):
    order_id: int
    order_reference: str
    location_id: int
    customer_name: str | None


class PaymentSummaryOut(BaseModel):
    """Counts and sums of verified records only (no estimates)."""
    currency_totals: dict[str, dict[str, int]]     # currency -> {captured_minor, refunded_minor}
    captured: int
    pending: int
    failed: int
    refund_requests_open: int
    refunds_pending: int
    reconciliation_open: int
    provider_configured: bool


class RefundCreateIn(BaseModel):
    amount: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)   # omitted = full refundable amount
    reason: str = Field(min_length=3, max_length=500)


class InvoiceItemOut(ORM):
    sku_code: str
    description: str
    quantity: int
    unit_price: Decimal
    tax_rate_pct: Decimal | None
    line_subtotal: Decimal
    line_tax: Decimal
    line_total: Decimal


class InvoiceOut(InvoiceBriefOut):
    location_id: int
    customer_id: int
    seller: dict
    buyer: dict
    prices_include_tax: bool
    subtotal: Decimal
    tax_total: Decimal
    delivery_fee: Decimal
    tax_breakdown: list
    payment_reference: str | None
    note: str | None
    items: list[InvoiceItemOut]
    order_reference: str | None = None


class CreditNoteIn(BaseModel):
    refund_request_id: int


class BillingProfileIn(BaseModel):
    legal_name: str = Field(min_length=2, max_length=200)
    address: str = Field(min_length=5, max_length=500)
    state: str = Field(min_length=2, max_length=100)
    gstin: str | None = Field(None, pattern=r"^[0-9]{2}[A-Z0-9]{13}$")
    invoice_prefix: str = Field("INV", pattern=r"^[A-Z0-9-]{1,10}$")
    credit_note_prefix: str = Field("CN", pattern=r"^[A-Z0-9-]{1,10}$")


class BillingProfileOut(BillingProfileIn, ORM):
    updated_at: datetime


class ReconOut(ORM):
    id: int
    kind: str
    order_id: int | None
    attempt_id: int | None
    transaction_id: int | None
    refund_id: int | None
    expected_minor: int | None
    actual_minor: int | None
    details: dict
    created_at: datetime
    resolved_at: datetime | None
    resolution: str | None


class ReconRunOut(BaseModel):
    dry_run: bool
    findings: list[dict]


# --- Phase 7C reporting --------------------------------------------------------------------------------------------

class SalesTotalsOut(BaseModel):
    currency: str
    gross_sales: Decimal
    tax_collected: Decimal
    delivery_fees: Decimal
    paid_orders: int
    refunds: Decimal
    net_sales: Decimal
    average_order_value: Decimal | None


class MethodSalesOut(BaseModel):
    method: str
    orders: int
    gross_sales: Decimal


class ReportPeriodOut(BaseModel):
    date_from: date
    date_to: date
    timezone: str


class SalesSummaryOut(BaseModel):
    period: ReportPeriodOut
    totals: list[SalesTotalsOut]
    orders_placed: int
    cancelled_orders: int
    unpaid_order_value: Decimal
    by_payment_method: list[MethodSalesOut]
    definitions: dict[str, str]


class TrendPointOut(BaseModel):
    bucket: date
    gross_sales: Decimal
    paid_orders: int


class TrendSeriesOut(BaseModel):
    currency: str
    points: list[TrendPointOut]


class TrendComparisonOut(BaseModel):
    currency: str
    previous_gross_sales: Decimal
    previous_paid_orders: int
    change_pct: Decimal | None


class SalesTrendOut(BaseModel):
    period: ReportPeriodOut
    granularity: str
    series: list[TrendSeriesOut]
    previous_period: dict[str, date]
    comparison: list[TrendComparisonOut]


class LocationSalesOut(BaseModel):
    location_id: int | None = None
    region_id: int | None = None
    code: str
    name: str
    currency: str | None
    gross_sales: Decimal
    paid_orders: int
    average_order_value: Decimal | None
    refunds: Decimal
    net_sales: Decimal
    cancelled_orders: int


class CategorySalesOut(BaseModel):
    category_id: int | None
    category: str
    currency: str
    item_sales: Decimal
    units: int
    orders: int


class ProductSalesOut(BaseModel):
    rank: int
    sku_id: int
    sku_code: str
    product_name: str
    currency: str
    item_sales: Decimal
    units: int
    orders: int
    orders_with_refunds: int


class ProductPageOut(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[ProductSalesOut]


class SlowMovingOut(BaseModel):
    sku_id: int
    sku_code: str
    product_name: str
    on_hand: int
    units_sold: int


class SlowMovingPageOut(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[SlowMovingOut]


class BranchDetailOut(BaseModel):
    period: ReportPeriodOut
    branch: LocationSalesOut
    top_categories: list[CategorySalesOut]
    top_skus: list[ProductSalesOut]
    stock: dict[str, int]
    open_order_exceptions: int


class UnavailableMetricOut(BaseModel):
    metric: str
    reason: str


class ExportIn(BaseModel):
    report_type: Literal["sales_orders", "sales_by_product", "sales_by_branch", "sales_summary", "payments", "refunds"]
    format: Literal["csv", "xlsx", "pdf"]
    date_from: date | None = None
    date_to: date | None = None
    tz: str | None = Field(None, max_length=64)
    region_id: int | None = None
    location_id: int | None = None


class ExportOut(ORM):
    id: int
    report_type: str
    format: str
    params: dict
    status: str
    row_count: int | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None
    download_count: int


class ExportLinkOut(BaseModel):
    url: str
    expires_at: int


# --- subscriptions (prepaid memberships) ---------------------------------------------------------------------------------

class BenefitIn(BaseModel):
    kind: Literal["free_delivery", "member_offer", "loyalty", "priority_promotions", "category_benefit"]
    title: str = Field(min_length=2, max_length=120)
    config: dict = {}


class PlanIn(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{1,39}$")
    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(None, max_length=2000)
    duration_months: Literal[1, 3, 6, 12]
    currency: str = Field("INR", min_length=3, max_length=3)
    price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    tax_rate_pct: Decimal = Field(Decimal(0), ge=0, le=100, max_digits=5, decimal_places=2)
    prices_include_tax: bool
    status: Literal["draft", "active", "inactive"] = "draft"
    effective_from: datetime | None = None
    effective_until: datetime | None = None
    grace_days: int = Field(0, ge=0, le=60)
    refund_window_days: int = Field(0, ge=0, le=60)
    benefits: list[BenefitIn] = Field(default_factory=list, max_length=20)


class PlanUpdate(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=120)
    description: str | None = Field(None, max_length=2000)
    duration_months: Literal[1, 3, 6, 12] | None = None
    price: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=2)
    tax_rate_pct: Decimal | None = Field(None, ge=0, le=100, max_digits=5, decimal_places=2)
    prices_include_tax: bool | None = None
    status: Literal["draft", "active", "inactive"] | None = None
    effective_from: datetime | None = None
    effective_until: datetime | None = None
    grace_days: int | None = Field(None, ge=0, le=60)
    refund_window_days: int | None = Field(None, ge=0, le=60)
    benefits: list[BenefitIn] | None = Field(None, max_length=20)


class PlanOut(BaseModel):
    id: int
    code: str
    name: str
    description: str | None
    duration_months: int
    currency: str
    price: Decimal
    tax_rate_pct: Decimal
    prices_include_tax: bool
    amount_minor: int
    tax_minor: int
    status: str
    effective_from: datetime | None
    effective_until: datetime | None
    grace_days: int
    refund_window_days: int
    benefits: list[dict]
    purchasable: bool
    live_subscribers: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SubscriptionOut(BaseModel):
    id: int
    customer_id: int
    customer_name: str | None = None
    customer_email: str | None = None
    plan_id: int
    plan_name: str
    status: str
    duration_months: int
    currency: str
    price_minor: int
    tax_minor: int
    benefits: list
    started_at: datetime | None
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    cancellation_requested: bool
    cancel_reason: str | None
    cancelled_at: datetime | None
    renewals: int
    grace_days: int
    refund_window_days: int
    renewal_open: bool = False
    renewal_due: bool = False
    created_at: datetime


class SubscriptionPaymentOut(ORM):
    id: int
    kind: str
    amount_minor: int
    currency: str
    provider: str
    provider_order_id: str | None
    provider_payment_id: str | None
    status: str
    method: str | None
    failure_code: str | None
    failure_reason: str | None
    expires_at: datetime
    captured_at: datetime | None
    applied_at: datetime | None
    period_start: datetime | None
    period_end: datetime | None
    created_at: datetime


class SubscriptionRefundOut(ORM):
    id: int
    payment_id: int
    amount_minor: int
    currency: str
    reason: str
    status: str
    provider_refund_id: str | None
    failure_reason: str | None
    processed_at: datetime | None
    created_at: datetime


class SubscriptionEventOut(ORM):
    id: int
    event: str
    from_status: str | None
    to_status: str | None
    source: str
    actor_user_id: int | None
    actor_customer_id: int | None
    details: dict
    created_at: datetime


class SubscriptionDetailOut(BaseModel):
    subscription: SubscriptionOut
    payments: list[SubscriptionPaymentOut]
    refunds: list[SubscriptionRefundOut]
    events: list[SubscriptionEventOut]
    refund_eligibility: str
    active_benefits: list[dict]


class SubscriptionCheckoutOut(BaseModel):
    subscription: SubscriptionOut
    payment_id: int
    payment_status: str
    provider: str
    key_id: str | None
    provider_order_id: str | None
    amount_minor: int
    currency: str
    expires_at: datetime
    failure_reason: str | None = None


class SubscribeIn(BaseModel):
    plan_id: int


class CustomerCancelIn(BaseModel):
    mode: Literal["end_of_term", "request_immediate"]
    reason: str = Field(min_length=3, max_length=500)


class StaffCancelIn(BaseModel):
    policy: Literal["end_of_term", "immediate"]
    reason: str = Field(min_length=3, max_length=500)
    refund: bool = False
