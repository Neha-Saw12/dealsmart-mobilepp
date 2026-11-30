"""Phase 2: Product Subscriptions Service.

Scheduled recurring product deliveries for groceries and household essentials:
- Frequency support: Daily, Weekly, Fortnightly, Monthly
- Server-authoritative pricing and stock availability checks
- Delivery schedule generation & calendar
- Pause, resume, skip controls
- Safe order generation without silent unauthorized credit/mandate charges
- Automatic customer notifications and substitute suggestions
"""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.catalog import Product, Sku
from app.models.commerce import (
    BranchCommerceSettings, Customer, CustomerAddress, Order, OrderChannel, OrderItem,
    OrderStatus, PaymentMethod, PaymentStatus,
)
from app.models.customer_care import CustomerNotification
from app.models.family import Household
from app.models.inventory import InventoryBalance, MovementType
from app.models.product_subscription import (
    DeliveryScheduleStatus, ProductSubStatus, ProductSubscription, ProductSubscriptionDelivery,
    ProductSubscriptionItem, SubscriptionFrequency,
)
from app.services.inventory import MovementRequest, apply_movement, lock_balances


class SystemActor:
    def __init__(self, org_id: int):
        self.org_id = org_id
        self.id = None


class SubscriptionError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _next_date(frequency: SubscriptionFrequency, from_date: date, day_of_week: int | None = None,
               day_of_month: int | None = None) -> date:
    """Calculates next delivery date from a base date given frequency and preferences."""
    if frequency == SubscriptionFrequency.DAILY:
        return from_date + timedelta(days=1)
    elif frequency == SubscriptionFrequency.WEEKLY:
        dow = day_of_week if day_of_week is not None else from_date.weekday()
        days_ahead = (dow - from_date.weekday()) % 7
        if days_ahead <= 0:
            days_ahead += 7
        return from_date + timedelta(days=days_ahead)
    elif frequency == SubscriptionFrequency.FORTNIGHTLY:
        dow = day_of_week if day_of_week is not None else from_date.weekday()
        days_ahead = (dow - from_date.weekday()) % 7
        if days_ahead <= 0:
            days_ahead += 14
        else:
            days_ahead += 7
        return from_date + timedelta(days=days_ahead)
    elif frequency == SubscriptionFrequency.MONTHLY:
        dom = day_of_month if day_of_month is not None else min(from_date.day, 28)
        year = from_date.year + (1 if from_date.month == 12 else 0)
        month = 1 if from_date.month == 12 else from_date.month + 1
        return date(year, month, min(dom, 28))
    return from_date + timedelta(days=7)


def create_product_subscription(db: Session, customer: Customer, location_id: int,
                                frequency: str, items: list[dict],
                                household_id: int | None = None,
                                delivery_address_id: int | None = None,
                                delivery_day_of_week: int | None = None,
                                delivery_day_of_month: int | None = None,
                                preferred_time_window: str = "07:00-09:00",
                                payment_method: str = "cash_on_delivery",
                                allow_substitutions: bool = True,
                                notes: str | None = None,
                                start_date: date | None = None) -> ProductSubscription:
    if household_id:
        hh = db.get(Household, household_id)
        if not hh or hh.org_id != customer.org_id or not hh.is_active:
            raise SubscriptionError("Household not found", 404)

    # Validate address
    addr_snapshot = None
    if delivery_address_id:
        addr = db.get(CustomerAddress, delivery_address_id)
        if not addr or addr.customer_id != customer.id or addr.is_deleted:
            raise SubscriptionError("Delivery address not found", 404)
        addr_snapshot = {
            "recipient_name": addr.recipient_name,
            "phone": addr.phone,
            "line1": addr.line1,
            "line2": addr.line2,
            "city": addr.city,
            "state": addr.state,
            "postal_code": addr.postal_code,
        }

    freq = SubscriptionFrequency(frequency)
    base_date = start_date or date.today()
    next_d = _next_date(freq, base_date, delivery_day_of_week, delivery_day_of_month)

    sub = ProductSubscription(
        org_id=customer.org_id,
        customer_id=customer.id,
        household_id=household_id,
        location_id=location_id,
        delivery_address_id=delivery_address_id,
        delivery_address_snapshot=addr_snapshot,
        status=ProductSubStatus.ACTIVE,
        frequency=freq,
        delivery_day_of_week=delivery_day_of_week,
        delivery_day_of_month=delivery_day_of_month,
        preferred_time_window=preferred_time_window,
        payment_method=payment_method,
        allow_substitutions=allow_substitutions,
        notes=notes,
        next_delivery_date=next_d,
    )
    db.add(sub)
    db.flush()

    for item_data in items:
        sku = db.get(Sku, item_data["sku_id"])
        if not sku or not sku.is_active:
            raise SubscriptionError(f"SKU {item_data['sku_id']} is invalid or inactive", 400)
        sub_item = ProductSubscriptionItem(
            subscription_id=sub.id,
            sku_id=sku.id,
            quantity=item_data["quantity"],
            estimated_unit_price=sku.price,
        )
        db.add(sub_item)

    # Pre-generate first upcoming delivery schedule entry
    first_delivery = ProductSubscriptionDelivery(
        subscription_id=sub.id,
        scheduled_date=next_d,
        status=DeliveryScheduleStatus.SCHEDULED,
    )
    db.add(first_delivery)
    db.commit()
    db.refresh(sub)
    return sub


