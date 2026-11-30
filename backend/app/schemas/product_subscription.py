"""Schemas for Phase 2: Product Subscriptions & Recurring Delivery Plans."""
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class ProductSubItemIn(BaseModel):
    sku_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=100)


class ProductSubCreateIn(BaseModel):
    location_id: int = Field(gt=0)
    household_id: int | None = None
    delivery_address_id: int | None = None
    frequency: Literal["daily", "weekly", "fortnightly", "monthly"]
    delivery_day_of_week: int | None = Field(default=None, ge=0, le=6)
    delivery_day_of_month: int | None = Field(default=None, ge=1, le=28)
    preferred_time_window: str = Field(default="07:00-09:00", max_length=40)
    payment_method: Literal["cash_on_delivery", "prepaid_wallet", "online"] = "cash_on_delivery"
    allow_substitutions: bool = True
    notes: str | None = Field(default=None, max_length=500)
    start_date: date | None = None
    items: list[ProductSubItemIn] = Field(min_length=1)


class ProductSubUpdateIn(BaseModel):
    frequency: Literal["daily", "weekly", "fortnightly", "monthly"] | None = None
    delivery_day_of_week: int | None = Field(default=None, ge=0, le=6)
    delivery_day_of_month: int | None = Field(default=None, ge=1, le=28)
    preferred_time_window: str | None = Field(default=None, max_length=40)
    delivery_address_id: int | None = None
    allow_substitutions: bool | None = None
    notes: str | None = Field(default=None, max_length=500)
    items: list[ProductSubItemIn] | None = None


class ProductSubPauseIn(BaseModel):
    paused_until: date | None = None  # None = pause indefinitely until manual resume


class ProductSubSkipIn(BaseModel):
    delivery_date: date
    reason: str | None = Field(default=None, max_length=200)


class ProductSubItemOut(BaseModel):
    id: int
    sku_id: int
    sku_code: str
    product_name: str
    quantity: int
    estimated_unit_price: Decimal
    estimated_line_total: Decimal


class ScheduledDeliveryOut(BaseModel):
    id: int
    scheduled_date: date
    status: str
    skip_reason: str | None
    order_id: int | None
    order_reference: str | None
    failure_reason: str | None


class ProductSubOut(BaseModel):
    id: int
    customer_id: int
    customer_name: str
    household_id: int | None
    household_name: str | None
    location_id: int
    location_name: str
    status: str
    frequency: str
    delivery_day_of_week: int | None
    delivery_day_of_month: int | None
    preferred_time_window: str
    payment_method: str
    allow_substitutions: bool
    notes: str | None
    next_delivery_date: date | None
    paused_until: date | None
    items: list[ProductSubItemOut]
    estimated_subtotal: Decimal
    estimated_delivery_fee: Decimal
    estimated_grand_total: Decimal
    upcoming_deliveries: list[ScheduledDeliveryOut]
    created_at: datetime
    updated_at: datetime


class ProductSubSummaryOut(BaseModel):
    id: int
    customer_id: int
    customer_name: str
    household_id: int | None
    status: str
    frequency: str
    next_delivery_date: date | None
    item_count: int
    estimated_total: Decimal
    created_at: datetime


class SubscriptionCalendarEntryOut(BaseModel):
    date: date
    subscription_id: int
    customer_name: str
    status: str
    frequency: str
    preferred_time_window: str
    item_count: int
    estimated_total: Decimal
