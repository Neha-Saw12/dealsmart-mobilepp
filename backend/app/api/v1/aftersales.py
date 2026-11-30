"""Feedback & returns API: customer (reviews, order feedback / complaints, returns), public review listings, staff workflows."""
from datetime import timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.commerce import _org, _tx, current_customer
from app.api.v1.payments import limit as rate_limit
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm
from app.models import (
    Category, Customer, FeedbackKind, FeedbackStatus, Order, OrderFeedback, Product, ProductReview, RefundRequest, ReturnEvent,
    ReturnImage, ReturnItem, ReturnPolicy, ReturnRequest, ReturnStatus, ReviewStatus, User,
)
from app.models.common import utcnow
from app.schemas.aftersales import (
    DecisionIn, EligibilityOut, FeedbackHandleIn, FeedbackIn, FeedbackOut, FeedbackSummaryOut, InspectIn, LogisticsIn, ModerateIn,
    PolicyIn, PolicyOut, RefundIn, RespondIn, ReturnEventOut, ReturnIn, ReturnItemOut, ReturnOut, ReviewEditIn, ReviewIn, ReviewOut, ReviewReportIn, ReviewSummaryOut,
)
from app.services import aftersales as svc
from app.services import media
from app.services.commerce import visible_orders_stmt

shop_reviews = APIRouter(prefix="/shop/{org_code}", tags=["shop"])
customer_fr = APIRouter(prefix="/customer", tags=["customer feedback & returns"])
feedback = APIRouter(prefix="/feedback", tags=["feedback"])
returns = APIRouter(prefix="/returns", tags=["returns"])
MOD = Depends(require_permission(Perm.FEEDBACK_MODERATE))
RET = Depends(require_permission(Perm.RETURNS_MANAGE))


def review_out(db: Session, r: ProductReview, public: bool = False) -> ReviewOut:
    c = db.get(Customer, r.customer_id)
    name = (c.full_name or "Customer").split()[0] if public else c.full_name
    return ReviewOut(id=r.id, product_id=r.product_id, product_name=None if public else db.scalar(select(Product.name).where(Product.id == r.product_id)),
                     rating=r.rating, title=r.title, body=r.body, status=r.status.value, author=name, edit_count=r.edit_count, edited_at=r.edited_at,
                     report_count=None if public else r.report_count, moderation_note=None if public else r.moderation_note,
                     admin_response=r.admin_response, responded_at=r.responded_at, created_at=r.created_at)


def feedback_out(db: Session, f: OrderFeedback, staff: bool = True) -> FeedbackOut:
    o = db.get(Order, f.order_id)
    return FeedbackOut(id=f.id, order_id=o.id, order_number=o.reference, location_id=o.location_id,
                       customer_name=db.get(Customer, f.customer_id).full_name if staff else None, kind=f.kind.value, category=f.category,
                       rating=f.rating, comment=f.comment, status=f.status.value, admin_response=f.admin_response, responded_at=f.responded_at,
                       resolved_at=f.resolved_at, created_at=f.created_at)


def return_out(db: Session, r: ReturnRequest, detail: bool = False, staff: bool = True) -> ReturnOut:
    o = db.get(Order, r.order_id)
    refund_status = db.scalar(select(RefundRequest.status).where(RefundRequest.id == r.refund_request_id)) if r.refund_request_id else None
    out = ReturnOut(id=r.id, reference=r.reference, order_id=o.id, order_number=o.reference, customer_id=r.customer_id,
                    customer_name=db.get(Customer, r.customer_id).full_name if staff else None, location_id=r.location_id, status=r.status.value,
                    reason=r.reason, comment=r.comment, currency=r.currency, payment_method=o.payment_method.value,
                    items_refund_minor=r.items_refund_minor, shipping_refund_minor=r.shipping_refund_minor, refund_method=r.refund_method,
                    refund_request_id=r.refund_request_id, refund_status=refund_status.value if refund_status else None,
                    offline_refund_reference=r.offline_refund_reference, pickup_carrier=r.pickup_carrier, pickup_tracking_ref=r.pickup_tracking_ref,
                    pickup_date=r.pickup_date, decision_note=r.decision_note, decided_at=r.decided_at, received_at=r.received_at,
                    inspected_at=r.inspected_at, refunded_at=r.refunded_at, created_at=r.created_at)
    if detail:
        out.items = [ReturnItemOut.model_validate(i, from_attributes=True) for i in db.scalars(select(ReturnItem).where(ReturnItem.return_id == r.id).order_by(ReturnItem.id))]
        out.image_ids = list(db.scalars(select(ReturnImage.id).where(ReturnImage.return_id == r.id).order_by(ReturnImage.id)))
        evs = db.scalars(select(ReturnEvent).where(ReturnEvent.return_id == r.id).order_by(ReturnEvent.id))
        out.events = [ReturnEventOut.model_validate({"id": e.id, "event": e.event, "from_status": e.from_status, "to_status": e.to_status, "details": e.details,
                       "created_at": e.created_at, "actor": ("customer" if e.actor_customer_id else
                                                             (db.get(User, e.actor_user_id).full_name if e.actor_user_id and staff else
                                                              ("staff" if e.actor_user_id else "system")))}) for e in evs]
    return out


