"""Feedback & returns business logic.

Reuse, not duplication:
  * refunds of online payments go through Phase 7B `payments.create_refund` (limits against captured funds, idempotency
    key, Razorpay refund API, completion only on provider confirmation); a small hook marks the return REFUNDED when
    the linked refund is processed;
  * returned resellable stock goes back through `inventory.apply_movement` (row locks, ledger, idempotency keys);
  * customer images use the Product Management media pipeline (validated, re-encoded, random keys);
  * access control reuses customer ownership, `visible_orders_stmt` (staff location scope) and permissions.
Order and subscription records are not modified by returns (membership-waived delivery fees are simply 0 to refund).
"""
import base64
import binascii
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import Perm, has_permission
from app.models import (
    RETURN_TRANSITIONS, Category, Customer, FeedbackKind, FeedbackStatus, MovementType, Order, OrderFeedback, OrderItem,
    OrderStatus, OrderStatusEvent, PaymentMethod, Product, ProductReview, RefundRequest, RefundStatus, ReturnEvent, ReturnImage,
    ReturnItem, ReturnPolicy, ReturnRequest, ReturnStatus, ReviewReport, ReviewStatus, Sku, User,
)
from app.models.common import utcnow
from app.services import audit, media
from app.services.transfers import TransferError

R = ReturnStatus
COMPLAINT_FLOW = {FeedbackStatus.OPEN: {FeedbackStatus.IN_PROGRESS, FeedbackStatus.RESOLVED},
                  FeedbackStatus.IN_PROGRESS: {FeedbackStatus.RESOLVED}, FeedbackStatus.RESOLVED: {FeedbackStatus.CLOSED, FeedbackStatus.OPEN}}


def delivered_at(db: Session, order_id: int):
    return db.scalar(select(func.min(OrderStatusEvent.created_at)).where(OrderStatusEvent.order_id == order_id,
                                                                         OrderStatusEvent.to_status == OrderStatus.DELIVERED.value))


def _own_order(db: Session, c: Customer, order_id: int, lock: bool = False) -> Order:
    stmt = select(Order).where(Order.id == order_id, Order.customer_id == c.id, Order.org_id == c.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    o = db.scalar(stmt)
    if o is None:
        raise TransferError(404, "Order not found")
    return o


# --- product reviews ----------------------------------------------------------------------------------------------------

def create_review(db: Session, c: Customer, product_id: int, rating: int, title: str | None, body: str | None) -> ProductReview:
    """Verified purchase only: the customer must have a DELIVERED order containing one of the product's SKUs."""
    order_id = db.scalar(select(Order.id).join(OrderItem, OrderItem.order_id == Order.id).join(Sku, Sku.id == OrderItem.sku_id).where(
        Order.customer_id == c.id, Order.org_id == c.org_id, Order.status == OrderStatus.DELIVERED, Sku.product_id == product_id)
        .order_by(Order.id.desc()).limit(1))
    if order_id is None:
        raise TransferError(403, "Only customers who received this product can review it")
    r = ProductReview(org_id=c.org_id, product_id=product_id, customer_id=c.id, order_id=order_id, rating=rating, title=title, body=body,
                      status=ReviewStatus.PUBLISHED if settings.review_moderation == "post" else ReviewStatus.PENDING)
    db.add(r)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "You have already reviewed this product; edit your review instead")
    audit.record(db, None, c.org_id, "review.create", "product_review", r.id, data={"customer_id": c.id, "product_id": product_id, "rating": rating})
    return r


def _own_review(db: Session, c: Customer, review_id: int) -> ProductReview:
    r = db.scalar(select(ProductReview).where(ProductReview.id == review_id, ProductReview.customer_id == c.id).with_for_update())
    if r is None:
        raise TransferError(404, "Review not found")
    return r


