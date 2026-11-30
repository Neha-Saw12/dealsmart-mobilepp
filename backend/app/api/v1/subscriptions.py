"""Membership endpoints.

/shop/{org}/subscription-plans        public plan catalogue (active, within effective dates)
/customer/subscriptions...            customer token; own memberships only
/subscriptions/...                    staff: plans, members, renewals, reports (subscriptions:read / :manage)
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.commerce import _tx, current_customer
from app.api.v1.payments import limit as rate_limit
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm, has_permission
from app.models import (
    Customer, CustomerSubscription, PlanStatus, SubPaymentStatus, SubscriptionEntitlement, SubscriptionEvent, SubscriptionPayment,
    SubscriptionPlan, SubscriptionRefund, SubscriptionStatus, User,
)
from app.models.common import utcnow
from app.models.subscriptions import LIVE
from app.schemas import (
    CustomerCancelIn, PlanIn, PlanOut, PlanUpdate, ReasonIn, StaffCancelIn, SubscribeIn, SubscriptionCheckoutOut,
    SubscriptionDetailOut, SubscriptionOut, SubscriptionPaymentOut, SubscriptionRefundOut, VerifyPaymentIn,
)
from app.services import subscriptions as svc
from app.services.payment_provider import configured, get_provider
from app.services.transfers import TransferError

shop_plans = APIRouter(prefix="/shop/{org_code}", tags=["shop"])
customer_subs = APIRouter(prefix="/customer/subscriptions", tags=["customer subscriptions"])
admin = APIRouter(prefix="/subscriptions", tags=["subscriptions"])
S = SubscriptionStatus


def plan_out(db: Session, p: SubscriptionPlan, with_count: bool = False) -> PlanOut:
    amount, tax = svc.charge(p)
    count = db.scalar(select(func.count(CustomerSubscription.id)).where(CustomerSubscription.plan_id == p.id,
                                                                        CustomerSubscription.status.in_(LIVE))) if with_count else None
    return PlanOut(id=p.id, code=p.code, name=p.name, description=p.description, duration_months=p.duration_months, currency=p.currency,
                   price=p.price, tax_rate_pct=p.tax_rate_pct, prices_include_tax=p.prices_include_tax, amount_minor=amount, tax_minor=tax,
                   status=p.status.value, effective_from=p.effective_from, effective_until=p.effective_until, grace_days=p.grace_days,
                   refund_window_days=p.refund_window_days, benefits=svc.plan_benefits(db, p.id), purchasable=svc.purchasable(p),
                   live_subscribers=count, created_at=p.created_at, updated_at=p.updated_at)


def sub_out(db: Session, s: CustomerSubscription, viewer: User | Customer | None = None) -> SubscriptionOut:
    now = utcnow()
    renewal_open = (s.status == S.PAST_DUE) or (s.status == S.ACTIVE and not s.cancel_at_period_end and s.current_period_end is not None
                                               and s.current_period_end - now <= timedelta(days=settings.subscription_renewal_window_days))
    c = db.get(Customer, s.customer_id)
    show_email = isinstance(viewer, Customer) or (isinstance(viewer, User) and has_permission(viewer.role, Perm.SUBSCRIPTIONS_MANAGE))
    return SubscriptionOut(id=s.id, customer_id=s.customer_id, customer_name=c.full_name, customer_email=c.email if show_email else None,
                           plan_id=s.plan_id, plan_name=s.plan_name, status=s.status.value, duration_months=s.duration_months,
                           currency=s.currency, price_minor=s.price_minor, tax_minor=s.tax_minor, benefits=s.benefits, started_at=s.started_at,
                           current_period_start=s.current_period_start, current_period_end=s.current_period_end,
                           cancel_at_period_end=s.cancel_at_period_end, cancellation_requested=s.cancellation_requested,
                           cancel_reason=s.cancel_reason, cancelled_at=s.cancelled_at, renewals=s.renewals, grace_days=s.grace_days,
                           refund_window_days=s.refund_window_days, renewal_open=renewal_open,
                           renewal_due=s.reminder_sent_for is not None and s.reminder_sent_for == s.current_period_end, created_at=s.created_at)


def active_benefits(db: Session, s: CustomerSubscription) -> list[dict]:
    if s.status != S.ACTIVE:
        return []
    now = utcnow()
    rows = db.scalars(select(SubscriptionEntitlement).where(SubscriptionEntitlement.subscription_id == s.id,
                                                            SubscriptionEntitlement.revoked_at.is_(None), SubscriptionEntitlement.valid_from <= now,
                                                            SubscriptionEntitlement.valid_until > now))
    titles = {b["kind"]: b for b in s.benefits}
    return [{"kind": e.kind.value, "title": titles.get(e.kind.value, {}).get("title", e.kind.value), "config": e.config,
             "valid_until": e.valid_until, "applied_to_orders": e.kind.value == "free_delivery",
             "note": None if e.kind.value == "free_delivery" else "Informational: not applied to orders automatically yet"} for e in rows]


def checkout_out(db: Session, s: CustomerSubscription, pay: SubscriptionPayment, c: Customer) -> SubscriptionCheckoutOut:
    return SubscriptionCheckoutOut(subscription=sub_out(db, s, c), payment_id=pay.id, payment_status=pay.status.value, provider=pay.provider,
                                   key_id=get_provider().key_id if configured() else None, provider_order_id=pay.provider_order_id,
                                   amount_minor=pay.amount_minor, currency=pay.currency, expires_at=pay.expires_at, failure_reason=pay.failure_reason)


# --- public plans -----------------------------------------------------------------------------------------------------

@shop_plans.get("/subscription-plans", response_model=list[PlanOut])
def public_plans(org_code: str, db: Session = Depends(get_db)):
    with _tx(db):
        org = svc.org_of(db, org_code)
    plans = db.scalars(select(SubscriptionPlan).where(SubscriptionPlan.org_id == org.id, SubscriptionPlan.status == PlanStatus.ACTIVE)
                       .order_by(SubscriptionPlan.duration_months, SubscriptionPlan.price))
    return [plan_out(db, p) for p in plans if svc.purchasable(p)]


@shop_plans.get("/subscription-plans/{plan_id}", response_model=PlanOut)
def public_plan(org_code: str, plan_id: int, db: Session = Depends(get_db)):
    with _tx(db):
        org = svc.org_of(db, org_code)
    p = db.scalar(select(SubscriptionPlan).where(SubscriptionPlan.id == plan_id, SubscriptionPlan.org_id == org.id))
    if p is None or not svc.purchasable(p):
        raise HTTPException(404, "Plan not found")
    return plan_out(db, p)


# --- customer ---------------------------------------------------------------------------------------------------------

@customer_subs.post("", response_model=SubscriptionCheckoutOut, status_code=201)
def subscribe(body: SubscribeIn, response: Response, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
              c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Creates a PENDING_PAYMENT membership and its Razorpay order. Benefits start only after a verified capture."""
    rate_limit(f"cust:{c.id}", settings.customer_payment_requests_per_minute)
    with _tx(db):
        sub, pay, replay = svc.subscribe(db, c, body.plan_id, key)
        out = checkout_out(db, sub, pay, c)
    if pay.status == SubPaymentStatus.FAILED:
        raise HTTPException(502, {"message": "The payment provider is unavailable; try again", "subscription_id": sub.id})
    if replay:
        response.status_code = 200
    return out


