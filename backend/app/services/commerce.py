"""Phase 7A commerce: customers, public catalog, cart, checkout quote, orders, fulfillment, cancellation, payments.

Inventory: orders reuse services.inventory.apply_movement (row locks, non-negative checks, idempotency keys, ledger):
  place    -> RESERVE          at the branch   (reserved += q)
  cancel / expire -> RELEASE   (reserved -= q)
  handover -> ORDER_FULFILLED  (on_hand -= q, reserved -= q)  at dispatch (delivery) or collection (pickup)
All with reference_type="customer_order", so they never touch transfer reservations' accounting, while sharing the
same `available = on_hand - reserved` (transfers cannot take stock already promised to customers, and vice versa).
"""
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, has_permission
from app.models import (
    BranchCommerceSettings, Cart, CartItem, Category, Customer, CustomerAddress, FulfillmentType,
    InventoryBalance, Location, LocationType, MovementType, Order, OrderChannel, OrderException, OrderExceptionKind,
    OrderItem, OrderStatus, OrderStatusEvent, PaymentMethod, PaymentStatus, Product, ProductStatus, Sku,
    User,
)
from app.models.common import utcnow
from app.services import audit
from app.services.inventory import InventoryError, MovementRequest, apply_movement, lock_balances
from app.services.transfers import TransferError

REF = "customer_order"
CENT = Decimal("0.01")
O = OrderStatus  # noqa: E741 (established alias)
STAFF_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    O.PLACED: {O.CONFIRMED}, O.CONFIRMED: {O.PICKING}, O.PICKING: {O.PACKED}, O.PACKED: {O.READY_FOR_DISPATCH},
    O.READY_FOR_DISPATCH: {O.DISPATCHED, O.DELIVERED}, O.DISPATCHED: {O.OUT_FOR_DELIVERY},
    O.OUT_FOR_DELIVERY: {O.DELIVERED},
}
PRE_DISPATCH = (O.PLACED, O.CONFIRMED, O.PICKING, O.PACKED, O.READY_FOR_DISPATCH)
CUSTOMER_CANCELLABLE = (O.PLACED, O.CONFIRMED)
EXCEPTION_FROM = (O.CONFIRMED, O.PICKING, O.PACKED, O.READY_FOR_DISPATCH, O.DISPATCHED, O.OUT_FOR_DELIVERY)


@dataclass(frozen=True)
class SystemActor:
    """Ledger/audit actor for customer- or system-initiated movements (no staff user)."""
    org_id: int
    id: None = None


def money(v: Decimal) -> Decimal:
    return v.quantize(CENT, rounding=ROUND_HALF_UP)


# --- catalog ----------------------------------------------------------------------------------------------

def sellable_branches(db: Session, org_id: int):
    return select(Location).join(BranchCommerceSettings, BranchCommerceSettings.location_id == Location.id).where(
        Location.org_id == org_id, Location.type == LocationType.BRANCH, Location.is_active,
        BranchCommerceSettings.online_orders_enabled)


def sellable_branch(db: Session, org_id: int, location_id: int | None) -> tuple[Location, BranchCommerceSettings]:
    if location_id is None:
        raise TransferError(422, "Choose a store (fulfillment location) first")
    loc = db.scalar(sellable_branches(db, org_id).where(Location.id == location_id))
    if loc is None:
        raise TransferError(422, "This store does not take online orders")
    s = db.scalar(select(BranchCommerceSettings).where(BranchCommerceSettings.location_id == loc.id))
    return loc, s


def hidden_categories_select(org_id: int):
    """Inactive categories and their descendants (product management): hidden from the shop with their products."""
    from app.services.catalog import hidden_category_ids
    cte = hidden_category_ids(org_id)
    return select(cte.c.id)


def sellable_skus_stmt(org_id: int):
    return select(Sku, Product).join(Product, Product.id == Sku.product_id).where(
        Sku.org_id == org_id, Sku.is_active, Sku.price > 0, Product.status == ProductStatus.ACTIVE, Product.is_visible,
        Product.category_id.not_in(hidden_categories_select(org_id)))


def availability(db: Session, location_id: int, sku_ids: list[int]) -> dict[int, int]:
    """Internal: available units per SKU (never returned to customers)."""
    rows = db.execute(select(InventoryBalance.sku_id, InventoryBalance.on_hand - InventoryBalance.reserved).where(
        InventoryBalance.location_id == location_id, InventoryBalance.sku_id.in_(sku_ids))).all()
    return dict(rows)


def stock_label(available: int, wanted: int = 1) -> str:
    return "available" if available >= wanted else "insufficient" if available > 0 else "out_of_stock"


def category_ids_with_children(db: Session, org_id: int, category_id: int) -> set[int]:
    cats = db.execute(select(Category.id, Category.parent_id).where(Category.org_id == org_id)).all()
    out, frontier = {category_id}, {category_id}
    while frontier:
        frontier = {cid for cid, parent in cats if parent in frontier} - out
        out |= frontier
    return out


# --- pricing -------------------------------------------------------------------------------------------------