def edit_review(db: Session, c: Customer, review_id: int, changes: dict) -> ProductReview:
    r = _own_review(db, c, review_id)
    if r.status == ReviewStatus.REMOVED:
        raise TransferError(409, "This review was removed")
    if utcnow() - r.created_at > timedelta(days=settings.review_edit_days):
        raise TransferError(409, f"Reviews can be edited for {settings.review_edit_days} days after posting")
    if r.edit_count >= settings.review_max_edits:
        raise TransferError(409, f"A review can be edited at most {settings.review_max_edits} times")
    for k, v in changes.items():
        setattr(r, k, v)
    r.edit_count, r.edited_at = r.edit_count + 1, utcnow()
    if r.status == ReviewStatus.REJECTED or settings.review_moderation == "pre":
        r.status = ReviewStatus.PENDING          # edited content is re-moderated
    audit.record(db, None, c.org_id, "review.edit", "product_review", r.id, data={"customer_id": c.id, **{k: v for k, v in changes.items() if k == "rating"}})
    return r


def remove_review(db: Session, c: Customer, review_id: int) -> ProductReview:
    r = _own_review(db, c, review_id)
    r.status = ReviewStatus.REMOVED
    audit.record(db, None, c.org_id, "review.removed_by_customer", "product_review", r.id, data={"customer_id": c.id})
    return r


def report_review(db: Session, c: Customer, review_id: int, reason: str, note: str | None) -> ProductReview:
    r = db.scalar(select(ProductReview).where(ProductReview.id == review_id, ProductReview.org_id == c.org_id,
                                              ProductReview.status == ReviewStatus.PUBLISHED).with_for_update())
    if r is None:
        raise TransferError(404, "Review not found")
    if r.customer_id == c.id:
        raise TransferError(422, "You cannot report your own review")
    db.add(ReviewReport(review_id=r.id, reporter_customer_id=c.id, reason=reason, note=note))
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "You already reported this review")
    r.report_count += 1
    if r.report_count >= settings.review_report_threshold:
        r.status = ReviewStatus.PENDING           # hidden until a moderator decides
    return r


def moderate_review(db: Session, user: User, review_id: int, action: str, note: str | None) -> ProductReview:
    r = db.scalar(select(ProductReview).where(ProductReview.id == review_id, ProductReview.org_id == user.org_id).with_for_update())
    if r is None:
        raise TransferError(404, "Review not found")
    if r.status == ReviewStatus.REMOVED:
        raise TransferError(409, "The customer removed this review")
    before = r.status
    r.status = ReviewStatus.PUBLISHED if action == "approve" else ReviewStatus.REJECTED
    r.moderation_note, r.moderated_by, r.moderated_at = note, user.id, utcnow()
    if action == "approve":
        r.report_count = 0
    audit.record(db, user, user.org_id, f"review.{action}", "product_review", r.id, data={"from": before.value, "note": note})
    return r


def respond_review(db: Session, user: User, review_id: int, text: str) -> ProductReview:
    r = db.scalar(select(ProductReview).where(ProductReview.id == review_id, ProductReview.org_id == user.org_id).with_for_update())
    if r is None:
        raise TransferError(404, "Review not found")
    r.admin_response, r.responded_by, r.responded_at = text, user.id, utcnow()
    audit.record(db, user, user.org_id, "review.response", "product_review", r.id, data={})
    return r


def ratings(db: Session, product_ids: list[int]) -> dict[int, tuple[Decimal, int]]:
    """Published reviews only. (average rounded to 1 decimal, count)."""
    if not product_ids:
        return {}
    rows = db.execute(select(ProductReview.product_id, func.avg(ProductReview.rating), func.count(ProductReview.id)).where(
        ProductReview.product_id.in_(product_ids), ProductReview.status == ReviewStatus.PUBLISHED).group_by(ProductReview.product_id)).all()
    return {pid: (Decimal(avg).quantize(Decimal("0.1")), n) for pid, avg, n in rows}


# --- order feedback and complaints -------------------------------------------------------------------------------------