def pause_subscription(db: Session, subscription_id: int, customer: Customer, paused_until: date | None = None) -> ProductSubscription:
    sub = db.get(ProductSubscription, subscription_id)
    if not sub or sub.customer_id != customer.id:
        raise SubscriptionError("Subscription not found", 404)
    if sub.status == ProductSubStatus.CANCELLED:
        raise SubscriptionError("Cannot pause a cancelled subscription", 400)

    sub.status = ProductSubStatus.PAUSED
    sub.paused_until = paused_until
    db.commit()
    db.refresh(sub)
    return sub


def resume_subscription(db: Session, subscription_id: int, customer: Customer) -> ProductSubscription:
    sub = db.get(ProductSubscription, subscription_id)
    if not sub or sub.customer_id != customer.id:
        raise SubscriptionError("Subscription not found", 404)
    if sub.status != ProductSubStatus.PAUSED:
        raise SubscriptionError("Subscription is not paused", 400)

    sub.status = ProductSubStatus.ACTIVE
    sub.paused_until = None
    sub.next_delivery_date = _next_date(sub.frequency, date.today(), sub.delivery_day_of_week, sub.delivery_day_of_month)
    db.commit()
    db.refresh(sub)
    return sub


def skip_upcoming_delivery(db: Session, subscription_id: int, customer: Customer, delivery_date: date, reason: str | None = None) -> ProductSubscriptionDelivery:
    sub = db.get(ProductSubscription, subscription_id)
    if not sub or sub.customer_id != customer.id:
        raise SubscriptionError("Subscription not found", 404)

    # Look for existing scheduled run or create a skipped one
    delivery = db.scalar(
        select(ProductSubscriptionDelivery).where(
            ProductSubscriptionDelivery.subscription_id == sub.id,
            ProductSubscriptionDelivery.scheduled_date == delivery_date,
        )
    )
    if not delivery:
        delivery = ProductSubscriptionDelivery(
            subscription_id=sub.id,
            scheduled_date=delivery_date,
            status=DeliveryScheduleStatus.SKIPPED,
            skip_reason=reason or "Customer skipped",
        )
        db.add(delivery)
    else:
        delivery.status = DeliveryScheduleStatus.SKIPPED
        delivery.skip_reason = reason or "Customer skipped"

    # Advance next delivery date if we skipped the immediate next one
    if sub.next_delivery_date == delivery_date:
        sub.next_delivery_date = _next_date(sub.frequency, delivery_date, sub.delivery_day_of_week, sub.delivery_day_of_month)

    db.commit()
    db.refresh(delivery)
    return delivery


