"""Driver app responses (GET/POST /driver/*): only what the signed-in driver needs for their own trips."""
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from app.models import TripStatus
from app.schemas import ComplianceIssue, ExceptionOut, MilestoneOut


class PlaceOut(BaseModel):
    id: int
    code: str
    name: str
    type: str
    city: str
    address: str | None
    lat: Decimal | None
    lng: Decimal | None


class DriverTripOut(BaseModel):
    id: int
    shipment_id: int
    shipment_reference: str
    status: TripStatus
    paused: bool
    pickup_confirmed: bool
    delivery_confirmed: bool
    vehicle_registration: str
    vehicle_type: str
    source: PlaceOut
    destination: PlaceOut
    planned_departure: datetime | None
    actual_departure: datetime | None
    actual_arrival: datetime | None
    completed_at: datetime | None
    item_count: int
    total_units: int
    open_exceptions: int
    version: int
    updated_at: datetime


class ManifestItemOut(BaseModel):
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int


class DriverDeliveryOut(BaseModel):
    id: int
    recipient_name: str
    recipient_designation: str | None
    delivered_at: datetime
    notes: str | None
    discrepancy_reference: str | None
    has_photo: bool
    has_signature: bool

    @classmethod
    def of(cls, p) -> "DriverDeliveryOut":
        return cls(id=p.id, recipient_name=p.recipient_name, recipient_designation=p.recipient_designation, delivered_at=p.delivered_at,
                   notes=p.notes, discrepancy_reference=p.discrepancy_reference, has_photo=p.photo_file_id is not None,
                   has_signature=p.signature_file_id is not None)


class DriverTripDetailOut(DriverTripOut):
    items: list[ManifestItemOut]
    milestones: list[MilestoneOut]
    exceptions: list[ExceptionOut]
    delivery: DriverDeliveryOut | None


class NamedRef(BaseModel):
    code: str
    name: str


class HomeOut(BaseModel):
    id: int
    name: str
    city: str


class DefaultVehicleOut(BaseModel):
    id: int
    registration: str
    vehicle_type: str
    make_model: str


class DriverMeOut(BaseModel):
    user_id: int
    full_name: str
    email: str
    organization: NamedRef
    has_profile: bool
    driver_code: str | None
    contact_phone: str | None
    license_number: str | None
    license_expiry: date | None
    license_status: str | None
    compliance: list[ComplianceIssue]
    authorized_vehicle_types: list[str]
    availability: str | None
    home_location: HomeOut | None
    default_vehicle: DefaultVehicleOut | None
    active_trip_id: int | None


class PickupIn(BaseModel):
    note: str | None = Field(None, max_length=500)


class PauseIn(BaseModel):
    reason: str | None = Field(None, max_length=200)