def submit_feedback(db: Session, c: Customer, order_id: int, kind: FeedbackKind, category: str, rating: int | None, comment: str) -> OrderFeedback:
    o = _own_order(db, c, order_id)
    if kind == FeedbackKind.FEEDBACK:
        if o.status != OrderStatus.DELIVERED:
            raise TransferError(409, "Feedback can be left once the order is delivered or collected")
        if rating is None:
            raise TransferError(422, "A rating is required")
    elif o.status == OrderStatus.PLACED:
        raise TransferError(409, "Contact the store or cancel the order instead")
    f = OrderFeedback(org_id=o.org_id, order_id=o.id, customer_id=c.id, kind=kind, category=category, rating=rating, comment=comment,
                      status=FeedbackStatus.RECEIVED if kind == FeedbackKind.FEEDBACK else FeedbackStatus.OPEN)
    db.add(f)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Feedback for this order was already submitted" if kind == FeedbackKind.FEEDBACK
                            else "There is already an open complaint for this order")
    audit.record(db, None, o.org_id, f"order.{kind.value}", "order", o.id, location_id=o.location_id,
                 data={"customer_id": c.id, "category": category, "rating": rating, "feedback_id": f.id})
    return f


def staff_feedback(db: Session, user: User, feedback_id: int) -> OrderFeedback:
    from app.services.commerce import visible_orders_stmt
    f = db.scalar(select(OrderFeedback).where(OrderFeedback.id == feedback_id, OrderFeedback.org_id == user.org_id,
                                              OrderFeedback.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id)))
                  .with_for_update())
    if f is None:
        raise TransferError(404, "Feedback not found")
    return f


def handle_feedback(db: Session, user: User, feedback_id: int, status: FeedbackStatus | None, response: str | None) -> OrderFeedback:
    f = staff_feedback(db, user, feedback_id)
    changed = status is not None and status != f.status
    if status is not None and status != f.status:
        if f.kind != FeedbackKind.COMPLAINT or status not in COMPLAINT_FLOW.get(f.status, set()):
            raise TransferError(409, f"Invalid status change {f.status.value} -> {status.value}")
        f.status = status
        if status == FeedbackStatus.RESOLVED:
            f.resolved_at = utcnow()
    if response:
        f.admin_response, f.responded_by, f.responded_at = response, user.id, utcnow()
    audit.record(db, user, user.org_id, "order.feedback_handled", "order_feedback", f.id, data={"status": f.status.value, "responded": bool(response)})
    from app.services import customer_notifications
    customer_notifications.on_complaint_update(db, f, changed, bool(response))
    return f


# --- return policies ----------------------------------------------------------------------------------------------------

def policy_for(db: Session, org_id: int, category_id: int) -> ReturnPolicy | None:
    policies = {p.category_id: p for p in db.scalars(select(ReturnPolicy).where(ReturnPolicy.org_id == org_id))}
    cur, seen = category_id, set()
    while cur is not None and cur not in seen:
        if cur in policies:
            return policies[cur]
        seen.add(cur)
        cur = db.scalar(select(Category.parent_id).where(Category.id == cur))
    return policies.get(None)


def upsert_policy(db: Session, user: User, category_id: int | None, values: dict) -> ReturnPolicy:
    if category_id is not None and db.scalar(select(Category.id).where(Category.id == category_id, Category.org_id == user.org_id)) is None:
        raise TransferError(404, "Category not found")
    p = db.scalar(select(ReturnPolicy).where(ReturnPolicy.org_id == user.org_id, ReturnPolicy.category_id.is_(None) if category_id is None
                                             else ReturnPolicy.category_id == category_id).with_for_update())
    if p is None:
        p = ReturnPolicy(org_id=user.org_id, category_id=category_id, updated_by=user.id, **values)
        db.add(p)
    else:
        for k, v in values.items():
            setattr(p, k, v)
        p.updated_by = user.id
    db.flush()
    audit.record(db, user, user.org_id, "return_policy.update", "return_policy", p.id, data={"category_id": category_id, **values})
    return p


