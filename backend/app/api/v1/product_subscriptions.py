"""Phase 2: Product Subscriptions API Router."""
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.commerce import current_customer
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm
from app.models.catalog import Product, Sku
from app.models.commerce import BranchCommerceSettings, Customer, Order
from app.models.family import Household
from app.models.location import Location
from app.models.org import User
from app.models.product_subscription import (
    DeliveryScheduleStatus, ProductSubStatus, ProductSubscription, ProductSubscriptionDelivery,
)
from app.schemas.product_subscription import (
    ProductSubCreateIn, ProductSubItemOut, ProductSubOut, ProductSubPauseIn, ProductSubSkipIn,
    ProductSubSummaryOut, ProductSubUpdateIn, ScheduledDeliveryOut, SubscriptionCalendarEntryOut,
)
from app.services import product_subscriptions as svc

customer_subs = APIRouter(prefix="/customer/product-subscriptions", tags=["Customer Product Subscriptions"])
admin_subs = APIRouter(prefix="/subscriptions/products", tags=["Staff Product Subscriptions"])


def _sub_out(db: Session, s: ProductSubscription) -> ProductSubOut:
    c = db.get(Customer, s.customer_id)
    hh = db.get(Household, s.household_id) if s.household_id else None
    loc = db.get(Location, s.location_id)

    items_out = []
    subtotal = Decimal("0.00")
    for item in s.items:
        sku = db.get(Sku, item.sku_id)
        prod = db.get(Product, sku.product_id) if sku else None
        pname = prod.name if prod else (sku.code if sku else "")
        line_tot = item.estimated_unit_price * item.quantity
        subtotal += line_tot
        items_out.append(ProductSubItemOut(
            id=item.id,
            sku_id=item.sku_id,
            sku_code=sku.code if sku else "",
            product_name=pname,
            quantity=item.quantity,
            estimated_unit_price=item.estimated_unit_price,
            estimated_line_total=line_tot,
        ))

    branch_settings = db.scalar(select(BranchCommerceSettings).where(BranchCommerceSettings.location_id == s.location_id))
    del_fee = branch_settings.delivery_fee if (branch_settings and branch_settings.delivery_fee) else Decimal("0.00")

    deliveries_out = []
    for d in s.deliveries:
        order_ref = None
        if d.order_id:
            order = db.get(Order, d.order_id)
            if order:
                order_ref = order.reference
        deliveries_out.append(ScheduledDeliveryOut(
            id=d.id,
            scheduled_date=d.scheduled_date,
            status=d.status.value,
            skip_reason=d.skip_reason,
            order_id=d.order_id,
            order_reference=order_ref,
            failure_reason=d.failure_reason,
        ))

    return ProductSubOut(
        id=s.id,
        customer_id=s.customer_id,
        customer_name=c.full_name if c else "Customer",
        household_id=s.household_id,
        household_name=hh.name if hh else None,
        location_id=s.location_id,
        location_name=loc.name if loc else "",
        status=s.status.value,
        frequency=s.frequency.value,
        delivery_day_of_week=s.delivery_day_of_week,
        delivery_day_of_month=s.delivery_day_of_month,
        preferred_time_window=s.preferred_time_window,
        payment_method=s.payment_method,
        allow_substitutions=s.allow_substitutions,
        notes=s.notes,
        next_delivery_date=s.next_delivery_date,
        paused_until=s.paused_until,
        items=items_out,
        estimated_subtotal=subtotal,
        estimated_delivery_fee=del_fee,
        estimated_grand_total=subtotal + del_fee,
        upcoming_deliveries=deliveries_out,
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


# --- Customer Endpoints ---

@customer_subs.post("", response_model=ProductSubOut, status_code=status.HTTP_201_CREATED)
def create_subscription(body: ProductSubCreateIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        sub = svc.create_product_subscription(
            db, customer, body.location_id, body.frequency,
            [i.model_dump() for i in body.items],
            household_id=body.household_id,
            delivery_address_id=body.delivery_address_id,
            delivery_day_of_week=body.delivery_day_of_week,
            delivery_day_of_month=body.delivery_day_of_month,
            preferred_time_window=body.preferred_time_window,
            payment_method=body.payment_method,
            allow_substitutions=body.allow_substitutions,
            notes=body.notes,
            start_date=body.start_date,
        )
        return _sub_out(db, sub)
    except svc.SubscriptionError as e:
        raise HTTPException(e.status_code, e.message)


@customer_subs.get("", response_model=list[ProductSubSummaryOut])
def list_subscriptions(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    subs = db.scalars(
        select(ProductSubscription).where(
            ProductSubscription.customer_id == customer.id,
        ).order_by(ProductSubscription.created_at.desc())
    ).all()

    out = []
    for s in subs:
        tot = sum(i.quantity * i.estimated_unit_price for i in s.items)
        out.append(ProductSubSummaryOut(
            id=s.id,
            customer_id=s.customer_id,
            customer_name=customer.full_name,
            household_id=s.household_id,
            status=s.status.value,
            frequency=s.frequency.value,
            next_delivery_date=s.next_delivery_date,
            item_count=sum(i.quantity for i in s.items),
            estimated_total=tot,
            created_at=s.created_at,
        ))
    return out


@customer_subs.get("/calendar", response_model=list[SubscriptionCalendarEntryOut])
def get_calendar(days: int = Query(default=30, ge=7, le=90), customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    cal = svc.get_upcoming_calendar(db, customer, days_ahead=days)
    return [SubscriptionCalendarEntryOut(**c) for c in cal]


@customer_subs.get("/{id}", response_model=ProductSubOut)
def get_subscription(id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    sub = db.get(ProductSubscription, id)
    if not sub or sub.customer_id != customer.id:
        raise HTTPException(404, "Subscription not found")
    return _sub_out(db, sub)


@customer_subs.patch("/{id}", response_model=ProductSubOut)
def update_subscription(id: int, body: ProductSubUpdateIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        items_dict = [i.model_dump() for i in body.items] if body.items is not None else None
        sub = svc.update_product_subscription(
            db, id, customer,
            frequency=body.frequency,
            delivery_day_of_week=body.delivery_day_of_week,
            delivery_day_of_month=body.delivery_day_of_month,
            preferred_time_window=body.preferred_time_window,
            delivery_address_id=body.delivery_address_id,
            allow_substitutions=body.allow_substitutions,
            notes=body.notes,
            items=items_dict,
        )
        return _sub_out(db, sub)
    except svc.SubscriptionError as e:
        raise HTTPException(e.status_code, e.message)


@customer_subs.post("/{id}/pause", response_model=ProductSubOut)
def pause_subscription(id: int, body: ProductSubPauseIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        sub = svc.pause_subscription(db, id, customer, body.paused_until)
        return _sub_out(db, sub)
    except svc.SubscriptionError as e:
        raise HTTPException(e.status_code, e.message)


@customer_subs.post("/{id}/resume", response_model=ProductSubOut)
def resume_subscription(id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        sub = svc.resume_subscription(db, id, customer)
        return _sub_out(db, sub)
    except svc.SubscriptionError as e:
        raise HTTPException(e.status_code, e.message)


@customer_subs.post("/{id}/skip", response_model=ScheduledDeliveryOut)
def skip_delivery(id: int, body: ProductSubSkipIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        deliv = svc.skip_upcoming_delivery(db, id, customer, body.delivery_date, body.reason)
        return ScheduledDeliveryOut(
            id=deliv.id,
            scheduled_date=deliv.scheduled_date,
            status=deliv.status.value,
            skip_reason=deliv.skip_reason,
            order_id=deliv.order_id,
            order_reference=None,
            failure_reason=deliv.failure_reason,
        )
    except svc.SubscriptionError as e:
        raise HTTPException(e.status_code, e.message)


@customer_subs.delete("/{id}", response_model=ProductSubOut)
def cancel_subscription(id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        sub = svc.cancel_subscription(db, id, customer)
        return _sub_out(db, sub)
    except svc.SubscriptionError as e:
        raise HTTPException(e.status_code, e.message)


# --- Staff Endpoints ---

@admin_subs.post("/{id}/deliver", response_model=dict)
def trigger_subscription_delivery(id: int, delivery_date: date | None = None,
                                  user: User = Depends(require_permission(Perm.SUBSCRIPTIONS_MANAGE)),
                                  db: Session = Depends(get_db)):
    try:
        d_date = delivery_date or date.today()
        order = svc.execute_subscription_delivery(db, id, d_date)
        return {
            "success": True,
            "order_id": order.id,
            "order_reference": order.reference,
            "delivery_date": str(d_date),
            "grand_total": str(order.grand_total),
        }
    except svc.SubscriptionError as e:
        raise HTTPException(e.status_code, e.message)


@admin_subs.get("/report", response_model=dict)
def get_subscription_report(user: User = Depends(require_permission(Perm.SUBSCRIPTIONS_READ)), db: Session = Depends(get_db)):
    active_count = db.scalar(
        select(func.count(ProductSubscription.id)).where(
            ProductSubscription.org_id == user.org_id,
            ProductSubscription.status == ProductSubStatus.ACTIVE,
        )
    ) or 0
    paused_count = db.scalar(
        select(func.count(ProductSubscription.id)).where(
            ProductSubscription.org_id == user.org_id,
            ProductSubscription.status == ProductSubStatus.PAUSED,
        )
    ) or 0
    total_deliveries = db.scalar(
        select(func.count(ProductSubscriptionDelivery.id))
        .join(ProductSubscription, ProductSubscription.id == ProductSubscriptionDelivery.subscription_id)
        .where(ProductSubscription.org_id == user.org_id, ProductSubscriptionDelivery.status == DeliveryScheduleStatus.ORDER_CREATED)
    ) or 0

    return {
        "active_subscriptions": active_count,
        "paused_subscriptions": paused_count,
        "completed_deliveries": total_deliveries,
        "supported_frequencies": ["daily", "weekly", "fortnightly", "monthly"],
    }
