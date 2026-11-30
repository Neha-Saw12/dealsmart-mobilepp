from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import TicketCategory, TicketStatus
from app.schemas import NewPassword

_Code = Field(min_length=6, max_length=20, pattern=r"^[A-Za-z0-9 -]+$")


class ResetRequestIn(BaseModel):
    org_code: str = Field(min_length=1, max_length=50)
    email: EmailStr


class ResetConfirmIn(BaseModel):
    org_code: str = Field(min_length=1, max_length=50)
    email: EmailStr
    code: str = _Code
    new_password: NewPassword


class RegisterConfirmIn(BaseModel):
    org_code: str = Field(min_length=1, max_length=50)
    email: EmailStr
    code: str = _Code
    password: NewPassword


class CodeIn(BaseModel):
    code: str = _Code


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: NewPassword


class DeleteAccountIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class AcceptedOut(BaseModel):
    status: Literal["accepted"] = "accepted"
    message: str


class CustomerNotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    kind: str
    title: str
    body: str
    data: dict
    created_at: datetime
    read_at: datetime | None


class CustomerNotificationPage(BaseModel):
    items: list[CustomerNotificationOut]
    unread: int


class CustomerDeviceIn(BaseModel):
    token: str = Field(min_length=20, max_length=4096, pattern=r"^[A-Za-z0-9_:.\-]+$")
    platform: Literal["android", "ios"]


class CustomerDeviceTokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=4096)


class TicketIn(BaseModel):
    category: TicketCategory
    subject: str = Field(min_length=3, max_length=200)
    message: str = Field(min_length=3, max_length=5000)
    order_id: int | None = None
    pos_sale_id: int | None = None          # a store / mobile-store receipt of this customer (Phase 3)


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


class StaffMessageIn(MessageIn):
    internal: bool = False


class TicketUpdateIn(BaseModel):
    status: TicketStatus | None = None
    assigned_user_id: int | None = None
    assign: bool = False          # true: set assigned_user_id (null = unassign)


class MessageOut(BaseModel):
    id: int
    author_type: str
    author_name: str | None
    body: str
    internal: bool
    created_at: datetime


class TicketOut(BaseModel):
    id: int
    reference: str
    category: TicketCategory
    subject: str
    status: TicketStatus
    order_id: int | None
    order_reference: str | None = None
    pos_sale_id: int | None = None
    receipt_number: str | None = None
    location_id: int | None
    assigned_user_id: int | None = None
    assigned_name: str | None = None
    customer_name: str | None = None
    created_at: datetime
    updated_at: datetime
    last_customer_message_at: datetime | None
    last_staff_message_at: datetime | None
    resolved_at: datetime | None
    closed_at: datetime | None


class TicketDetailOut(TicketOut):
    messages: list[MessageOut]


class OrderHistoryOut(BaseModel):
    status: str
    event: str
    at: datetime


class AssigneeOut(BaseModel):
    id: int
    full_name: str
    role: str