# --- eligibility --------------------------------------------------------------------------------------------------------

def returned_quantities(db: Session, order_id: int) -> dict[int, int]:
    """Quantity per order item already claimed by returns that are not rejected / cancelled."""
    rows = db.execute(select(ReturnItem.order_item_id, func.sum(ReturnItem.quantity)).join(ReturnRequest, ReturnRequest.id == ReturnItem.return_id)
                      .where(ReturnRequest.order_id == order_id, ReturnRequest.status.not_in([R.REJECTED, R.CANCELLED]))
                      .group_by(ReturnItem.order_item_id)).all()
    return {i: int(q) for i, q in rows}


def eligibility(db: Session, o: Order) -> list[dict]:
    now = utcnow()
    delivered = delivered_at(db, o.id)
    taken = returned_quantities(db, o.id)
    out = []
    for item in o.items:
        cat = db.scalar(select(Product.category_id).join(Sku, Sku.product_id == Product.id).where(Sku.id == item.sku_id))
        pol = policy_for(db, o.org_id, cat)
        left = item.quantity - taken.get(item.id, 0)
        reason, deadline = None, None
        if o.status != OrderStatus.DELIVERED or delivered is None:
            reason = "Returns open after the order is delivered or collected"
        elif pol is None or not pol.returnable:
            reason = "This item cannot be returned"
        else:
            deadline = delivered + timedelta(days=pol.window_days)
            if now > deadline:
                reason = f"The {pol.window_days}-day return window has closed"
            elif left <= 0:
                reason = "Already returned or in an open return"
        out.append({"order_item_id": item.id, "sku_id": item.sku_id, "sku_code": item.sku_code, "product_name": item.product_name,
                    "quantity": item.quantity, "returnable_quantity": max(left, 0) if reason is None else 0, "eligible": reason is None,
                    "reason": reason, "deadline": deadline, "requires_images": bool(pol and pol.requires_images)})
    return out


# --- return requests ----------------------------------------------------------------------------------------------------

def _event(db: Session, rma: ReturnRequest, event: str, *, frm=None, to=None, user: User | None = None, customer: Customer | None = None, **details) -> None:
    db.add(ReturnEvent(org_id=rma.org_id, return_id=rma.id, event=event, from_status=frm.value if frm else None, to_status=to.value if to else None,
                       actor_user_id=user.id if user else None, actor_customer_id=customer.id if customer else None, details=details))
    audit.record(db, user, rma.org_id, f"return.{event}", "return_request", rma.id, location_id=rma.location_id,
                 data={"reference": rma.reference, **({"customer_id": customer.id} if customer else {}), **details})
    from app.services import customer_notifications
    customer_notifications.on_return_event(db, rma, event, to.value if to else None)


def _move(db: Session, rma: ReturnRequest, to: ReturnStatus, event: str, **kw) -> None:
    if to not in RETURN_TRANSITIONS[rma.status]:
        raise TransferError(409, f"Invalid return transition {rma.status.value} -> {to.value}")
    frm = rma.status
    rma.status, rma.version = to, rma.version + 1
    _event(db, rma, event, frm=frm, to=to, **kw)