def price_lines(db: Session, org_id: int, location_id: int, s: BranchCommerceSettings, items: list[tuple[int, int]]) -> list[dict]:
    """Authoritative line pricing (Decimal, half-up to 0.01 per line) + availability labels."""
    ids = [sid for sid, _ in items]
    found = {sku.id: (sku, p) for sku, p in db.execute(sellable_skus_stmt(org_id).where(Sku.id.in_(ids))).all()}
    avail = availability(db, location_id, ids)
    prod_ids = [p.id for _, p in found.values()]
    from app.models.pharmacy import MedicineMetadata
    meds = {m.product_id: m for m in db.scalars(select(MedicineMetadata).where(MedicineMetadata.product_id.in_(prod_ids))).all()} if prod_ids else {}
    from app.models import ProductImage
    from app.services.media import public_url
    images = {}
    if prod_ids:
        for img in db.scalars(select(ProductImage).where(ProductImage.product_id.in_(prod_ids))
                             .order_by(ProductImage.is_primary.desc(), ProductImage.sort_order, ProductImage.id)):
            images.setdefault(img.product_id, public_url(img.thumb_key or img.storage_key))
    lines = []
    for sku_id, qty in items:
        if sku_id not in found:
            lines.append({"sku_id": sku_id, "quantity": qty, "status": "unavailable", "sellable": False, "image_url": None, "product_id": None})
            continue
        sku, prod = found[sku_id]
        img_url = images.get(prod.id)
        med = meds.get(prod.id)
        if med:
            if med.is_restricted:
                lines.append({"sku_id": sku.id, "sku_code": sku.code, "product_id": prod.id, "product_name": prod.name,
                              "image_url": img_url, "quantity": qty,
                              "status": "prohibited_substance", "sellable": False})
                continue
            if med.is_recalled:
                lines.append({"sku_id": sku.id, "sku_code": sku.code, "product_id": prod.id, "product_name": prod.name,
                              "image_url": img_url, "quantity": qty,
                              "status": "recalled_medicine", "sellable": False})
                continue
            if med.rx_required:
                lines.append({"sku_id": sku.id, "sku_code": sku.code, "product_id": prod.id, "product_name": prod.name,
                              "image_url": img_url, "quantity": qty,
                              "status": "prescription_required_use_pharmacy_checkout", "sellable": False})
                continue
        rate = Decimal(prod.tax_rate_pct) / 100
        gross = money(Decimal(sku.price) * qty)
        if s.prices_include_tax:
            tax = money(gross - gross / (1 + rate))
            total = gross
        else:
            tax = money(gross * rate)
            total = gross + tax
        lines.append({"sku_id": sku.id, "sku_code": sku.code, "product_id": prod.id, "product_name": prod.name,
                      "image_url": img_url, "quantity": qty,
                      "unit_price": money(Decimal(sku.price)), "tax_rate_pct": Decimal(prod.tax_rate_pct),
                      "line_subtotal": gross, "line_tax": tax, "line_discount": Decimal("0.00"), "line_total": total,
                      "status": stock_label(avail.get(sku.id, 0), qty), "sellable": True})
    return lines


PROMO_RULES = {
    "WELCOME50": {"type": "flat", "amount": Decimal("50.00"), "min_order": Decimal("199.00"), "title": "Flat ₹50 OFF", "description": "Flat ₹50 off on orders of ₹199 or more"},
    "DEAL10": {"type": "percent", "pct": Decimal("10.00"), "max_discount": Decimal("100.00"), "min_order": Decimal("299.00"), "title": "10% OFF up to ₹100", "description": "10% off up to ₹100 on orders of ₹299 or more"},
    "FREESHIP": {"type": "delivery", "min_order": Decimal("149.00"), "title": "Free Delivery", "description": "Free home delivery on orders of ₹149 or more"},
    "SUPER100": {"type": "flat", "amount": Decimal("100.00"), "min_order": Decimal("499.00"), "title": "Flat ₹100 OFF", "description": "Flat ₹100 off on orders of ₹499 or more"},
    "FESTIVE20": {"type": "percent", "pct": Decimal("20.00"), "max_discount": Decimal("200.00"), "min_order": Decimal("799.00"), "title": "20% Mega Savings", "description": "20% off up to ₹200 on orders of ₹799 or more"},
}


def evaluate_coupon(code: str, subtotal: Decimal, delivery_fee: Decimal) -> dict:
    c = (code or "").strip().upper()
    rule = PROMO_RULES.get(c)
    if not rule:
        return {"valid": False, "code": c, "message": f"Coupon '{code}' is invalid or expired"}
    if subtotal < rule["min_order"]:
        short = money(rule["min_order"] - subtotal)
        return {"valid": False, "code": c, "message": f"Add ₹{short} more to apply {c} (min order ₹{money(rule['min_order'])})"}

    discount = Decimal("0.00")
    waive_fee = False
    if rule["type"] == "flat":
        discount = min(rule["amount"], subtotal)
    elif rule["type"] == "percent":
        calc = (subtotal * rule["pct"] / Decimal("100.00")).quantize(Decimal("0.01"))
        discount = min(calc, rule.get("max_discount", calc), subtotal)
    elif rule["type"] == "delivery":
        waive_fee = True
        discount = Decimal("0.00")

    return {
        "valid": True,
        "code": c,
        "title": rule["title"],
        "description": rule["description"],
        "discount": str(money(discount)),
        "waive_delivery_fee": waive_fee,
    }