def cancel_subscription(db: Session, subscription_id: int, customer: Customer) -> ProductSubscription:
    sub = db.get(ProductSubscription, subscription_id)
    if not sub or sub.customer_id != customer.id:
        raise SubscriptionError("Subscription not found", 404)

    sub.status = ProductSubStatus.CANCELLED
    # Cancel future scheduled entries
    future_deliveries = db.scalars(
        select(ProductSubscriptionDelivery).where(
            ProductSubscriptionDelivery.subscription_id == sub.id,
            ProductSubscriptionDelivery.status == DeliveryScheduleStatus.SCHEDULED,
            ProductSubscriptionDelivery.scheduled_date >= date.today(),
        )
    ).all()
    for d in future_deliveries:
        d.status = DeliveryScheduleStatus.CANCELLED

    db.commit()
    db.refresh(sub)
    return sub


def update_product_subscription(
    db: Session,
    subscription_id: int,
    customer: Customer,
    frequency: str | None = None,
    delivery_day_of_week: int | None = None,
    delivery_day_of_month: int | None = None,
    preferred_time_window: str | None = None,
    delivery_address_id: int | None = None,
    allow_substitutions: bool | None = None,
    notes: str | None = None,
    items: list[dict] | None = None,
) -> ProductSubscription:
    sub = db.get(ProductSubscription, subscription_id)
    if not sub or sub.customer_id != customer.id:
        raise SubscriptionError("Subscription not found", 404)
    if sub.status == ProductSubStatus.CANCELLED:
        raise SubscriptionError("Cannot update a cancelled subscription", 400)

    if frequency is not None:
        sub.frequency = SubscriptionFrequency(frequency)
    if delivery_day_of_week is not None:
        sub.delivery_day_of_week = delivery_day_of_week
    if delivery_day_of_month is not None:
        sub.delivery_day_of_month = delivery_day_of_month
    if preferred_time_window is not None:
        sub.preferred_time_window = preferred_time_window
    if allow_substitutions is not None:
        sub.allow_substitutions = allow_substitutions
    if notes is not None:
        sub.notes = notes

    if delivery_address_id is not None:
        addr = db.get(CustomerAddress, delivery_address_id)
        if not addr or addr.customer_id != customer.id or addr.is_deleted:
            raise SubscriptionError("Delivery address not found", 404)
        sub.delivery_address_id = delivery_address_id
        sub.delivery_address_snapshot = {
            "recipient_name": addr.recipient_name,
            "phone": addr.phone,
            "line1": addr.line1,
            "line2": addr.line2,
            "city": addr.city,
            "state": addr.state,
            "postal_code": addr.postal_code,
        }

    if items is not None:
        if not items:
            raise SubscriptionError("Subscription must have at least one item", 400)
        for existing in list(sub.items):
            db.delete(existing)
        db.flush()
        for item_data in items:
            sku = db.get(Sku, item_data["sku_id"])
            if not sku or not sku.is_active:
                raise SubscriptionError(f"SKU {item_data['sku_id']} is invalid or inactive", 400)
            sub_item = ProductSubscriptionItem(
                subscription_id=sub.id,
                sku_id=sku.id,
                quantity=item_data["quantity"],
                estimated_unit_price=sku.price,
            )
            db.add(sub_item)

    if frequency is not None or delivery_day_of_week is not None or delivery_day_of_month is not None:
        sub.next_delivery_date = _next_date(sub.frequency, date.today(), sub.delivery_day_of_week, sub.delivery_day_of_month)

    db.commit()
    db.refresh(sub)
    return sub