def create_return(db: Session, c: Customer, order_id: int, items: list[dict], reason: str, comment: str | None, images: list[str],
                  key: str) -> tuple[ReturnRequest, bool]:
    prior = db.scalar(select(ReturnRequest).where(ReturnRequest.customer_id == c.id, ReturnRequest.idempotency_key == key))
    if prior is not None:
        return prior, True
    o = _own_order(db, c, order_id, lock=True)            # serializes concurrent return requests for this order
    elig = {e["order_item_id"]: e for e in eligibility(db, o)}
    if not items:
        raise TransferError(422, "Choose at least one item to return")
    if len({i["order_item_id"] for i in items}) != len(items):
        raise TransferError(422, "Each order item can appear only once")
    needs_images = False
    for i in items:
        e = elig.get(i["order_item_id"])
        if e is None:
            raise TransferError(422, "Item is not part of this order")
        if not e["eligible"]:
            raise TransferError(409, f"{e['sku_code']}: {e['reason']}")
        if not 1 <= i["quantity"] <= e["returnable_quantity"]:
            raise TransferError(422, f"{e['sku_code']}: you can return 1 to {e['returnable_quantity']}")
        needs_images |= e["requires_images"]
    if needs_images and not images:
        raise TransferError(422, "Photos of the items are required for this return")
    if len(images) > settings.max_return_images:
        raise TransferError(422, f"At most {settings.max_return_images} photos")
    processed = []
    for b64 in images:
        try:
            processed.append(media.process_image(base64.b64decode(b64, validate=True)))
        except (binascii.Error, ValueError):
            raise TransferError(422, "Photo data is not valid base64")
        except media.MediaError as e:
            raise TransferError(422, f"Photo rejected: {e}")
    rma = ReturnRequest(org_id=o.org_id, reference="pending", order_id=o.id, customer_id=c.id, location_id=o.location_id, status=R.REQUESTED,
                        reason=reason, comment=comment, currency=o.currency, idempotency_key=key, version=0)
    db.add(rma)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Duplicate return request")
    rma.reference = f"RET-{utcnow():%Y%m%d}-{rma.id:06d}"
    by_id = {it.id: it for it in o.items}
    for i in items:
        line = by_id[i["order_item_id"]]
        db.add(ReturnItem(return_id=rma.id, order_item_id=line.id, sku_id=line.sku_id, sku_code=line.sku_code, product_name=line.product_name,
                          quantity=i["quantity"], unit_refund_minor=_unit_minor(line)))
    st = media.media_storage()
    for img in processed:
        key_main, key_thumb = media.new_key(o.org_id, "r"), media.new_key(o.org_id, "r-thumb")
        st.put(key_main, img.main, "image/webp")
        st.put(key_thumb, img.thumb, "image/webp")
        db.add(ReturnImage(return_id=rma.id, storage_key=key_main, thumb_key=key_thumb, width=img.width, height=img.height))
    db.flush()
    _event(db, rma, "requested", to=R.REQUESTED, customer=c, items=[{"order_item_id": i["order_item_id"], "quantity": i["quantity"]} for i in items],
           reason=reason, photos=len(processed))
    return rma, False


def _unit_minor(line: OrderItem) -> int:
    """Line total per unit in minor units (tax included, discounts already in the line total)."""
    return int(Decimal(line.line_total) * 100) // line.quantity


def _line_refund(line: OrderItem, unit: int, qty: int, already: int) -> int:
    """Refund for `qty` more units of a line: the last unit of the line absorbs the rounding remainder (never above line_total)."""
    total = int(Decimal(line.line_total) * 100)
    return total - unit * already if already + qty == line.quantity and qty > 0 else unit * qty


def customer_cancel(db: Session, c: Customer, return_id: int) -> ReturnRequest:
    rma = db.scalar(select(ReturnRequest).where(ReturnRequest.id == return_id, ReturnRequest.customer_id == c.id).with_for_update())
    if rma is None:
        raise TransferError(404, "Return not found")
    if rma.status not in (R.REQUESTED, R.APPROVED):
        raise TransferError(409, "This return can no longer be withdrawn")
    _move(db, rma, R.CANCELLED, "cancelled", customer=c)
    return rma


def staff_return(db: Session, user: User, return_id: int, lock: bool = True) -> ReturnRequest:
    from app.services.commerce import visible_orders_stmt
    stmt = select(ReturnRequest).where(ReturnRequest.id == return_id, ReturnRequest.org_id == user.org_id,
                                       ReturnRequest.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id)))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    rma = db.scalar(stmt)
    if rma is None:
        raise TransferError(404, "Return not found")
    return rma


