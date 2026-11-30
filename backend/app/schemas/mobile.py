"""Phase 3 mobile retail request / response models (services.mobile_retail)."""
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.models.mobile import LoadDirection, MobileStoreClass

Coord = Field(None, ge=-90, le=90, max_digits=9, decimal_places=6)
CoordLng = Field(None, ge=-180, le=180, max_digits=9, decimal_places=6)


class MobileStoreIn(BaseModel):
    vehicle_id: int
    code: str = Field(min_length=2, max_length=20, pattern=r"^[A-Za-z0-9-]+$")
    name: str = Field(min_length=2, max_length=120)
    base_location_id: int
    classification: MobileStoreClass
    approved_category_ids: list[int] = Field(default_factory=list, max_length=200)
    min_shelf_life_days: int = Field(0, ge=0, le=365)


class MobileStorePatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=120)
    classification: MobileStoreClass | None = None
    approved_category_ids: list[int] | None = Field(None, max_length=200)
    min_shelf_life_days: int | None = Field(None, ge=0, le=365)
    is_active: bool | None = None


class MobileStoreOut(BaseModel):
    id: int
    code: str
    name: str
    vehicle_id: int
    registration_number: str
    vehicle_type: str
    max_load_kg: Decimal
    location_id: int
    base_location_id: int
    classification: str
    approved_category_ids: list[int]
    min_shelf_life_days: int
    is_active: bool
    load_known_kg: Decimal
    unknown_weight_skus: list[int]


class LoadLineIn(BaseModel):
    sku_id: int
    quantity: int = Field(ge=1, le=100000)
    expiry_date: date | None = None


class LoadIn(BaseModel):
    store_id: int
    direction: LoadDirection
    other_location_id: int
    run_id: int | None = None
    note: str | None = Field(None, max_length=500)
    lines: list[LoadLineIn] = Field(min_length=1, max_length=300)


class ReceivedLineIn(BaseModel):
    sku_id: int
    received_quantity: int = Field(ge=0)
    damaged_quantity: int = Field(0, ge=0)


class CompleteLoadIn(BaseModel):
    lines: list[ReceivedLineIn] = Field(min_length=1, max_length=300)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class LoadLineOut(BaseModel):
    sku_id: int
    sku_code: str
    planned_quantity: int
    received_quantity: int | None
    damaged_quantity: int
    expiry_date: date | None


class LoadOut(BaseModel):
    id: int
    store_id: int
    direction: str
    other_location_id: int
    run_id: int | None
    status: str
    note: str | None
    load_check: dict
    prepared_by: int
    completed_by: int | None
    completed_at: datetime | None
    created_at: datetime
    lines: list[LoadLineOut]


class CountLineIn(BaseModel):
    sku_id: int
    counted_quantity: int = Field(ge=0)
    damaged_quantity: int = Field(0, ge=0)


class CountIn(BaseModel):
    store_id: int
    run_id: int | None = None
    note: str | None = Field(None, max_length=500)
    lines: list[CountLineIn] = Field(min_length=1, max_length=300)


class DecideCountIn(BaseModel):
    approve: bool
    note: str = Field(min_length=3, max_length=500)


class CountLineOut(BaseModel):
    sku_id: int
    sku_code: str
    expected_quantity: int
    counted_quantity: int
    damaged_quantity: int
    missing_quantity: int
    surplus_quantity: int


class CountOut(BaseModel):
    id: int
    store_id: int
    run_id: int | None
    status: str
    note: str | None
    counted_by: int
    decided_by: int | None
    decided_at: datetime | None
    decision_note: str | None
    created_at: datetime
    lines: list[CountLineOut]


class StockLineOut(BaseModel):
    sku_id: int
    sku_code: str
    product_name: str
    on_hand: int
    reserved: int
    available: int
    weight_kg: Decimal | None
    expiry_tracked: bool
    lots: list[dict]


class ZoneIn(BaseModel):
    code: str = Field(min_length=2, max_length=30, pattern=r"^[A-Za-z0-9-]+$")
    name: str = Field(min_length=2, max_length=120)
    city: str = Field(min_length=2, max_length=100)
    postal_codes: list[str] = Field(default_factory=list, max_length=200)
    base_location_id: int


class ZonePatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=120)
    city: str | None = Field(None, min_length=2, max_length=100)
    postal_codes: list[str] | None = Field(None, max_length=200)
    is_active: bool | None = None


class ZoneOut(BaseModel):
    id: int
    code: str
    name: str
    city: str
    postal_codes: list[str]
    base_location_id: int
    is_active: bool


class StopIn(BaseModel):
    zone_id: int
    name: str = Field(min_length=2, max_length=160)
    kind: Literal["apartment", "community", "office", "market", "other"]
    address: str = Field(min_length=3, max_length=300)
    postal_code: str = Field(min_length=3, max_length=12)
    lat: Decimal | None = Coord
    lng: Decimal | None = CoordLng
    max_bookings_per_visit: int = Field(30, ge=1, le=1000)
    access_note: str | None = Field(None, max_length=300)


class StopPatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=160)
    address: str | None = Field(None, min_length=3, max_length=300)
    lat: Decimal | None = Coord
    lng: Decimal | None = CoordLng
    max_bookings_per_visit: int | None = Field(None, ge=1, le=1000)
    access_note: str | None = Field(None, max_length=300)
    is_active: bool | None = None


class StopOut(BaseModel):
    id: int
    zone_id: int
    name: str
    kind: str
    address: str
    postal_code: str
    lat: Decimal | None
    lng: Decimal | None
    max_bookings_per_visit: int
    access_note: str | None
    is_active: bool


class RunStopIn(BaseModel):
    stop_id: int
    window_start: datetime
    window_end: datetime
    max_bookings: int | None = Field(None, ge=1, le=1000)


class RunIn(BaseModel):
    store_id: int
    run_date: date
    driver_user_id: int
    crew_user_ids: list[int] = Field(default_factory=list, max_length=10)
    stops: list[RunStopIn] = Field(min_length=1, max_length=40)


class ReassignIn(BaseModel):
    driver_user_id: int | None = None
    crew_user_ids: list[int] | None = Field(None, max_length=10)
    reason: str = Field(min_length=3, max_length=300)


class MoveStopIn(BaseModel):
    target_run_id: int
    window_start: datetime
    window_end: datetime
    reason: str = Field(min_length=3, max_length=300)


class RunReservationOut(BaseModel):
    id: int
    reference: str
    status: str
    items: int
    lines: list[dict]


class RunStopOut(BaseModel):
    id: int
    sequence: int
    stop_id: int
    stop_name: str
    kind: str
    address: str
    postal_code: str
    lat: Decimal | None
    lng: Decimal | None
    access_note: str | None
    window_start: datetime
    window_end: datetime
    max_bookings: int
    status: str
    arrived_at: datetime | None
    departed_at: datetime | None
    missed_reason: str | None
    moved_to_id: int | None
    booked: int
    reservations: list[RunReservationOut]


class RunOut(BaseModel):
    id: int
    store_id: int
    store_code: str
    store_name: str
    location_id: int
    run_date: date
    status: str
    driver_user_id: int
    driver_name: str
    crew_user_ids: list[int]
    started_at: datetime | None
    completed_at: datetime | None
    cancel_reason: str | None
    stops: list[RunStopOut]


class DriverActionIn(BaseModel):
    run_stop_id: int | None = None
    lat: Decimal | None = Coord
    lng: Decimal | None = CoordLng
    recorded_at: datetime | None = None
    reason: str | None = Field(None, max_length=300)


class PositionIn(BaseModel):
    event_id: str = Field(min_length=6, max_length=60)
    lat: Decimal = Field(ge=-90, le=90, max_digits=9, decimal_places=6)
    lng: Decimal = Field(ge=-180, le=180, max_digits=9, decimal_places=6)
    recorded_at: datetime


class PositionsIn(BaseModel):
    points: list[PositionIn] = Field(min_length=1, max_length=500)


class RunEventOut(BaseModel):
    id: int
    event: str
    run_stop_id: int | None
    actor_user_id: int | None
    lat: Decimal | None
    lng: Decimal | None
    recorded_at: datetime
    received_at: datetime
    details: dict


class CostIn(BaseModel):
    kind: Literal["fuel", "crew", "toll", "parking", "maintenance", "other"]
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reference: str = Field(min_length=3, max_length=100)


class CostOut(BaseModel):
    id: int
    run_id: int
    kind: str
    amount: Decimal
    currency: str
    reference: str
    recorded_by: int
    verified_by: int | None
    verified_at: datetime | None


class VisitOut(BaseModel):
    run_stop_id: int
    store_name: str
    classification: str
    stop_name: str
    stop_kind: str
    address: str
    postal_code: str
    zone: str
    city: str
    window_start: datetime
    window_end: datetime
    status: str
    arrived_at: datetime | None
    reservations_open: bool
    full: bool


class VisitItemOut(BaseModel):
    sku_id: int
    sku_code: str
    product_name: str
    attributes: dict
    unit_price: Decimal | None
    availability: str
    reservable: bool


class VisitInventoryOut(BaseModel):
    run_stop_id: int
    currency: str
    prices_include_tax: bool
    items: list[VisitItemOut]
    notice: str


class ReserveItemIn(BaseModel):
    sku_id: int
    quantity: int = Field(ge=1, le=20)


class ReserveIn(BaseModel):
    run_stop_id: int
    items: list[ReserveItemIn] = Field(min_length=1, max_length=20)


class ReservationLineOut(BaseModel):
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int
    unit_price: Decimal


class ReservationOut(BaseModel):
    id: int
    reference: str
    status: str
    store_name: str
    stop_name: str
    address: str
    window_start: datetime
    window_end: datetime
    visit_status: str
    arrived_at: datetime | None
    estimated_total: Decimal
    currency: str
    receipt_number: str | None
    closed_reason: str | None
    created_at: datetime
    lines: list[ReservationLineOut]
    replayed: bool = False


class StoreReceiptSummaryOut(BaseModel):
    id: int
    number: str
    sold_at: datetime
    store: str
    grand_total: Decimal
    currency: str
    status: str