def get_upcoming_calendar(db: Session, customer: Customer, days_ahead: int = 30) -> list[dict]:
    """Computes delivery calendar of all active subscriptions for the next N days."""
    subs = db.scalars(
        select(ProductSubscription).where(
            ProductSubscription.customer_id == customer.id,
            ProductSubscription.status == ProductSubStatus.ACTIVE,
        )
    ).all()

    today = date.today()
    cutoff = today + timedelta(days=days_ahead)
    calendar = []

    for sub in subs:
        recorded = {
            d.scheduled_date: d for d in db.scalars(
                select(ProductSubscriptionDelivery).where(
                    ProductSubscriptionDelivery.subscription_id == sub.id,
                    ProductSubscriptionDelivery.scheduled_date >= today,
                    ProductSubscriptionDelivery.scheduled_date <= cutoff,
                )
            ).all()
        }

        possible_starts = [d for d in recorded.keys() if d >= today]
        if sub.next_delivery_date and sub.next_delivery_date >= today:
            possible_starts.append(sub.next_delivery_date)
        start_d = min(possible_starts) if possible_starts else _next_date(sub.frequency, today, sub.delivery_day_of_week, sub.delivery_day_of_month)

        cur_d = start_d
        item_count = sum(i.quantity for i in sub.items)
        estimated_total = sum(i.quantity * i.estimated_unit_price for i in sub.items)

        visited = set()
        while cur_d <= cutoff:
            visited.add(cur_d)
            deliv = recorded.get(cur_d)
            st = deliv.status.value if deliv else "scheduled"
            calendar.append({
                "date": cur_d,
                "subscription_id": sub.id,
                "customer_name": customer.full_name,
                "status": st,
                "frequency": sub.frequency.value,
                "preferred_time_window": sub.preferred_time_window,
                "item_count": item_count,
                "estimated_total": estimated_total,
            })
            cur_d = _next_date(sub.frequency, cur_d, sub.delivery_day_of_week, sub.delivery_day_of_month)

        for d_date, deliv in recorded.items():
            if d_date not in visited and d_date <= cutoff:
                calendar.append({
                    "date": d_date,
                    "subscription_id": sub.id,
                    "customer_name": customer.full_name,
                    "status": deliv.status.value,
                    "frequency": sub.frequency.value,
                    "preferred_time_window": sub.preferred_time_window,
                    "item_count": item_count,
                    "estimated_total": estimated_total,
                })

    calendar.sort(key=lambda x: x["date"])
    return calendar