def decide(db: Session, user: User, return_id: int, approve: bool, note: str) -> ReturnRequest:
    rma = staff_return(db, user, return_id)
    rma.decision_note, rma.decided_by, rma.decided_at = note, user.id, utcnow()
    _move(db, rma, R.APPROVED if approve else R.REJECTED, "approved" if approve else "rejected", user=user, note=note)
    return rma


def logistics(db: Session, user: User, return_id: int, step: str, carrier: str | None, tracking: str | None, date) -> ReturnRequest:
    """Manual pickup / shipment tracking (no carrier API integration). step: pickup_scheduled | in_transit | received."""
    rma = staff_return(db, user, return_id)
    if step == "pickup_scheduled":
        rma.pickup_carrier, rma.pickup_tracking_ref, rma.pickup_date = carrier, tracking, date
        _move(db, rma, R.PICKUP_SCHEDULED, "pickup_scheduled", user=user, carrier=carrier, tracking=tracking)
    elif step == "in_transit":
        if tracking:
            rma.pickup_tracking_ref = tracking
        _move(db, rma, R.IN_TRANSIT, "in_transit", user=user, tracking=rma.pickup_tracking_ref)
    else:
        rma.received_at = utcnow()
        _move(db, rma, R.RECEIVED, "received", user=user)
    return rma


def inspect(db: Session, user: User, return_id: int, results: list[dict]) -> ReturnRequest:
    """Records accepted / restockable units per line, restocks resellable units and computes the refund."""
    from app.services.inventory import MovementRequest, apply_movement, lock_balances
    rma = staff_return(db, user, return_id)
    if rma.status != R.RECEIVED:
        raise TransferError(409, "Inspect returns after they are received")
    items = {i.id: i for i in db.scalars(select(ReturnItem).where(ReturnItem.return_id == rma.id))}
    if {r["return_item_id"] for r in results} != set(items):
        raise TransferError(422, "Inspect every returned line")
    o = db.scalar(select(Order).where(Order.id == rma.order_id).with_for_update())
    lines = {li.id: li for li in o.items}
    # units of each order line already refunded by earlier, completed returns (for last-unit rounding)
    earlier = dict(db.execute(select(ReturnItem.order_item_id, func.sum(ReturnItem.accepted_quantity)).join(ReturnRequest).where(
        ReturnRequest.order_id == o.id, ReturnRequest.id != rma.id, ReturnRequest.status.in_([R.INSPECTED, R.REFUND_PENDING, R.REFUNDED, R.CLOSED]))
        .group_by(ReturnItem.order_item_id)).all())
    total = 0
    for res in results:
        it = items[res["return_item_id"]]
        acc, restock = res["accepted_quantity"], res["restock_quantity"]
        if not 0 <= acc <= it.quantity or not 0 <= restock <= acc:
            raise TransferError(422, f"{it.sku_code}: accepted 0..{it.quantity}, restock 0..accepted")
        it.accepted_quantity, it.restocked_quantity, it.condition, it.inspection_note = acc, restock, res["condition"], res.get("note")
        total += _line_refund(lines[it.order_item_id], it.unit_refund_minor, acc, int(earlier.get(it.order_item_id) or 0))
    restock = [it for it in items.values() if it.restocked_quantity]
    if restock:
        lock_balances(db, rma.org_id, {(rma.location_id, it.sku_id) for it in restock})
        for it in sorted(restock, key=lambda x: x.sku_id):
            apply_movement(db, user, MovementRequest(location_id=rma.location_id, sku_id=it.sku_id, type=MovementType.RETURN_RESTOCK,
                                                     on_hand_delta=it.restocked_quantity, reference_type="customer_return", reference_id=str(rma.id),
                                                     reason=f"Return {rma.reference}"), f"return:{rma.id}:restock:{it.id}")
    rma.items_refund_minor = total
    # shipping: refunded only when the policy allows it and this return completes a full return of the order
    accepted_after = {k: int(v or 0) for k, v in earlier.items()}
    for it in items.values():
        accepted_after[it.order_item_id] = accepted_after.get(it.order_item_id, 0) + it.accepted_quantity
    full = all(accepted_after.get(li.id, 0) >= li.quantity for li in o.items)
    cats = [db.scalar(select(Product.category_id).join(Sku, Sku.product_id == Product.id).where(Sku.id == li.sku_id)) for li in o.items]
    allows = all((p := policy_for(db, o.org_id, cat)) is not None and p.refund_shipping == "full_return_only" for cat in cats)
    rma.shipping_refund_minor = int(Decimal(o.delivery_fee) * 100) if full and allows else 0
    rma.inspected_at = utcnow()
    _move(db, rma, R.INSPECTED, "inspected", user=user, items_refund_minor=total, shipping_refund_minor=rma.shipping_refund_minor,
          restocked={it.sku_code: it.restocked_quantity for it in restock})
    return rma


