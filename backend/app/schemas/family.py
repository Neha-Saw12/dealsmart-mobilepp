"""Schemas for Phase 2: Family Accounts & Household Shopping."""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class HouseholdCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    max_members: int = Field(default=10, ge=2, le=100)
    monthly_spending_limit: Decimal | None = Field(default=None, ge=0)
    require_approval_for_members: bool = False


class HouseholdUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    max_members: int | None = Field(default=None, ge=2, le=100)
    monthly_spending_limit: Decimal | None = Field(default=None, ge=0)
    require_approval_for_members: bool | None = None


class MemberUpdateIn(BaseModel):
    role: Literal["owner", "adult", "member", "teen"] | None = None
    nickname: str | None = Field(default=None, max_length=60)
    spending_limit: Decimal | None = Field(default=None, ge=0)
    can_checkout: bool | None = None
    can_manage_members: bool | None = None
    can_view_all_orders: bool | None = None


class HouseholdInviteIn(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    role: Literal["adult", "member", "teen"] = "member"


class AcceptInviteIn(BaseModel):
    invite_code: str = Field(min_length=10, max_length=64)


class HouseholdMemberOut(BaseModel):
    id: int
    customer_id: int
    full_name: str
    email: str
    phone: str | None
    role: str
    nickname: str | None
    spending_limit: Decimal | None
    can_checkout: bool
    can_manage_members: bool
    can_view_all_orders: bool
    status: str
    joined_at: datetime


class HouseholdInvitationOut(BaseModel):
    id: int
    household_id: int
    email: str
    role: str
    invite_code: str
    status: str
    expires_at: datetime
    created_at: datetime


class HouseholdOut(BaseModel):
    id: int
    name: str
    owner_id: int
    owner_name: str
    max_members: int
    member_count: int
    monthly_spending_limit: Decimal | None
    current_month_spent: Decimal
    require_approval_for_members: bool
    is_active: bool
    user_role: str
    created_at: datetime
    updated_at: datetime


class HouseholdDetailOut(HouseholdOut):
    members: list[HouseholdMemberOut]
    pending_invitations: list[HouseholdInvitationOut]


class SharedCartItemIn(BaseModel):
    sku_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)
    item_notes: str | None = Field(default=None, max_length=200)


class SharedCartItemUpdateIn(BaseModel):
    quantity: int = Field(gt=0, le=1000)
    item_notes: str | None = Field(default=None, max_length=200)


class SharedCartItemOut(BaseModel):
    id: int
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal
    added_by_id: int
    added_by_name: str
    item_notes: str | None
    status: str
    approved_by_id: int | None
    approved_by_name: str | None
    approved_at: datetime | None
    created_at: datetime


class SharedCartApprovalIn(BaseModel):
    status: Literal["approved", "rejected"]


class ShoppingListCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class ShoppingListItemCreateIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=200)
    quantity: int = Field(default=1, gt=0, le=1000)
    sku_id: int | None = None
    assigned_to_id: int | None = None


class ShoppingListItemOut(BaseModel):
    id: int
    list_id: int
    item_name: str
    quantity: int
    sku_id: int | None
    added_by_id: int
    added_by_name: str
    assigned_to_id: int | None
    assigned_to_name: str | None
    is_checked: bool
    checked_by_id: int | None
    checked_at: datetime | None
    created_at: datetime


class ShoppingListOut(BaseModel):
    id: int
    household_id: int
    name: str
    is_default: bool
    created_by_id: int
    items: list[ShoppingListItemOut]
    created_at: datetime