def execute_subscription_delivery(db: Session, subscription_id: int, delivery_date: date) -> Order:
    """Server-authoritative execution of a scheduled subscription delivery.

    1. Checks inventory availability at branch
    2. Recalculates exact prices and taxes using server catalog
    3. Reserves stock via apply_movement(MovementType.RESERVE)
    4. Creates Order with subscription linkage
    5. Marks scheduled delivery as ORDER_CREATED
    """
    sub = db.get(ProductSubscription, subscription_id)
    if not sub or sub.status != ProductSubStatus.ACTIVE:
        raise SubscriptionError("Subscription is not active", 400)

    # Find or create delivery record
    delivery = db.scalar(
        select(ProductSubscriptionDelivery).where(
            ProductSubscriptionDelivery.subscription_id == sub.id,
            ProductSubscriptionDelivery.scheduled_date == delivery_date,
        )
    )
    if delivery and delivery.status in (DeliveryScheduleStatus.ORDER_CREATED, DeliveryScheduleStatus.SKIPPED):
        raise SubscriptionError(f"Delivery on {delivery_date} already handled: {delivery.status}", 409)

    branch_settings = db.scalar(select(BranchCommerceSettings).where(BranchCommerceSettings.location_id == sub.location_id))
    prices_include_tax = branch_settings.prices_include_tax if branch_settings else False
    delivery_fee = branch_settings.delivery_fee if (branch_settings and branch_settings.delivery_fee) else Decimal("0.00")

    subtotal = Decimal("0.00")
    tax_total = Decimal("0.00")
    order_items_data = []

    for item in sub.items:
        sku = db.get(Sku, item.sku_id)
        if not sku or not sku.is_active:
            raise SubscriptionError(f"SKU {item.sku_id} is inactive", 400)
        product = db.get(Product, sku.product_id)

        # Check stock balance
        bal = db.scalar(select(InventoryBalance).where(InventoryBalance.location_id == sub.location_id, InventoryBalance.sku_id == sku.id))
        available = (bal.on_hand - bal.reserved) if bal else 0

        # Substitution handling
        chosen_sku = sku
        chosen_qty = item.quantity
        if available < item.quantity and sub.allow_substitutions:
            # Look for another active sku of same product with available stock
            substitute = db.scalar(
                select(Sku)
                .join(InventoryBalance, InventoryBalance.sku_id == Sku.id)
                .where(
                    Sku.product_id == sku.product_id,
                    Sku.id != sku.id,
                    Sku.is_active.is_(True),
                    (InventoryBalance.on_hand - InventoryBalance.reserved) >= item.quantity,
                    InventoryBalance.location_id == sub.location_id,
                )
            )
            if substitute:
                chosen_sku = substitute

        tax_rate = product.tax_rate_pct if product else Decimal("5.00")
        line_price = chosen_sku.price
        line_sub = (line_price * chosen_qty).quantize(Decimal("0.01"))
        line_tax = (line_sub * tax_rate / Decimal("100")).quantize(Decimal("0.01"))

        subtotal += line_sub
        tax_total += line_tax

        order_items_data.append({
            "sku_id": chosen_sku.id,
            "sku_code": chosen_sku.code,
            "product_name": product.name if product else chosen_sku.code,
            "quantity": chosen_qty,
            "unit_price": line_price,
            "tax_rate_pct": tax_rate,
            "line_subtotal": line_sub,
            "line_tax": line_tax,
            "line_discount": Decimal("0.00"),
            "line_total": line_sub + (Decimal("0.00") if prices_include_tax else line_tax),
            "attributed_customer_id": sub.customer_id,
            "item_notes": "Subscription recurring item",
        })

    grand_total = subtotal + (Decimal("0.00") if prices_include_tax else tax_total) + delivery_fee
    order_ref = f"ORD-SUB-{sub.id}-{delivery_date.strftime('%Y%m%d')}"
    idempotency_key = f"sub:{sub.id}:delivery:{delivery_date.isoformat()}"

    order = Order(
        org_id=sub.org_id,
        customer_id=sub.customer_id,
        household_id=sub.household_id,
        subscription_id=sub.id,
        reference=order_ref,
        channel=OrderChannel.ONLINE,
        location_id=sub.location_id,
        fulfillment_type="delivery",
        delivery_address=sub.delivery_address_snapshot,
        subtotal=subtotal,
        tax_total=tax_total,
        discount_total=Decimal("0.00"),
        delivery_fee=delivery_fee,
        grand_total=grand_total,
        currency="INR",
        prices_include_tax=prices_include_tax,
        payment_method=PaymentMethod.CASH_ON_DELIVERY if sub.payment_method == "cash_on_delivery" else PaymentMethod.ONLINE,
        payment_status=PaymentStatus.PENDING,
        status=OrderStatus.PLACED,
        reservation_state="reserved",
        idempotency_key=idempotency_key,
    )
    db.add(order)
    db.flush()

    # Add items & reserve stock
    actor = SystemActor(org_id=sub.org_id)
    lock_balances(db, sub.org_id, {(sub.location_id, oi["sku_id"]) for oi in order_items_data})
    for oi in order_items_data:
        order_item = OrderItem(order_id=order.id, **oi)
        db.add(order_item)
        apply_movement(
            db,
            actor,
            MovementRequest(
                location_id=sub.location_id,
                sku_id=oi["sku_id"],
                type=MovementType.RESERVE,
                reserved_delta=oi["quantity"],
                reference_type="customer_order",
                reference_id=str(order.id),
            ),
            f"suborder:{order.id}:reserve:{oi['sku_id']}",
        )

    # Record delivery completion
    if not delivery:
        delivery = ProductSubscriptionDelivery(
            subscription_id=sub.id,
            scheduled_date=delivery_date,
            status=DeliveryScheduleStatus.ORDER_CREATED,
            order_id=order.id,
        )
        db.add(delivery)
    else:
        delivery.status = DeliveryScheduleStatus.ORDER_CREATED
        delivery.order_id = order.id

    # Update next delivery date
    sub.next_delivery_date = _next_date(sub.frequency, delivery_date, sub.delivery_day_of_week, sub.delivery_day_of_month)

    # Send in-app notification
    notif = CustomerNotification(
        org_id=sub.org_id,
        customer_id=sub.customer_id,
        kind="subscription_delivery_scheduled",
        title="Subscription Delivery Scheduled",
        body=f"Your scheduled order {order.reference} for ₹{grand_total} has been confirmed.",
        data={"order_id": order.id, "subscription_id": sub.id},
        dedup_key=f"sub_delivery_notif:{sub.id}:{delivery_date.isoformat()}",
    )
    db.add(notif)
    db.commit()
    db.refresh(order)
    return order