def refund(db: Session, user: User, return_id: int, offline_reference: str | None) -> ReturnRequest:
    """Online payments: Phase 7B refund (provider-confirmed). Cash: staff record a cash payout with a reference."""
    from app.services import payments
    if not has_permission(user.role, Perm.REFUNDS_INITIATE):
        raise TransferError(403, "Refunds need refunds:initiate")
    rma = staff_return(db, user, return_id)
    if rma.status == R.REFUND_PENDING or rma.status == R.REFUNDED:
        return rma                                         # retried click: idempotent
    if rma.status != R.INSPECTED:
        raise TransferError(409, "Refunds are issued after inspection")
    amount = rma.items_refund_minor + rma.shipping_refund_minor
    if amount <= 0:
        _move(db, rma, R.CLOSED, "closed", user=user, note="Nothing refundable after inspection")
        return rma
    o = db.get(Order, rma.order_id)
    if o.payment_method == PaymentMethod.ONLINE:
        r = payments.create_refund(db, user, o.id, payments.from_minor(amount), f"Return {rma.reference}", f"return-{rma.id}")
        rma.refund_method, rma.refund_request_id = "online_provider", r.id
        if r.status == RefundStatus.PROCESSED:
            rma.refunded_at = utcnow()
            _move(db, rma, R.REFUNDED, "refunded", user=user, refund_request_id=r.id, amount_minor=amount)
        elif r.status == RefundStatus.FAILED:
            raise TransferError(409, {"message": f"The provider declined the refund: {r.failure_reason}", "refund_request_id": r.id})
        else:
            _move(db, rma, R.REFUND_PENDING, "refund_sent", user=user, refund_request_id=r.id, amount_minor=amount)
        return rma
    if o.payment_status.value not in ("paid",):
        raise TransferError(409, "The order has no recorded payment to refund")
    if not offline_reference or len(offline_reference.strip()) < 3:
        raise TransferError(422, "Cash orders are refunded in cash; enter the cash-book reference")
    rma.refund_method, rma.offline_refund_reference, rma.refunded_at = "cash_offline", offline_reference.strip(), utcnow()
    _move(db, rma, R.REFUNDED, "refunded", user=user, method="cash_offline", reference=rma.offline_refund_reference, amount_minor=amount)
    return rma


def on_refund_processed(db: Session, refund: RefundRequest) -> None:
    """Hook from Phase 7B: a provider-confirmed refund completes the linked return."""
    rma = db.scalar(select(ReturnRequest).where(ReturnRequest.refund_request_id == refund.id).with_for_update())
    if rma is not None and rma.status == R.REFUND_PENDING:
        rma.refunded_at = utcnow()
        _move(db, rma, R.REFUNDED, "refunded", refund_request_id=refund.id, amount_minor=refund.amount_minor, source="provider")


def upsert_policy_values(body: dict) -> dict:
    return {k: body[k] for k in ("returnable", "window_days", "requires_images", "refund_shipping")}