# --- public reviews -----------------------------------------------------------------------------------------------------

@shop_reviews.get("/products/{product_id}/reviews", response_model=ReviewSummaryOut)
def product_reviews(org_code: str, product_id: int, limit: int = Query(20, le=100), offset: int = 0, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    if db.scalar(select(Product.id).where(Product.id == product_id, Product.org_id == org.id)) is None:
        raise HTTPException(404, "Product not found")
    pub = (ProductReview.product_id == product_id, ProductReview.status == ReviewStatus.PUBLISHED)
    dist = dict(db.execute(select(ProductReview.rating, func.count()).where(*pub).group_by(ProductReview.rating)).all())
    n = sum(dist.values())
    rows = db.scalars(select(ProductReview).where(*pub).order_by(ProductReview.created_at.desc(), ProductReview.id.desc()).limit(limit).offset(offset))
    return ReviewSummaryOut(product_id=product_id, rating_count=n, rating_avg=round(sum(k * v for k, v in dist.items()) / n, 1) if n else None,
                            distribution={str(k): dist.get(k, 0) for k in range(1, 6)}, reviews=[review_out(db, r, public=True) for r in rows])


# --- customer: reviews ----------------------------------------------------------------------------------------------------

@customer_fr.get("/reviews", response_model=list[ReviewOut])
def my_reviews(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    return [review_out(db, r) for r in db.scalars(select(ProductReview).where(ProductReview.customer_id == c.id).order_by(ProductReview.id.desc()))]


@customer_fr.post("/reviews", response_model=ReviewOut, status_code=201)
def post_review(body: ReviewIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    rate_limit(f"review:{c.id}", 10)
    with _tx(db):
        r = svc.create_review(db, c, body.product_id, body.rating, body.title, body.body)
    return review_out(db, r)


@customer_fr.patch("/reviews/{review_id}", response_model=ReviewOut)
def patch_review(review_id: int, body: ReviewEditIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Nothing to change")
    with _tx(db):
        r = svc.edit_review(db, c, review_id, changes)
    return review_out(db, r)


@customer_fr.delete("/reviews/{review_id}", response_model=ReviewOut)
def delete_review(review_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        r = svc.remove_review(db, c, review_id)
    return review_out(db, r)


@customer_fr.post("/reviews/{review_id}/report", status_code=204)
def report_review(review_id: int, body: ReviewReportIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    rate_limit(f"report:{c.id}", 20)
    with _tx(db):
        svc.report_review(db, c, review_id, body.reason, body.note)
    return Response(status_code=204)


# --- customer: order feedback / complaints ------------------------------------------------------------------------------

@customer_fr.get("/orders/{order_id}/feedback", response_model=list[FeedbackOut])
def my_order_feedback(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    svc._own_order(db, c, order_id)
    rows = db.scalars(select(OrderFeedback).where(OrderFeedback.order_id == order_id, OrderFeedback.customer_id == c.id).order_by(OrderFeedback.id))
    return [feedback_out(db, f, staff=False) for f in rows]


@customer_fr.post("/orders/{order_id}/feedback", response_model=FeedbackOut, status_code=201)
def post_feedback(order_id: int, body: FeedbackIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    rate_limit(f"feedback:{c.id}", 10)
    with _tx(db):
        f = svc.submit_feedback(db, c, order_id, FeedbackKind(body.kind), body.category, body.rating, body.comment)
    return feedback_out(db, f, staff=False)


# --- customer: returns --------------------------------------------------------------------------------------------------

@customer_fr.get("/orders/{order_id}/return-eligibility", response_model=list[EligibilityOut])
def return_eligibility(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = svc.eligibility(db, svc._own_order(db, c, order_id))
    return out


@customer_fr.post("/orders/{order_id}/returns", response_model=ReturnOut, status_code=201)
def request_return(order_id: int, body: ReturnIn, response: Response, c: Customer = Depends(current_customer), db: Session = Depends(get_db),
                   key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100)):
    rate_limit(f"return:{c.id}", 10)
    with _tx(db):
        r, replay = svc.create_return(db, c, order_id, [i.model_dump() for i in body.items], body.reason, body.comment, body.images_base64, key)
    if replay:
        response.status_code = 200
    return return_out(db, r, detail=True, staff=False)


@customer_fr.get("/returns", response_model=list[ReturnOut])
def my_returns(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    return [return_out(db, r, staff=False) for r in db.scalars(select(ReturnRequest).where(ReturnRequest.customer_id == c.id).order_by(ReturnRequest.id.desc()))]


@customer_fr.get("/returns/{return_id}", response_model=ReturnOut)
def my_return(return_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    r = db.scalar(select(ReturnRequest).where(ReturnRequest.id == return_id, ReturnRequest.customer_id == c.id))
    if r is None:
        raise HTTPException(404, "Return not found")
    return return_out(db, r, detail=True, staff=False)


@customer_fr.post("/returns/{return_id}/cancel", response_model=ReturnOut)
def cancel_return(return_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        r = svc.customer_cancel(db, c, return_id)
    return return_out(db, r, detail=True, staff=False)


# --- staff: reviews & feedback ------------------------------------------------------------------------------------------

@feedback.get("/reviews", response_model=list[ReviewOut])
def list_reviews(status: str | None = None, reported: bool = False, rating: int | None = None, product_id: int | None = None,
                 limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = MOD):
    stmt = select(ProductReview).where(ProductReview.org_id == user.org_id)
    if status:
        stmt = stmt.where(ProductReview.status == ReviewStatus(status))
    if reported:
        stmt = stmt.where(ProductReview.report_count > 0)
    if rating:
        stmt = stmt.where(ProductReview.rating == rating)
    if product_id:
        stmt = stmt.where(ProductReview.product_id == product_id)
    return [review_out(db, r) for r in db.scalars(stmt.order_by(ProductReview.id.desc()).limit(limit).offset(offset))]


@feedback.post("/reviews/{review_id}/moderate", response_model=ReviewOut)
def moderate(review_id: int, body: ModerateIn, db: Session = Depends(get_db), user: User = MOD):
    with _tx(db):
        r = svc.moderate_review(db, user, review_id, body.action, body.note)
    return review_out(db, r)


@feedback.post("/reviews/{review_id}/respond", response_model=ReviewOut)
def respond(review_id: int, body: RespondIn, db: Session = Depends(get_db), user: User = MOD):
    with _tx(db):
        r = svc.respond_review(db, user, review_id, body.response)
    return review_out(db, r)


@feedback.get("/items", response_model=list[FeedbackOut])
def list_feedback(kind: str | None = None, status: str | None = None, limit: int = Query(50, le=200), offset: int = 0,
                  db: Session = Depends(get_db), user: User = MOD):
    stmt = select(OrderFeedback).where(OrderFeedback.org_id == user.org_id,
                                       OrderFeedback.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id)))
    if kind:
        stmt = stmt.where(OrderFeedback.kind == FeedbackKind(kind))
    if status:
        stmt = stmt.where(OrderFeedback.status == FeedbackStatus(status))
    return [feedback_out(db, f) for f in db.scalars(stmt.order_by(OrderFeedback.id.desc()).limit(limit).offset(offset))]


@feedback.post("/items/{feedback_id}", response_model=FeedbackOut)
def handle(feedback_id: int, body: FeedbackHandleIn, db: Session = Depends(get_db), user: User = MOD):
    if body.status is None and not body.response:
        raise HTTPException(422, "Nothing to change")
    with _tx(db):
        f = svc.handle_feedback(db, user, feedback_id, FeedbackStatus(body.status) if body.status else None, body.response)
    return feedback_out(db, f)


@feedback.get("/summary", response_model=FeedbackSummaryOut)
def summary(days: int = Query(30, ge=1, le=366), db: Session = Depends(get_db), user: User = MOD):
    since = utcnow() - timedelta(days=days)
    rv = ProductReview.org_id == user.org_id
    reviews = {s.value: n for s, n in db.execute(select(ProductReview.status, func.count()).where(rv).group_by(ProductReview.status)).all()}
    dist = dict(db.execute(select(ProductReview.rating, func.count()).where(rv, ProductReview.status == ReviewStatus.PUBLISHED)
                           .group_by(ProductReview.rating)).all())
    n = sum(dist.values())
    vis = OrderFeedback.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id))
    fb = db.execute(select(func.count(), func.avg(OrderFeedback.rating)).where(vis, OrderFeedback.kind == FeedbackKind.FEEDBACK,
                                                                               OrderFeedback.created_at >= since)).one()
    comp = {s.value: k for s, k in db.execute(select(OrderFeedback.status, func.count()).where(vis, OrderFeedback.kind == FeedbackKind.COMPLAINT)
                                                .group_by(OrderFeedback.status)).all()}
    comp_cat = dict(db.execute(select(OrderFeedback.category, func.count()).where(vis, OrderFeedback.kind == FeedbackKind.COMPLAINT,
                                                                                  OrderFeedback.created_at >= since).group_by(OrderFeedback.category)).all())
    rvis = ReturnRequest.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id))
    rets = {s.value: k for s, k in db.execute(select(ReturnRequest.status, func.count()).where(rvis).group_by(ReturnRequest.status)).all()}
    reasons = dict(db.execute(select(ReturnRequest.reason, func.count()).where(rvis, ReturnRequest.created_at >= since).group_by(ReturnRequest.reason)).all())
    refunded = [{"currency": cur, "method": m, "amount_minor": int(a or 0), "count": k} for cur, m, a, k in db.execute(
        select(ReturnRequest.currency, ReturnRequest.refund_method, func.sum(ReturnRequest.items_refund_minor + ReturnRequest.shipping_refund_minor),
               func.count()).where(rvis, ReturnRequest.status == ReturnStatus.REFUNDED, ReturnRequest.refunded_at >= since)
        .group_by(ReturnRequest.currency, ReturnRequest.refund_method)).all()]
    restocked = db.scalar(select(func.coalesce(func.sum(ReturnItem.restocked_quantity), 0)).join(ReturnRequest).where(
        rvis, ReturnRequest.inspected_at >= since)) or 0
    return FeedbackSummaryOut(
        days=days, reviews=reviews, rating_avg=round(sum(k * v for k, v in dist.items()) / n, 2) if n else None,
        rating_distribution={str(k): dist.get(k, 0) for k in range(1, 6)},
        reported_pending=db.scalar(select(func.count()).where(rv, ProductReview.status == ReviewStatus.PENDING, ProductReview.report_count > 0)) or 0,
        feedback_count=fb[0], feedback_rating_avg=round(float(fb[1]), 2) if fb[1] is not None else None, complaints=comp, complaints_by_category=comp_cat,
        returns=rets, returns_by_reason=reasons, refunded=refunded, restocked_units=int(restocked),
        definitions={"rating_avg": "Mean star rating of published, verified-purchase reviews (all time, organization-wide)",
                     "refunded": "Returns whose refund is confirmed (online: provider-confirmed; cash: staff-recorded payout) in the period",
                     "restocked_units": "Returned units put back into sellable stock after inspection in the period",
                     "complaints": "Current complaint counts by status (all time, your branches)"})


# --- staff: returns -----------------------------------------------------------------------------------------------------

@returns.get("/policies", response_model=list[PolicyOut])
def list_policies(db: Session = Depends(get_db), user: User = RET):
    rows = db.execute(select(ReturnPolicy, Category.name).outerjoin(Category, Category.id == ReturnPolicy.category_id)
                      .where(ReturnPolicy.org_id == user.org_id).order_by(ReturnPolicy.category_id.nulls_first())).all()
    return [PolicyOut(id=p.id, category_id=p.category_id, category_name=name, returnable=p.returnable, window_days=p.window_days,
                      requires_images=p.requires_images, refund_shipping=p.refund_shipping, updated_at=p.updated_at) for p, name in rows]


@returns.put("/policies", response_model=PolicyOut)
def put_policy(body: PolicyIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    with _tx(db):
        p = svc.upsert_policy(db, user, body.category_id, svc.upsert_policy_values(body.model_dump()))
    return PolicyOut(id=p.id, category_id=p.category_id, returnable=p.returnable, window_days=p.window_days, requires_images=p.requires_images,
                     refund_shipping=p.refund_shipping, updated_at=p.updated_at,
                     category_name=db.scalar(select(Category.name).where(Category.id == p.category_id)) if p.category_id else None)


@returns.get("", response_model=list[ReturnOut])
def list_returns(status: str | None = None, refund: bool = False, q: str | None = None, limit: int = Query(50, le=200), offset: int = 0,
                 db: Session = Depends(get_db), user: User = RET):
    stmt = select(ReturnRequest).where(ReturnRequest.org_id == user.org_id,
                                       ReturnRequest.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id)))
    if status:
        stmt = stmt.where(ReturnRequest.status == ReturnStatus(status))
    if refund:
        stmt = stmt.where(ReturnRequest.status.in_([ReturnStatus.INSPECTED, ReturnStatus.REFUND_PENDING, ReturnStatus.REFUNDED]))
    if q:
        stmt = stmt.where(ReturnRequest.reference.ilike(f"%{q.strip()}%"))
    return [return_out(db, r) for r in db.scalars(stmt.order_by(ReturnRequest.id.desc()).limit(limit).offset(offset))]


@returns.get("/{return_id}", response_model=ReturnOut)
def get_return(return_id: int, db: Session = Depends(get_db), user: User = RET):
    with _tx(db):
        r = svc.staff_return(db, user, return_id, lock=False)
    return return_out(db, r, detail=True)


@returns.get("/{return_id}/images/{image_id}")
def return_image(return_id: int, image_id: int, thumb: bool = False, db: Session = Depends(get_db), user: User = RET):
    with _tx(db):
        svc.staff_return(db, user, return_id, lock=False)
    img = db.scalar(select(ReturnImage).where(ReturnImage.id == image_id, ReturnImage.return_id == return_id))
    if img is None:
        raise HTTPException(404, "Image not found")
    try:
        data = media.media_storage().get(img.thumb_key if thumb else img.storage_key)
    except media.MediaError:
        raise HTTPException(404, "Image not found")
    return Response(data, media_type="image/webp", headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@returns.post("/{return_id}/decision", response_model=ReturnOut)
def decision(return_id: int, body: DecisionIn, db: Session = Depends(get_db), user: User = RET):
    with _tx(db):
        r = svc.decide(db, user, return_id, body.approve, body.note)
    return return_out(db, r, detail=True)


@returns.post("/{return_id}/logistics", response_model=ReturnOut)
def logistics(return_id: int, body: LogisticsIn, db: Session = Depends(get_db), user: User = RET):
    with _tx(db):
        r = svc.logistics(db, user, return_id, body.step, body.carrier, body.tracking_ref, body.pickup_date)
    return return_out(db, r, detail=True)


@returns.post("/{return_id}/inspect", response_model=ReturnOut)
def inspect(return_id: int, body: InspectIn, db: Session = Depends(get_db), user: User = RET):
    with _tx(db):
        r = svc.inspect(db, user, return_id, [i.model_dump() for i in body.items])
    return return_out(db, r, detail=True)


@returns.post("/{return_id}/refund", response_model=ReturnOut)
def refund(return_id: int, body: RefundIn, db: Session = Depends(get_db), user: User = RET):
    with _tx(db):
        r = svc.refund(db, user, return_id, body.offline_reference)
    return return_out(db, r, detail=True)


@returns.post("/{return_id}/refund/sync", response_model=ReturnOut)
def refund_sync(return_id: int, db: Session = Depends(get_db), user: User = RET):
    """Re-check a pending provider refund (webhooks normally complete it)."""
    from app.services import payments
    with _tx(db):
        r = svc.staff_return(db, user, return_id)
        if r.refund_request_id is None or r.status != ReturnStatus.REFUND_PENDING:
            raise HTTPException(409, "No pending provider refund for this return")
        payments.sync_refund(db, user, r.refund_request_id)
    db.refresh(r)
    return return_out(db, r, detail=True)