def totals(lines: list[dict], fee: Decimal, discount: Decimal = Decimal("0.00")) -> dict:
    sub = sum((ln["line_subtotal"] for ln in lines if ln["sellable"]), Decimal("0.00"))
    tax = sum((ln["line_tax"] for ln in lines if ln["sellable"]), Decimal("0.00"))
    lt = sum((ln["line_total"] for ln in lines if ln["sellable"]), Decimal("0.00"))
    disc = min(discount, lt)
    gt = max(Decimal("0.00"), lt - disc + fee)
    return {"subtotal": money(sub), "tax_total": money(tax), "discount_total": money(disc),
            "delivery_fee": money(fee), "grand_total": money(gt)}


# --- cart -----------------------------------------------------------------------------------------------------

def get_cart(db: Session, c: Customer, lock: bool = False) -> Cart:
    stmt = select(Cart).where(Cart.customer_id == c.id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    cart = db.scalar(stmt)
    if cart is None:
        cart = Cart(org_id=c.org_id, customer_id=c.id)
        db.add(cart)
        try:
            with db.begin_nested():
                db.flush()
        except IntegrityError:
            cart = db.scalar(stmt)
    return cart


def set_cart_location(db: Session, c: Customer, location_id: int) -> Cart:
    sellable_branch(db, c.org_id, location_id)
    cart = get_cart(db, c, lock=True)
    cart.location_id = location_id
    return cart


def put_item(db: Session, c: Customer, sku_id: int, quantity: int, add: bool) -> Cart:
    if not 1 <= quantity <= 1000:
        raise TransferError(422, "Quantity must be between 1 and 1000")
    cart = get_cart(db, c, lock=True)
    loc, _ = sellable_branch(db, c.org_id, cart.location_id)
    if db.execute(sellable_skus_stmt(c.org_id).where(Sku.id == sku_id)).first() is None:
        raise TransferError(404, "Product not available for sale")
    item = next((i for i in cart.items if i.sku_id == sku_id), None)
    new_qty = (item.quantity if item and add else 0) + quantity if add else quantity
    if not 1 <= new_qty <= 1000:
        raise TransferError(422, "Quantity must be between 1 and 1000")
    if availability(db, loc.id, [sku_id]).get(sku_id, 0) <= 0:
        raise TransferError(409, "This product is out of stock at the selected store")
    if item is None:
        if not add:
            raise TransferError(404, "Item is not in the cart")
        cart.items.append(CartItem(sku_id=sku_id, quantity=new_qty))
    else:
        item.quantity = new_qty
    return cart


def remove_item(db: Session, c: Customer, sku_id: int) -> Cart:
    cart = get_cart(db, c, lock=True)
    item = next((i for i in cart.items if i.sku_id == sku_id), None)
    if item is None:
        raise TransferError(404, "Item is not in the cart")
    cart.items.remove(item)
    return cart


def clear_cart(db: Session, c: Customer) -> Cart:
    cart = get_cart(db, c, lock=True)
    cart.items.clear()
    return cart


def cart_view(db: Session, cart: Cart) -> dict:
    out = {"location_id": cart.location_id, "items": [], "estimate": None, "notice": "Prices are estimates until checkout."}
    if not cart.items:
        return out
    if cart.location_id is None:
        skus = {s.id: (s, p) for s, p in db.execute(sellable_skus_stmt(cart.org_id).where(Sku.id.in_([i.sku_id for i in cart.items]))).all()}
        from app.models import ProductImage
        from app.services.media import public_url
        pids = [p.id for _, p in skus.values()]
        images = {}
        if pids:
            for img in db.scalars(select(ProductImage).where(ProductImage.product_id.in_(pids))
                                 .order_by(ProductImage.is_primary.desc(), ProductImage.sort_order, ProductImage.id)):
                images.setdefault(img.product_id, public_url(img.thumb_key or img.storage_key))
        out["items"] = [{"sku_id": i.sku_id, "quantity": i.quantity,
                         "sku_code": skus[i.sku_id][0].code if i.sku_id in skus else None,
                         "product_id": skus[i.sku_id][1].id if i.sku_id in skus else None,
                         "product_name": skus[i.sku_id][1].name if i.sku_id in skus else f"Item {i.sku_id}",
                         "image_url": images.get(skus[i.sku_id][1].id) if i.sku_id in skus else None,
                         "status": "choose_store", "sellable": True} for i in cart.items]
        return out
    try:
        _, s = sellable_branch(db, cart.org_id, cart.location_id)
    except TransferError:
        out["items"] = [{"sku_id": i.sku_id, "quantity": i.quantity, "status": "store_unavailable", "sellable": False} for i in cart.items]
        return out
    lines = price_lines(db, cart.org_id, cart.location_id, s, [(i.sku_id, i.quantity) for i in cart.items])
    out["items"], out["estimate"] = lines, {**totals(lines, Decimal(0)), "currency": s.currency}
    return out


# --- checkout quote ---------------------------------------------------------------------------------------------

def _address(db: Session, c: Customer, address_id: int | None) -> CustomerAddress:
    a = db.scalar(select(CustomerAddress).where(CustomerAddress.id == address_id, CustomerAddress.customer_id == c.id,
                                                CustomerAddress.is_deleted.is_(False))) if address_id else None
    if a is None:
        raise TransferError(422, "Choose one of your saved delivery addresses")
    return a


def _snapshot(a: CustomerAddress) -> dict:
    return {k: getattr(a, k) for k in ("id", "label", "recipient_name", "phone", "line1", "line2", "city", "state", "postal_code")}


def quote(db: Session, c: Customer, fulfillment: FulfillmentType, address_id: int | None, method: PaymentMethod,
          coupon_code: str | None = None) -> dict:
    """Authoritative server-side checkout preview. Never trusts client prices; errors are actionable."""
    cart = get_cart(db, c)
    if not cart.items:
        raise TransferError(422, "Your cart is empty")
    loc, s = sellable_branch(db, c.org_id, cart.location_id)
    address = None
    if method == PaymentMethod.ONLINE:
        from app.services.payment_provider import configured
        if not (s.online_payments_enabled and configured()):
            raise TransferError(422, "Online payment is not available at this store; choose cash on delivery / pay at pickup")
    if fulfillment == FulfillmentType.DELIVERY:
        if not s.delivery_enabled:
            raise TransferError(422, "This store does not deliver; choose pickup")
        if s.delivery_fee is None:
            raise TransferError(422, "Delivery fee is not configured for this store; delivery is unavailable")
        if method not in (PaymentMethod.CASH_ON_DELIVERY, PaymentMethod.ONLINE):
            raise TransferError(422, "Delivery orders are paid online or on delivery")
        a = _address(db, c, address_id)
        if a.postal_code.strip().upper() not in (s.serviceable_postal_codes or []):
            raise TransferError(422, f"This store does not deliver to postal code {a.postal_code}")
        address, fee = _snapshot(a), Decimal(s.delivery_fee)
    else:
        if not s.pickup_enabled:
            raise TransferError(422, "This store does not offer pickup")
        if method not in (PaymentMethod.PAY_AT_PICKUP, PaymentMethod.ONLINE):
            raise TransferError(422, "Pickup orders are paid online or at the store")
        fee = Decimal(0)
    lines = price_lines(db, c.org_id, loc.id, s, [(i.sku_id, i.quantity) for i in cart.items])
    t = totals(lines, fee)
    membership = None
    if fulfillment == FulfillmentType.DELIVERY and fee > 0:
        from app.services.subscriptions import free_delivery_benefit
        membership = free_delivery_benefit(db, c.id, t["subtotal"])     # validated server-side; never from the client
        if membership and membership["applied"]:
            membership["amount_waived"] = str(money(fee))
            fee = Decimal(0)
            t = totals(lines, fee)
    applied_coupon = None
    if coupon_code and coupon_code.strip():
        c_eval = evaluate_coupon(coupon_code, t["subtotal"], fee)
        if not c_eval["valid"]:
            raise TransferError(422, c_eval["message"])
        applied_coupon = c_eval
        if c_eval["waive_delivery_fee"]:
            fee = Decimal(0)
        t = totals(lines, fee, discount=Decimal(c_eval["discount"]))
    problems = [ln for ln in lines if not ln["sellable"] or ln["status"] != "available"]
    if s.min_order_value is not None and t["subtotal"] < Decimal(s.min_order_value):
        raise TransferError(422, f"Minimum order value at this store is {s.currency} {money(Decimal(s.min_order_value))}")
    exp = int(time.time()) + settings.checkout_quote_minutes * 60
    revision = hashlib.sha256(json.dumps({
        "loc": loc.id, "f": fulfillment.value, "m": method.value, "a": address, "fee": str(fee),
        "lines": [[ln["sku_id"], ln["quantity"], str(ln.get("unit_price")), str(ln.get("tax_rate_pct"))] for ln in lines],
        "t": {k: str(v) for k, v in t.items()}, "incl": s.prices_include_tax, "member": membership,
        "coupon": applied_coupon["code"] if applied_coupon else None}, sort_keys=True, default=str).encode()).hexdigest()
    token = f"{exp}.{revision}.{_sign(c.id, revision, exp)}"
    return {"location_id": loc.id, "fulfillment_type": fulfillment, "payment_method": method, "delivery_address": address,
            "lines": lines, **t, "currency": s.currency, "prices_include_tax": s.prices_include_tax,
            "can_place_order": not problems, "issues": [f"{ln.get('sku_code', ln['sku_id'])}: {ln['status']}" for ln in problems],
            "checkout_token": token, "expires_at": exp, "membership_benefit": membership,
            "coupon": applied_coupon, "coupon_code": applied_coupon["code"] if applied_coupon else None}


def _sign(customer_id: int, revision: str, exp: int) -> str:
    return hmac.new(settings.jwt_secret.encode(), f"checkout:{customer_id}:{revision}:{exp}".encode(), hashlib.sha256).hexdigest()


# --- orders --------------------------------------------------------------------------------------------------------

def _event(db: Session, o: Order, event: str, *, user: User | None = None, customer: Customer | None = None,
           frm: OrderStatus | None = None, to: OrderStatus | None = None, **details) -> None:
    db.add(OrderStatusEvent(org_id=o.org_id, order_id=o.id, event=event, from_status=frm.value if frm else None,
                            to_status=to.value if to else None, actor_user_id=user.id if user else None,
                            actor_customer_id=customer.id if customer else None, details=details))
    audit.record(db, user, o.org_id, f"order.{event}", "order", o.id, location_id=o.location_id,
                 data={"reference": o.reference, "from": frm.value if frm else None, "to": to.value if to else None,
                       **({"customer_id": customer.id} if customer else {}), **details})
    from app.services import customer_notifications
    customer_notifications.on_order_event(db, o, event, frm.value if frm else None, to.value if to else None, details)


def place_order(db: Session, c: Customer, body: dict, key: str) -> tuple[Order, bool]:
    prior = db.scalar(select(Order).where(Order.org_id == c.org_id, Order.customer_id == c.id, Order.idempotency_key == key))
    if prior is not None:
        return prior, True
    cart = get_cart(db, c, lock=True)  # serializes this customer's checkouts
    q = quote(db, c, body["fulfillment_type"], body.get("address_id"), body["payment_method"], body.get("coupon_code"))
    try:
        exp_s, revision, sig = body["checkout_token"].split(".")
        exp = int(exp_s)
    except ValueError:
        raise TransferError(422, "Invalid checkout token")
    if exp < int(time.time()) or not hmac.compare_digest(sig, _sign(c.id, revision, exp)):
        raise TransferError(409, "Checkout expired; review your order again")
    if q["checkout_token"].split(".")[1] != revision:
        raise TransferError(409, {"message": "Prices, availability or delivery details changed; review the new totals",
                                  "quote": {k: str(v) for k, v in q.items() if k in ("subtotal", "tax_total", "delivery_fee", "grand_total")}})
    if not q["can_place_order"]:
        raise TransferError(409, {"message": "Some items are no longer available", "issues": q["issues"]})
    hh_id = body.get("household_id")
    if hh_id:
        from app.models.family import HouseholdMember, HouseholdMemberStatus
        hh_mem = db.scalar(select(HouseholdMember).where(
            HouseholdMember.household_id == hh_id,
            HouseholdMember.customer_id == c.id,
            HouseholdMember.status == HouseholdMemberStatus.ACTIVE,
        ))
        if not hh_mem:
            raise TransferError(403, "You are not an active member of this household")
        if not hh_mem.can_checkout:
            raise TransferError(403, "Your household role does not have checkout permission")
        if hh_mem.spending_limit is not None and q["grand_total"] > hh_mem.spending_limit:
            raise TransferError(400, f"Order total exceeds your member spending limit of ₹{hh_mem.spending_limit}")

    now = utcnow()
    note = body.get("note")
    if q.get("coupon_code"):
        note = f"[Coupon: {q['coupon_code']}] {note}" if note else f"[Coupon: {q['coupon_code']}]"

    o = Order(org_id=c.org_id, customer_id=c.id, reference="pending", channel=OrderChannel.ONLINE, location_id=q["location_id"],
              fulfillment_type=q["fulfillment_type"], delivery_address=q["delivery_address"], subtotal=q["subtotal"],
              tax_total=q["tax_total"], discount_total=q["discount_total"], delivery_fee=q["delivery_fee"],
              grand_total=q["grand_total"], currency=q["currency"], prices_include_tax=q["prices_include_tax"],
              payment_method=q["payment_method"], payment_status=PaymentStatus.PENDING, status=O.PLACED,
              reservation_expires_at=now + timedelta(minutes=settings.payment_window_minutes if q["payment_method"] == PaymentMethod.ONLINE
                                                     else settings.order_confirm_minutes), reservation_state="reserved",
              customer_note=note, idempotency_key=key, version=0,
              membership_subscription_id=(q["membership_benefit"] or {}).get("subscription_id") if (q["membership_benefit"] or {}).get("applied") else None,
              membership_benefit=q["membership_benefit"] if (q["membership_benefit"] or {}).get("applied") else None,
              household_id=hh_id,
              items=[OrderItem(**{k: ln[k] for k in ("sku_id", "sku_code", "product_name", "quantity", "unit_price", "tax_rate_pct",
                                                   "line_subtotal", "line_tax", "line_discount", "line_total")}) for ln in q["lines"]])
    db.add(o)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Duplicate order request")
    o.reference = f"ORD-{now:%Y%m%d}-{o.id:06d}"
    actor = SystemActor(org_id=c.org_id)
    lock_balances(db, c.org_id, {(o.location_id, i.sku_id) for i in o.items})
    for i in sorted(o.items, key=lambda x: x.sku_id):
        try:
            apply_movement(db, actor, MovementRequest(location_id=o.location_id, sku_id=i.sku_id, type=MovementType.RESERVE,
                                                      reserved_delta=i.quantity, reference_type=REF, reference_id=str(o.id)),
                           f"order:{o.id}:reserve:{i.sku_id}")
        except InventoryError:
            raise TransferError(409, {"message": f"{i.sku_code} just sold out; nothing was charged or reserved"})
    cart.items.clear()
    _event(db, o, "placed", customer=c, to=O.PLACED, grand_total=str(o.grand_total))
    return o, False


def _release(db: Session, o: Order, why: str) -> None:
    if o.reservation_state != "reserved":
        return
    actor = SystemActor(org_id=o.org_id)
    lock_balances(db, o.org_id, {(o.location_id, i.sku_id) for i in o.items})
    for i in sorted(o.items, key=lambda x: x.sku_id):
        apply_movement(db, actor, MovementRequest(location_id=o.location_id, sku_id=i.sku_id, type=MovementType.RELEASE,
                                                  reserved_delta=-i.quantity, reference_type=REF, reference_id=str(o.id), reason=why),
                       f"order:{o.id}:release:{i.sku_id}")
    o.reservation_state = "released"


def _fulfil_stock(db: Session, user: User, o: Order) -> None:
    lock_balances(db, o.org_id, {(o.location_id, i.sku_id) for i in o.items})
    for i in sorted(o.items, key=lambda x: x.sku_id):
        try:
            apply_movement(db, user, MovementRequest(location_id=o.location_id, sku_id=i.sku_id, type=MovementType.ORDER_FULFILLED,
                                                     on_hand_delta=-i.quantity, reserved_delta=-i.quantity,
                                                     reference_type=REF, reference_id=str(o.id)), f"order:{o.id}:fulfil:{i.sku_id}")
        except InventoryError as e:
            raise TransferError(409, f"Stock ledger rejected handover: {e}")
    o.reservation_state = "fulfilled"


def visible_orders_stmt(db: Session, user: User):
    stmt = select(Order).where(Order.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    return stmt if allowed is None else stmt.where(Order.location_id.in_(allowed))


def get_order(db: Session, user: User, order_id: int, lock: bool = False) -> Order:
    stmt = visible_orders_stmt(db, user).where(Order.id == order_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    o = db.scalar(stmt)
    if o is None:
        raise TransferError(404, "Order not found")
    return o


def customer_order(db: Session, c: Customer, order_id: int, lock: bool = False) -> Order:
    stmt = select(Order).where(Order.id == order_id, Order.customer_id == c.id, Order.org_id == c.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    o = db.scalar(stmt)
    if o is None:
        raise TransferError(404, "Order not found")
    return o


def advance(db: Session, user: User, order_id: int, to: OrderStatus, picks: dict[int, int] | None = None) -> Order:
    if not has_permission(user.role, Perm.ORDERS_FULFILL):
        raise TransferError(403, "Insufficient permissions")
    o = get_order(db, user, order_id, lock=True)
    if o.status == to:
        return o  # retried click: idempotent
    if to not in STAFF_TRANSITIONS.get(o.status, set()):
        raise TransferError(409, f"Invalid order transition {o.status.value} -> {to.value}")
    if to == O.CONFIRMED and o.payment_method == PaymentMethod.ONLINE and o.payment_status != PaymentStatus.PAID:
        raise TransferError(409, "Awaiting verified online payment; the order cannot be confirmed yet")
    if to == O.DISPATCHED and o.fulfillment_type != FulfillmentType.DELIVERY:
        raise TransferError(409, "Pickup orders are handed over at the store (mark delivered), not dispatched")
    if o.status == O.READY_FOR_DISPATCH and to == O.DELIVERED and o.fulfillment_type != FulfillmentType.PICKUP:
        raise TransferError(409, "Delivery orders must be dispatched first")
    if to == O.PACKED:
        picks = picks or {}
        for i in o.items:
            if i.sku_id in picks:
                if not 0 <= picks[i.sku_id] <= i.quantity:
                    raise TransferError(422, f"Picked quantity for {i.sku_code} must be 0..{i.quantity}")
                i.picked_quantity = picks[i.sku_id]
        short = [i.sku_code for i in o.items if i.picked_quantity != i.quantity]
        if short:
            raise TransferError(409, {"message": "Picked quantities do not match the order; report a packing discrepancy",
                                      "short": short})
    frm = o.status
    if to in (O.DISPATCHED,) or (to == O.DELIVERED and o.fulfillment_type == FulfillmentType.PICKUP):
        _fulfil_stock(db, user, o)  # goods leave the branch: reservation becomes an outbound ledger movement
    o.status, o.version = to, o.version + 1
    if to == O.CONFIRMED:
        o.reservation_expires_at = None
    _event(db, o, "status", user=user, frm=frm, to=to, **({"picks": {str(k): v for k, v in picks.items()}} if picks else {}))
    return o


def delivery_transition(db: Session, actor: User, o: Order, to: OrderStatus, *, via: str = "driver", **details) -> None:
    """Order moves driven by its assigned customer delivery (services.customer_delivery): the same transition rules and
    side effects as staff moves (stock leaves the branch at dispatch, status event, customer notification), authorized
    by the delivery's ownership instead of orders:fulfill. Caller holds the order lock."""
    if o.status == to:
        return
    if to not in STAFF_TRANSITIONS.get(o.status, set()):
        raise TransferError(409, f"Invalid order transition {o.status.value} -> {to.value}")
    if o.fulfillment_type != FulfillmentType.DELIVERY:
        raise TransferError(409, "Only home-delivery orders are delivered by drivers")
    frm = o.status
    if to == O.DISPATCHED:
        _fulfil_stock(db, actor, o)
    o.status, o.version = to, o.version + 1
    _event(db, o, "status", user=actor, frm=frm, to=to, via=via, **details)


def set_picked(db: Session, user: User, order_id: int, picks: dict[int, int]) -> Order:
    if not has_permission(user.role, Perm.ORDERS_FULFILL):
        raise TransferError(403, "Insufficient permissions")
    o = get_order(db, user, order_id, lock=True)
    if o.status != O.PICKING:
        raise TransferError(409, "Picking quantities can only be recorded while picking")
    for i in o.items:
        if i.sku_id in picks:
            if not 0 <= picks[i.sku_id] <= i.quantity:
                raise TransferError(422, f"Picked quantity for {i.sku_code} must be 0..{i.quantity}")
            i.picked_quantity = picks[i.sku_id]
    _event(db, o, "picked", user=user, picks={str(k): v for k, v in picks.items()})
    return o


def _cancel(db: Session, o: Order, reason: str, *, user: User | None = None, customer: Customer | None = None, system: bool = False) -> None:
    frm = o.status
    _release(db, o, reason)
    o.status, o.version, o.cancel_reason = O.CANCELLED, o.version + 1, reason
    o.cancelled_by_customer = customer is not None
    if o.payment_status == PaymentStatus.PAID:
        o.refund_required = True       # no refund is fabricated; Phase 7B / finance processes it
    elif o.payment_status == PaymentStatus.PENDING and o.payment_method != PaymentMethod.ONLINE:
        o.payment_status = PaymentStatus.CANCELLED
    _event(db, o, "expired" if system else "cancelled", user=user, customer=customer, frm=frm, to=O.CANCELLED, reason=reason,
           refund_required=o.refund_required)
    from app.services import customer_delivery, payments
    payments.on_order_cancelled(db, o, "system" if system else "staff" if user else "customer", user=user, customer=customer)
    customer_delivery.on_order_cancelled(db, o, user, reason)
    from app.services import robotics
    robotics.on_order_cancelled(db, o, user, reason)


def cancel_by_customer(db: Session, c: Customer, order_id: int, reason: str) -> Order:
    o = customer_order(db, c, order_id, lock=True)
    if o.status == O.CANCELLED:
        return o
    if o.status not in CUSTOMER_CANCELLABLE:
        raise TransferError(409, "This order is already being prepared; send a cancellation request instead")
    _cancel(db, o, reason, customer=c)
    return o


def cancel_by_staff(db: Session, user: User, order_id: int, reason: str) -> Order:
    if not has_permission(user.role, Perm.ORDERS_CANCEL):
        raise TransferError(403, "Insufficient permissions")
    o = get_order(db, user, order_id, lock=True)
    if o.status == O.CANCELLED:
        return o
    effective = o.status_before_exception if o.status == O.EXCEPTION else o.status
    if effective not in PRE_DISPATCH:
        raise TransferError(409, "The order has left the store; record a delivery exception / return instead of cancelling")
    _cancel(db, o, reason, user=user)
    _close_exceptions(db, user, o, "order cancelled")
    return o


def cancel_undeliverable(db: Session, user: User, o: Order, reason: str) -> None:
    """Ends an order whose goods came back after a failed home delivery (services.failed_returns, after inspection):
    the regular cancellation (payment outcome, refund requests for online captures, events, customer notification) from
    the on-hold state, and its open exceptions are closed. Caller holds the order lock."""
    if o.status != O.EXCEPTION:
        raise TransferError(409, "Only an order on hold after a failed delivery can be closed as undeliverable")
    _cancel(db, o, reason, user=user)
    _close_exceptions(db, user, o, "returned to the store")


def _close_exceptions(db: Session, user: User | None, o: Order, why: str) -> None:
    for e in db.scalars(select(OrderException).where(OrderException.order_id == o.id, OrderException.resolved_at.is_(None))):
        e.resolved_at, e.resolved_by, e.resolution = utcnow(), user.id if user else None, why
    db.flush()  # sessions do not autoflush


def expire_unconfirmed(db: Session, now=None) -> int:
    """Releases reservations of orders the store never confirmed (run from cron: scripts.expire_orders)."""
    now = now or utcnow()
    rows = db.scalars(select(Order).where(Order.status == O.PLACED, Order.reservation_expires_at < now)
                      .with_for_update(skip_locked=True)).all()
    from app.services import payments
    n = 0
    for o in rows:
        if payments.settle_before_expiry(db, o):
            continue   # the provider confirms it was paid: keep the reservation for the store
        _cancel(db, o, "Payment window closed" if o.payment_method == PaymentMethod.ONLINE else "Not confirmed by the store in time",
                system=True)
        n += 1
    return n


def raise_exception(db: Session, o: Order, kind: OrderExceptionKind, note: str, *, user: User | None = None,
                    customer: Customer | None = None) -> OrderException:
    if customer is not None:
        if kind != OrderExceptionKind.CANCELLATION_REQUEST or o.status not in PRE_DISPATCH:
            raise TransferError(409, "You can only request cancellation before the order leaves the store")
    elif kind != OrderExceptionKind.CANCELLATION_REQUEST:
        if o.status not in EXCEPTION_FROM:
            raise TransferError(409, f"Cannot raise an exception on a {o.status.value} order")
        o.status_before_exception, o.status, o.version = o.status, O.EXCEPTION, o.version + 1
    e = OrderException(org_id=o.org_id, order_id=o.id, kind=kind, note=note, raised_by_user_id=user.id if user else None,
                       raised_by_customer_id=customer.id if customer else None)
    db.add(e)
    db.flush()
    _event(db, o, "exception", user=user, customer=customer, frm=o.status_before_exception if o.status == O.EXCEPTION else None,
           to=o.status if o.status == O.EXCEPTION else None, kind=kind.value, exception_id=e.id)
    return e


def resolve_exception(db: Session, user: User, exception_id: int, resolution: str) -> OrderException:
    if not has_permission(user.role, Perm.ORDERS_FULFILL):
        raise TransferError(403, "Insufficient permissions")
    e = db.scalar(select(OrderException).where(OrderException.id == exception_id, OrderException.org_id == user.org_id))
    if e is None:
        raise TransferError(404, "Exception not found")
    o = get_order(db, user, e.order_id, lock=True)
    if e.resolved_at is not None:
        raise TransferError(409, "Exception already resolved")
    from app.services import failed_returns
    if e.kind == OrderExceptionKind.DELIVERY_FAILED and failed_returns.open_return_exists(db, o.id):
        raise TransferError(409, "A final return to the store is in progress; inspect the returned goods instead")
    e.resolved_at, e.resolved_by, e.resolution = utcnow(), user.id, resolution
    db.flush()
    open_left = db.scalar(select(func.count()).select_from(OrderException).where(
        OrderException.order_id == o.id, OrderException.resolved_at.is_(None), OrderException.kind != OrderExceptionKind.CANCELLATION_REQUEST))
    if o.status == O.EXCEPTION and not open_left:
        frm = o.status
        o.status, o.status_before_exception, o.version = o.status_before_exception, None, o.version + 1
        _event(db, o, "exception_resolved", user=user, frm=frm, to=o.status, exception_id=e.id)
    else:
        _event(db, o, "exception_resolved", user=user, exception_id=e.id)
    return e


def record_payment(db: Session, user: User, order_id: int, amount: Decimal, reference: str) -> Order:
    """Offline (cash) payment only, by authorized branch staff, for the exact order total. Audited."""
    if not has_permission(user.role, Perm.PAYMENTS_RECORD):
        raise TransferError(403, "Insufficient permissions")
    o = get_order(db, user, order_id, lock=True)
    if o.payment_method == PaymentMethod.ONLINE:
        raise TransferError(409, "Online orders are paid through the payment provider, not recorded by staff")
    if o.payment_status == PaymentStatus.PAID:
        if o.payment_reference == reference:
            return o
        raise TransferError(409, "Payment already recorded")
    if o.payment_status != PaymentStatus.PENDING or o.status in (O.CANCELLED,):
        raise TransferError(409, f"Payment cannot be recorded for a {o.status.value} order")
    allowed = (O.OUT_FOR_DELIVERY, O.DELIVERED) if o.fulfillment_type == FulfillmentType.DELIVERY else (O.READY_FOR_DISPATCH, O.DELIVERED)
    if o.status not in allowed:
        raise TransferError(409, "Cash is collected on delivery / at pickup")
    if money(amount) != o.grand_total:
        raise TransferError(422, f"Amount must equal the order total {o.currency} {o.grand_total}")
    o.payment_status, o.payment_reference, o.paid_at = PaymentStatus.PAID, reference, utcnow()
    _event(db, o, "payment_recorded", user=user, amount=str(o.grand_total), method=o.payment_method.value, reference=reference)
    from app.services import customer_delivery
    customer_delivery.on_cash_recorded(db, user, o, reference)       # cash a driver collected is now settled
    return o


def can_see_contact(user: User) -> bool:
    return has_permission(user.role, Perm.ORDERS_FULFILL)


def settings_for(db: Session, user: User, location_id: int) -> BranchCommerceSettings | None:
    return db.scalar(select(BranchCommerceSettings).where(BranchCommerceSettings.location_id == location_id,
                                                          BranchCommerceSettings.org_id == user.org_id))


def reorder_order(db: Session, c: Customer, order_id: int) -> dict:
    """1-Tap Reorder: Copies available items from a past order into the active customer cart."""
    o = customer_order(db, c, order_id)
    cart = get_cart(db, c, lock=True)
    if cart.location_id != o.location_id:
        cart = set_cart_location(db, c, o.location_id)

    loc, _ = sellable_branch(db, c.org_id, cart.location_id)
    sku_ids = [item.sku_id for item in o.items]
    stocks = availability(db, loc.id, sku_ids) if sku_ids else {}

    added_count = 0
    skipped_count = 0
    for item in o.items:
        avail = stocks.get(item.sku_id, 0)
        if avail > 0:
            existing = next((i for i in cart.items if i.sku_id == item.sku_id), None)
            qty = min(item.quantity, avail)
            new_qty = (existing.quantity if existing else 0) + qty
            new_qty = min(new_qty, 1000)
            if existing is None:
                cart.items.append(CartItem(sku_id=item.sku_id, quantity=new_qty))
            else:
                existing.quantity = new_qty
            added_count += 1
        else:
            skipped_count += 1

    view = cart_view(db, cart)
    view["reorder_summary"] = {
        "added_count": added_count,
        "skipped_count": skipped_count,
    }
    return view