@customer_subs.get("", response_model=list[SubscriptionOut])
def my_subscriptions(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    return [sub_out(db, s, c) for s in db.scalars(select(CustomerSubscription).where(CustomerSubscription.customer_id == c.id)
                                                  .order_by(CustomerSubscription.id.desc()))]


@customer_subs.get("/current")
def my_membership(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    s = db.scalar(select(CustomerSubscription).where(CustomerSubscription.customer_id == c.id, CustomerSubscription.status.in_(LIVE)))
    if s is None:
        return {"subscription": None, "benefits": []}
    return {"subscription": sub_out(db, s, c).model_dump(mode="json"), "benefits": active_benefits(db, s)}


@customer_subs.get("/{sub_id}", response_model=SubscriptionDetailOut)
def my_subscription(sub_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        s = svc.customer_sub(db, c, sub_id)
    return _detail(db, s, c, customer_view=True)


@customer_subs.post("/{sub_id}/payments/verify", response_model=SubscriptionOut)
def verify(sub_id: int, body: VerifyPaymentIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Checkout handler response: signature checked, then the payment is fetched from Razorpay (the proof)."""
    rate_limit(f"cust:{c.id}", settings.customer_payment_requests_per_minute)
    with _tx(db):
        s = svc.verify(db, c, sub_id, body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature)
        out = sub_out(db, s, c)
    return out


@customer_subs.post("/{sub_id}/renew", response_model=SubscriptionCheckoutOut, status_code=201)
def renew(sub_id: int, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
          c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    rate_limit(f"cust:{c.id}", settings.customer_payment_requests_per_minute)
    with _tx(db):
        s, pay = svc.renew(db, c, sub_id, key)
        out = checkout_out(db, s, pay, c)
    if pay.status == SubPaymentStatus.FAILED:
        raise HTTPException(502, "The payment provider is unavailable; try again")
    return out


@customer_subs.post("/{sub_id}/payments/resume", response_model=SubscriptionCheckoutOut)
def resume_payment(sub_id: int, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
                   c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Interrupted payment (app closed, network lost): first checks earlier attempts with the provider (a paid one is
    applied, never charged again), then returns the live attempt or one new attempt. payment_status=captured means
    nothing is left to pay."""
    rate_limit(f"cust:{c.id}", settings.customer_payment_requests_per_minute)
    with _tx(db):
        s, pay = svc.resume_payment(db, c, sub_id, key)
        out = checkout_out(db, s, pay, c)
    if pay.status == SubPaymentStatus.FAILED:
        raise HTTPException(502, "The payment provider is unavailable; try again")
    return out


@customer_subs.post("/{sub_id}/cancel", response_model=SubscriptionOut)
def cancel(sub_id: int, body: CustomerCancelIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = sub_out(db, svc.customer_cancel(db, c, sub_id, body.mode, body.reason), c)
    return out


def _detail(db: Session, s: CustomerSubscription, viewer, customer_view: bool = False) -> SubscriptionDetailOut:
    q = lambda m: db.scalars(select(m).where(m.subscription_id == s.id).order_by(m.id)).all()  # noqa: E731
    events = q(SubscriptionEvent)
    if customer_view:   # internal staff / reconciliation details are not shown to customers
        events = [e for e in events if not e.event.startswith(("stale_", "capture_", "payment_amount"))]
    _, why = svc.refundable_payment(db, s)
    return SubscriptionDetailOut(subscription=sub_out(db, s, viewer), payments=q(SubscriptionPayment), refunds=q(SubscriptionRefund),
                                 events=events, refund_eligibility=why, active_benefits=active_benefits(db, s))


# --- staff ------------------------------------------------------------------------------------------------------------

READ = Depends(require_permission(Perm.SUBSCRIPTIONS_READ))
MANAGE = Depends(require_permission(Perm.SUBSCRIPTIONS_MANAGE))


@admin.get("/plans", response_model=list[PlanOut])
def list_plans(db: Session = Depends(get_db), user: User = READ):
    return [plan_out(db, p, True) for p in db.scalars(select(SubscriptionPlan).where(SubscriptionPlan.org_id == user.org_id)
                                                      .order_by(SubscriptionPlan.duration_months, SubscriptionPlan.id))]


@admin.post("/plans", response_model=PlanOut, status_code=201)
def create_plan(body: PlanIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        p = svc.create_plan(db, user, body.model_dump(mode="python"))
        out = plan_out(db, p, True)
    return out


@admin.patch("/plans/{plan_id}", response_model=PlanOut)
def update_plan(plan_id: int, body: PlanUpdate, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        p = svc.update_plan(db, user, plan_id, body.model_dump(exclude_unset=True))
        out = plan_out(db, p, True)
    return out


@admin.get("", response_model=list[SubscriptionOut])
def list_subscriptions(status: S | None = None, plan_id: int | None = None, q: str | None = Query(None, max_length=100),
                       limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = READ):
    stmt = select(CustomerSubscription).join(Customer, Customer.id == CustomerSubscription.customer_id).where(CustomerSubscription.org_id == user.org_id)
    if status:
        stmt = stmt.where(CustomerSubscription.status == status)
    if plan_id:
        stmt = stmt.where(CustomerSubscription.plan_id == plan_id)
    if q:
        stmt = stmt.where(Customer.full_name.ilike(f"%{q.strip()}%") | Customer.email.ilike(f"%{q.strip()}%"))
    return [sub_out(db, s, user) for s in db.scalars(stmt.order_by(CustomerSubscription.id.desc()).limit(limit).offset(offset))]


@admin.get("/summary")
def summary(days: int = Query(30, ge=1, le=366), db: Session = Depends(get_db), user: User = READ):
    """Real counts and verified money only (captured membership payments minus provider-confirmed refunds)."""
    now = utcnow()
    since = now - timedelta(days=days)
    org = CustomerSubscription.org_id == user.org_id
    by_status = {k.value: v for k, v in db.execute(select(CustomerSubscription.status, func.count()).where(org).group_by(CustomerSubscription.status))}
    expiring = db.scalar(select(func.count()).select_from(CustomerSubscription).where(
        org, CustomerSubscription.status == S.ACTIVE, CustomerSubscription.current_period_end <= now + timedelta(days=settings.subscription_renewal_window_days)))
    renewed = db.scalar(select(func.count()).select_from(SubscriptionPayment).where(
        SubscriptionPayment.org_id == user.org_id, SubscriptionPayment.kind == "renewal", SubscriptionPayment.applied_at >= since,
        SubscriptionPayment.status == SubPaymentStatus.CAPTURED))
    ended = db.scalar(select(func.count()).select_from(SubscriptionEvent).where(
        SubscriptionEvent.org_id == user.org_id, SubscriptionEvent.created_at >= since, SubscriptionEvent.event.in_(["expired", "past_due"])))
    captured = dict(db.execute(select(SubscriptionPayment.currency, func.sum(SubscriptionPayment.amount_minor)).where(
        SubscriptionPayment.org_id == user.org_id, SubscriptionPayment.status == SubPaymentStatus.CAPTURED,
        SubscriptionPayment.captured_at >= since).group_by(SubscriptionPayment.currency)).all())
    refunded = dict(db.execute(select(SubscriptionRefund.currency, func.sum(SubscriptionRefund.amount_minor)).where(
        SubscriptionRefund.org_id == user.org_id, SubscriptionRefund.status == "processed", SubscriptionRefund.processed_at >= since)
        .group_by(SubscriptionRefund.currency)).all())
    plans = db.execute(select(CustomerSubscription.plan_id, CustomerSubscription.plan_name, func.count()).where(
        org, CustomerSubscription.status == S.ACTIVE).group_by(CustomerSubscription.plan_id, CustomerSubscription.plan_name)).all()
    revenue = [{"currency": cur, "captured_minor": int(captured.get(cur, 0)), "refunded_minor": int(refunded.get(cur, 0)),
                "net_minor": int(captured.get(cur, 0)) - int(refunded.get(cur, 0))} for cur in sorted(set(captured) | set(refunded))]
    return {"period_days": days, "by_status": by_status, "active": by_status.get("active", 0), "expiring_soon": expiring,
            "renewals": renewed, "renewal_rate_pct": round(renewed * 100 / (renewed + ended), 1) if (renewed + ended) else None,
            "terms_ended_without_renewal": ended, "cancelled": by_status.get("cancelled", 0), "expired": by_status.get("expired", 0),
            "plan_distribution": [{"plan_id": p, "plan_name": n, "active": c} for p, n, c in plans], "verified_revenue": revenue,
            "definitions": {"renewal_rate_pct": "renewal payments applied / (renewals + terms that ended (past due or expired)) in the period",
                            "verified_revenue": "captured membership payments minus provider-confirmed refunds in the period"}}


@admin.get("/renewals")
def renewals(days: int = Query(30, ge=1, le=366), db: Session = Depends(get_db), user: User = READ):
    now = utcnow()
    upcoming = db.scalars(select(CustomerSubscription).where(CustomerSubscription.org_id == user.org_id, CustomerSubscription.status.in_([S.ACTIVE, S.PAST_DUE]),
                                                             CustomerSubscription.current_period_end <= now + timedelta(days=days))
                          .order_by(CustomerSubscription.current_period_end).limit(200)).all()
    history = db.scalars(select(SubscriptionPayment).where(SubscriptionPayment.org_id == user.org_id, SubscriptionPayment.kind == "renewal")
                         .order_by(SubscriptionPayment.id.desc()).limit(100)).all()
    issues = db.scalars(select(SubscriptionPayment).where(SubscriptionPayment.org_id == user.org_id,
                                                          SubscriptionPayment.status.in_([SubPaymentStatus.FAILED, SubPaymentStatus.EXPIRED]),
                                                          SubscriptionPayment.created_at >= now - timedelta(days=days))
                        .order_by(SubscriptionPayment.id.desc()).limit(100)).all()
    dump = lambda rows: [SubscriptionPaymentOut.model_validate(p).model_dump(mode="json") | {"subscription_id": p.subscription_id} for p in rows]  # noqa: E731
    return {"upcoming": [sub_out(db, s, user).model_dump(mode="json") for s in upcoming], "history": dump(history), "payment_issues": dump(issues)}


@admin.get("/{sub_id}", response_model=SubscriptionDetailOut)
def subscription_detail(sub_id: int, db: Session = Depends(get_db), user: User = READ):
    s = db.scalar(select(CustomerSubscription).where(CustomerSubscription.id == sub_id, CustomerSubscription.org_id == user.org_id))
    if s is None:
        raise HTTPException(404, "Subscription not found")
    return _detail(db, s, user)


@admin.get("/plans/{plan_id}/history", response_model=list[SubscriptionOut])
def plan_enrollments(plan_id: int, db: Session = Depends(get_db), user: User = READ):
    return [sub_out(db, s, user) for s in db.scalars(select(CustomerSubscription).where(
        CustomerSubscription.org_id == user.org_id, CustomerSubscription.plan_id == plan_id).order_by(CustomerSubscription.id.desc()).limit(500))]


@admin.post("/{sub_id}/cancel", response_model=SubscriptionOut)
def staff_cancel(sub_id: int, body: StaffCancelIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = sub_out(db, svc.staff_cancel(db, user, sub_id, body.policy, body.reason, body.refund), user)
    return out


@admin.post("/{sub_id}/suspend", response_model=SubscriptionOut)
def suspend(sub_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = sub_out(db, svc.suspend(db, user, sub_id, body.reason), user)
    return out


@admin.post("/{sub_id}/reinstate", response_model=SubscriptionOut)
def reinstate(sub_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = sub_out(db, svc.reinstate(db, user, sub_id, body.reason), user)
    return out


@admin.post("/{sub_id}/migrate-terms", response_model=SubscriptionOut)
def migrate_terms(sub_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = sub_out(db, svc.migrate_terms(db, user, sub_id, body.reason), user)
    return out


@admin.post("/refunds/{refund_id}/sync", response_model=SubscriptionRefundOut)
def sync_refund(refund_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REFUNDS_INITIATE))):
    with _tx(db):
        r = svc.sync_refund(db, user, refund_id)
    return r


@admin.post("/refunds/{refund_id}/execute", response_model=SubscriptionRefundOut)
def execute_refund(refund_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REFUNDS_INITIATE))):
    """Sends a REQUESTED refund (e.g. a payment captured after cancellation) to the provider."""
    with _tx(db):
        r = db.scalar(select(SubscriptionRefund).where(SubscriptionRefund.id == refund_id, SubscriptionRefund.org_id == user.org_id).with_for_update())
        if r is None:
            raise TransferError(404, "Refund not found")
        r = svc.execute_refund(db, user, r)
    return r
