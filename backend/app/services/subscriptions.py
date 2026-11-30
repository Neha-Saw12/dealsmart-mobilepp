"""Customer memberships: prepaid fixed-term subscriptions with manual renewal.

Payments reuse the Phase 7B Razorpay stack (provider client, checkout-signature + server-side payment lookup, signed
webhook inbox with dedup, outbox worker, reconciliation records). The 7B attempt / transaction / refund tables are bound
to customer orders (non-null order FKs), so membership payments have their own tables with the same rules:
  * a term is granted only after a provider-verified capture of the exact snapshotted amount and currency;
  * a payment grants its term exactly once (`applied_at`), whatever the number of verify calls / webhook retries;
  * at most one live payment per subscription (DB partial unique index) -> no duplicate renewal charges;
  * a capture that arrives after cancellation / expiry never re-activates: it becomes a refund request + reconciliation record;
  * refunds are sent only by authorized staff, are idempotent by receipt, and complete only when the provider confirms.
True auto-debit (Razorpay Subscriptions with mandates) is NOT implemented; see the report.
"""
import calendar
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import Perm, has_permission
from app.models import (
    BenefitKind, Customer, CustomerSubscription, Organization, PlanBenefit, PlanStatus, ReconKind, SubPaymentStatus,
    SubscriptionEntitlement, SubscriptionEvent, SubscriptionPayment, SubscriptionPlan, SubscriptionRefund, SubscriptionStatus,
    User,
)
from app.models.common import utcnow
from app.models.subscriptions import DURATIONS, ENFORCED_BENEFITS, LIVE, TRANSITIONS
from app.services import audit
from app.services.payment_provider import ProviderError
from app.services.payments import _recon, provider, to_minor
from app.services.transfers import TransferError

S = SubscriptionStatus
TOPIC_SUBSCRIPTION = "subscription.payment"
RANK = {SubPaymentStatus.FAILED: 0, SubPaymentStatus.AUTHORIZED: 1, SubPaymentStatus.CAPTURED: 2}
PROVIDER_STATUS = {"authorized": SubPaymentStatus.AUTHORIZED, "captured": SubPaymentStatus.CAPTURED, "refunded": SubPaymentStatus.CAPTURED,
                   "failed": SubPaymentStatus.FAILED}
CENT = Decimal("0.01")


def add_months(d: datetime, months: int) -> datetime:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def charge(plan: SubscriptionPlan) -> tuple[int, int]:
    """(amount charged per term, tax portion) in minor units, half-up per Phase 7A rules."""
    price, rate = Decimal(plan.price), Decimal(plan.tax_rate_pct) / 100
    if plan.prices_include_tax:
        total = price
        tax = (price - price / (1 + rate)).quantize(CENT, ROUND_HALF_UP)
    else:
        tax = (price * rate).quantize(CENT, ROUND_HALF_UP)
        total = price + tax
    return to_minor(total.quantize(CENT)), to_minor(tax)


def _event(db: Session, sub: CustomerSubscription, event: str, source: str, *, frm=None, to=None, user: User | None = None,
           customer: Customer | None = None, **details) -> None:
    db.add(SubscriptionEvent(org_id=sub.org_id, subscription_id=sub.id, event=event, from_status=frm.value if frm else None,
                             to_status=to.value if to else None, source=source, actor_user_id=user.id if user else None,
                             actor_customer_id=customer.id if customer else None, details=details))
    audit.record(db, user, sub.org_id, f"subscription.{event}", "subscription", sub.id, data={"source": source, **details})
    from app.services import customer_notifications
    customer_notifications.on_subscription_event(db, sub, event, details)


def _move(db: Session, sub: CustomerSubscription, to: SubscriptionStatus, event: str, source: str, **kw) -> None:
    if to not in TRANSITIONS[sub.status]:
        raise TransferError(409, f"Invalid subscription transition {sub.status.value} -> {to.value}")
    frm = sub.status
    sub.status, sub.version = to, sub.version + 1
    if to in (S.CANCELLED, S.EXPIRED):
        _revoke_entitlements(db, sub)
        for p in db.scalars(select(SubscriptionPayment).where(SubscriptionPayment.subscription_id == sub.id,
                                                              SubscriptionPayment.status == SubPaymentStatus.CREATED)):
            p.status, p.failure_code = SubPaymentStatus.EXPIRED, f"subscription_{to.value}"
    _event(db, sub, event, source, frm=frm, to=to, **kw)


def _revoke_entitlements(db: Session, sub: CustomerSubscription) -> None:
    now = utcnow()
    for e in db.scalars(select(SubscriptionEntitlement).where(SubscriptionEntitlement.subscription_id == sub.id,
                                                              SubscriptionEntitlement.revoked_at.is_(None))):
        e.revoked_at = now


def lock_sub(db: Session, sub_id: int) -> CustomerSubscription:
    return db.scalar(select(CustomerSubscription).where(CustomerSubscription.id == sub_id).with_for_update()
                     .execution_options(populate_existing=True))


# --- plans -----------------------------------------------------------------------------------------------------------

def _check_plan_values(v: dict) -> None:
    if "duration_months" in v and v["duration_months"] not in DURATIONS:
        raise TransferError(422, "Duration must be 1, 3, 6 or 12 months")
    if "currency" in v and v["currency"].upper() != settings.catalog_currency:
        raise TransferError(422, f"Plans are priced in {settings.catalog_currency}")
    if v.get("effective_from") and v.get("effective_until") and v["effective_until"] <= v["effective_from"]:
        raise TransferError(422, "effective_until must be after effective_from")


def _set_benefits(db: Session, plan: SubscriptionPlan, benefits: list[dict]) -> None:
    for b in db.scalars(select(PlanBenefit).where(PlanBenefit.plan_id == plan.id)):
        db.delete(b)
    db.flush()
    for b in benefits:
        kind = BenefitKind(b["kind"])
        cfg = dict(b.get("config") or {})
        if kind == BenefitKind.FREE_DELIVERY and cfg.get("min_order_value") not in (None, ""):
            try:
                if Decimal(str(cfg["min_order_value"])) < 0:
                    raise ValueError
            except Exception:  # noqa: BLE001
                raise TransferError(422, "free_delivery.min_order_value must be a non-negative amount")
            cfg["min_order_value"] = str(Decimal(str(cfg["min_order_value"])).quantize(CENT))
        db.add(PlanBenefit(plan_id=plan.id, kind=kind, title=b["title"].strip()[:120], config=cfg))


def plan_benefits(db: Session, plan_id: int) -> list[dict]:
    return [{"kind": b.kind.value, "title": b.title, "config": b.config, "enforced": b.kind in ENFORCED_BENEFITS}
            for b in db.scalars(select(PlanBenefit).where(PlanBenefit.plan_id == plan_id).order_by(PlanBenefit.id))]


def create_plan(db: Session, user: User, body: dict) -> SubscriptionPlan:
    _check_plan_values(body)
    benefits = body.pop("benefits", [])
    plan = SubscriptionPlan(org_id=user.org_id, created_by=user.id, **{**body, "currency": body["currency"].upper(),
                                                                         "status": PlanStatus(body.get("status", "draft"))})
    db.add(plan)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "A plan with this code already exists")
    _set_benefits(db, plan, benefits)
    audit.record(db, user, user.org_id, "subscription_plan.create", "subscription_plan", plan.id,
                 data={"code": plan.code, "price": str(plan.price), "duration_months": plan.duration_months})
    return plan


def update_plan(db: Session, user: User, plan_id: int, changes: dict) -> SubscriptionPlan:
    """Edits apply to new enrollments only; existing memberships keep their snapshot (see migrate_terms)."""
    plan = db.scalar(select(SubscriptionPlan).where(SubscriptionPlan.id == plan_id, SubscriptionPlan.org_id == user.org_id).with_for_update())
    if plan is None:
        raise TransferError(404, "Plan not found")
    _check_plan_values({**{"effective_from": plan.effective_from, "effective_until": plan.effective_until}, **changes})
    benefits = changes.pop("benefits", None)
    before = {k: str(getattr(plan, k)) for k in changes}
    for k, v in changes.items():
        setattr(plan, k, v.upper() if k == "currency" else PlanStatus(v) if k == "status" else v)
    if benefits is not None:
        _set_benefits(db, plan, benefits)
    audit.record(db, user, user.org_id, "subscription_plan.update", "subscription_plan", plan.id,
                 data={"before": before, "after": {k: str(v) for k, v in changes.items()}, "benefits_changed": benefits is not None})
    return plan


def purchasable(plan: SubscriptionPlan, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return plan.status == PlanStatus.ACTIVE and (plan.effective_from is None or plan.effective_from <= now) and (
        plan.effective_until is None or plan.effective_until > now)


# --- customer enrollment, payments --------------------------------------------------------------------------------------

def customer_sub(db: Session, c: Customer, sub_id: int, lock: bool = False) -> CustomerSubscription:
    stmt = select(CustomerSubscription).where(CustomerSubscription.id == sub_id, CustomerSubscription.customer_id == c.id,
                                              CustomerSubscription.org_id == c.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    sub = db.scalar(stmt)
    if sub is None:
        raise TransferError(404, "Subscription not found")
    return sub


def subscribe(db: Session, c: Customer, plan_id: int, key: str) -> tuple[CustomerSubscription, SubscriptionPayment, bool]:
    prior = db.scalar(select(CustomerSubscription).where(CustomerSubscription.customer_id == c.id, CustomerSubscription.idempotency_key == key))
    if prior is not None:
        pay = db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.subscription_id == prior.id).order_by(SubscriptionPayment.id))
        return prior, pay, True
    db.execute(select(Customer.id).where(Customer.id == c.id).with_for_update())     # serialize this customer's enrollments
    plan = db.scalar(select(SubscriptionPlan).where(SubscriptionPlan.id == plan_id, SubscriptionPlan.org_id == c.org_id))
    if plan is None or not purchasable(plan):
        raise TransferError(404, "This plan is not available")
    live = db.scalar(select(CustomerSubscription).where(CustomerSubscription.customer_id == c.id, CustomerSubscription.status.in_(LIVE)))
    if live is not None:
        raise TransferError(409, {"message": "You already have a membership; renew or cancel it instead", "subscription_id": live.id})
    amount, tax = charge(plan)
    sub = CustomerSubscription(org_id=c.org_id, customer_id=c.id, plan_id=plan.id, status=S.PENDING_PAYMENT, plan_name=plan.name,
                               duration_months=plan.duration_months, currency=plan.currency, price_minor=amount, tax_minor=tax,
                               tax_rate_pct=plan.tax_rate_pct, grace_days=plan.grace_days, refund_window_days=plan.refund_window_days,
                               benefits=plan_benefits(db, plan.id), idempotency_key=key, version=0)
    db.add(sub)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "You already have a membership; renew or cancel it instead")
    _event(db, sub, "created", "customer", to=S.PENDING_PAYMENT, customer=c, plan_id=plan.id, amount_minor=amount)
    pay = _new_payment(db, sub, "initial", f"initial:{key}")
    return sub, pay, False


def _new_payment(db: Session, sub: CustomerSubscription, kind: str, key: str) -> SubscriptionPayment:
    prior = db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.subscription_id == sub.id, SubscriptionPayment.idempotency_key == key))
    if prior is not None:
        return prior
    now = utcnow()
    for live in db.scalars(select(SubscriptionPayment).where(SubscriptionPayment.subscription_id == sub.id,
                                                             SubscriptionPayment.status.in_([SubPaymentStatus.CREATED, SubPaymentStatus.AUTHORIZED]))
                           .with_for_update()):
        if live.status == SubPaymentStatus.AUTHORIZED:
            raise TransferError(409, "A payment is already being confirmed")
        if live.expires_at > now and live.kind == kind and live.provider_order_id:
            return live                      # same live provider order: never a duplicate charge
        live.status, live.failure_code = SubPaymentStatus.EXPIRED, "superseded"
    if sub.currency not in settings.payment_currencies:
        raise TransferError(422, f"Online payment is not available in {sub.currency}")
    p = provider()
    pay = SubscriptionPayment(org_id=sub.org_id, subscription_id=sub.id, customer_id=sub.customer_id, kind=kind, amount_minor=sub.price_minor,
                              currency=sub.currency, provider=p.name, status=SubPaymentStatus.CREATED, idempotency_key=key,
                              expires_at=now + timedelta(minutes=settings.subscription_payment_minutes))
    db.add(pay)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Another payment for this membership is starting; retry in a moment")
    try:
        po = p.create_order(pay.amount_minor, pay.currency, f"SUB-{sub.id}-P{pay.id}",
                            {"org_id": sub.org_id, "subscription_id": sub.id, "subscription_payment_id": pay.id, "kind": "subscription"})
    except ProviderError as e:
        pay.status, pay.failure_code, pay.failure_reason = SubPaymentStatus.FAILED, e.code, e.message
        _event(db, sub, "payment_provider_failed", "system", code=e.code)
        return pay
    if po.get("amount") != pay.amount_minor or po.get("currency") != pay.currency or not po.get("id"):
        pay.status, pay.failure_code = SubPaymentStatus.FAILED, "provider_mismatch"
        return pay
    pay.provider_order_id = po["id"]
    _event(db, sub, "payment_started", "customer", payment_id=pay.id, kind=kind, amount_minor=pay.amount_minor)
    return pay


def verify(db: Session, c: Customer, sub_id: int, provider_order_id: str, payment_id: str, signature: str) -> CustomerSubscription:
    sub = customer_sub(db, c, sub_id, lock=True)
    pay = db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.subscription_id == sub.id,
                                                      SubscriptionPayment.provider_order_id == provider_order_id).with_for_update())
    if pay is None:
        raise TransferError(404, "Payment not found for this membership")
    p = provider()
    if not p.verify_checkout(pay.provider_order_id, payment_id, signature):
        raise TransferError(400, "Payment signature could not be verified")
    try:
        entity = p.fetch_payment(payment_id)
    except ProviderError:
        raise TransferError(502, "Could not confirm the payment with the provider yet; it will be confirmed automatically")
    if entity.get("order_id") != pay.provider_order_id:
        raise TransferError(422, "This payment does not belong to this membership")
    apply_payment(db, sub, pay, entity, "verify", customer=c)
    return sub


def apply_payment(db: Session, sub: CustomerSubscription, pay: SubscriptionPayment, p: dict, source: str, *,
                  customer: Customer | None = None, _depth: int = 0) -> None:
    """Applies a provider payment entity. Caller holds the subscription row lock. Monotonic and idempotent."""
    if p.get("order_id") != pay.provider_order_id:
        return
    new = PROVIDER_STATUS.get(p.get("status"))
    if new is None:
        return
    if pay.provider_payment_id and pay.provider_payment_id != str(p["id"]):
        if new == SubPaymentStatus.CAPTURED:     # a second, different capture on the same provider order
            _recon(db, sub.org_id, ReconKind.DUPLICATE_CAPTURE, f"sub-dup:{p['id']}", details={"subscription_id": sub.id, "provider_payment_id": p["id"]})
        return
    old = pay.status if pay.status in RANK else None
    if old is not None and RANK[new] <= RANK[old]:
        if new != old:
            _event(db, sub, "stale_payment_event_ignored", source, payment_id=pay.id, kept=old.value, ignored=new.value)
        return
    exact = int(p.get("amount") or 0) == pay.amount_minor and p.get("currency") == pay.currency
    pay.provider_payment_id, pay.verified_at, pay.method = str(p["id"]), utcnow(), p.get("method")
    if not exact:
        _recon(db, sub.org_id, ReconKind.AMOUNT_MISMATCH, f"sub-amount:{pay.id}", expected_minor=pay.amount_minor,
               actual_minor=int(p.get("amount") or 0), details={"subscription_id": sub.id, "subscription_payment_id": pay.id})
        if new != SubPaymentStatus.FAILED:
            pay.status, pay.failure_code = new, "amount_mismatch"
            _event(db, sub, "payment_amount_mismatch", source, payment_id=pay.id)
            return                                # never granted, never captured on our side
    pay.status = new
    if new == SubPaymentStatus.FAILED:
        pay.failure_code = str(p.get("error_code") or "payment_failed")[:80]
        pay.failure_reason = str(p.get("error_description") or "")[:300] or None
        _event(db, sub, "payment_failed", source, payment_id=pay.id, code=pay.failure_code, customer=customer)
        return
    if new == SubPaymentStatus.AUTHORIZED:
        if sub.status in LIVE and _depth == 0:
            try:
                return apply_payment(db, sub, pay, provider().capture(str(p["id"]), pay.amount_minor, pay.currency), source,
                                     customer=customer, _depth=1)
            except (ProviderError, TransferError):
                _event(db, sub, "capture_deferred", source, payment_id=pay.id)
        return
    pay.captured_at = utcnow()
    _grant(db, sub, pay, source, customer)


def _grant(db: Session, sub: CustomerSubscription, pay: SubscriptionPayment, source: str, customer: Customer | None) -> None:
    if pay.applied_at is not None:
        return                                    # term already granted (retries, duplicate webhooks)
    now = utcnow()
    if sub.status in (S.CANCELLED, S.EXPIRED):
        _recon(db, sub.org_id, ReconKind.CAPTURED_ON_CANCELLED, f"sub-late:{pay.id}", actual_minor=pay.amount_minor,
               details={"subscription_id": sub.id, "subscription_payment_id": pay.id, "status": sub.status.value})
        _request_refund(db, sub, pay, pay.amount_minor, f"Payment captured after the membership was {sub.status.value}", None)
        pay.applied_at = now                      # handled (refund route), never granted
        _event(db, sub, "late_payment_refund_requested", source, payment_id=pay.id)
        return
    start = now if sub.status == S.PENDING_PAYMENT or sub.current_period_end is None else max(sub.current_period_end, now)
    end = add_months(start, sub.duration_months)
    pay.applied_at, pay.period_start, pay.period_end = now, start, end
    if sub.status == S.PENDING_PAYMENT:
        sub.started_at, sub.current_period_start = now, start
        sub.current_period_end = end
        _move(db, sub, S.ACTIVE, "activated", source, customer=customer, payment_id=pay.id, period_end=end.isoformat())
    else:
        sub.current_period_end, sub.renewals, sub.reminder_sent_for = end, sub.renewals + 1, None
        if sub.status == S.PAST_DUE:
            sub.current_period_start = start
            _move(db, sub, S.ACTIVE, "renewed", source, customer=customer, payment_id=pay.id, period_end=end.isoformat())
        else:
            _event(db, sub, "renewed", source, customer=customer, payment_id=pay.id, period_end=end.isoformat())
    for b in sub.benefits:
        db.add(SubscriptionEntitlement(org_id=sub.org_id, subscription_id=sub.id, customer_id=sub.customer_id, payment_id=pay.id,
                                       kind=BenefitKind(b["kind"]), config=b.get("config") or {}, valid_from=start, valid_until=end))


def sync_open_attempts(db: Session, sub: CustomerSubscription, customer: Customer | None, source: str) -> None:
    """Asks the provider about every unfinished attempt of this membership and applies what it reports (the app may
    have been closed after the customer paid, before verification or the webhook). Caller holds the subscription lock.
    If the provider cannot be reached, nothing new may be started: that could charge the customer twice."""
    for pay in db.scalars(select(SubscriptionPayment).where(
            SubscriptionPayment.subscription_id == sub.id, SubscriptionPayment.provider_order_id.is_not(None),
            SubscriptionPayment.applied_at.is_(None),
            SubscriptionPayment.status.in_([SubPaymentStatus.CREATED, SubPaymentStatus.AUTHORIZED, SubPaymentStatus.EXPIRED]))
            .order_by(SubscriptionPayment.id).with_for_update()).all():
        try:
            entities = provider().order_payments(pay.provider_order_id)
        except ProviderError:
            raise TransferError(503, "We could not check your earlier payment attempt with the bank yet; please try again shortly")
        for ent in sorted(entities, key=lambda e: RANK.get(PROVIDER_STATUS.get(e.get("status")), -1)):
            apply_payment(db, sub, pay, ent, source, customer=customer)


def resume_payment(db: Session, c: Customer, sub_id: int, key: str) -> tuple[CustomerSubscription, SubscriptionPayment]:
    """Interrupted membership payment (new membership or renewal): never a second membership, term or charge.
    1. under the subscription row lock, reconcile earlier attempts with the provider (paid ones are applied, not repaid);
    2. a live, unexpired attempt is returned as-is (same provider order); otherwise one new attempt is created.
    Concurrent calls serialize on the lock, so they all get the same attempt."""
    sub = customer_sub(db, c, sub_id, lock=True)
    if sub.status not in (S.PENDING_PAYMENT, S.ACTIVE, S.PAST_DUE):
        raise TransferError(409, f"A {sub.status.value} membership has no payment to resume")
    sync_open_attempts(db, sub, c, "resume")
    latest = db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.subscription_id == sub.id).order_by(SubscriptionPayment.id.desc()).limit(1))
    if latest is not None and latest.status == SubPaymentStatus.AUTHORIZED:
        raise TransferError(409, "Your payment is being confirmed; this usually takes a moment")
    if sub.status == S.PENDING_PAYMENT:
        return sub, _new_payment(db, sub, "initial", f"initial:resume:{key}")
    pending_renewal = latest is not None and latest.kind == "renewal" and latest.applied_at is None
    if not pending_renewal:
        if latest is not None and latest.status == SubPaymentStatus.CAPTURED:
            return sub, latest                               # the interrupted payment had gone through: nothing to pay
        raise TransferError(409, "There is no interrupted payment for this membership")
    return renew(db, c, sub.id, f"resume:{key}", _locked=sub)


def renew(db: Session, c: Customer, sub_id: int, key: str, _locked: CustomerSubscription | None = None) -> tuple[CustomerSubscription, SubscriptionPayment]:
    sub = _locked or customer_sub(db, c, sub_id, lock=True)
    if _locked is None:
        sync_open_attempts(db, sub, c, "renew")           # an earlier renewal may already be paid
    now = utcnow()
    if sub.status == S.ACTIVE:
        if sub.cancel_at_period_end or sub.cancellation_requested:
            raise TransferError(409, "This membership is set to end; it cannot be renewed")
        if sub.current_period_end - now > timedelta(days=settings.subscription_renewal_window_days):
            raise TransferError(409, f"Renewal opens {settings.subscription_renewal_window_days} days before the membership ends")
        if db.scalar(select(func.count(SubscriptionPayment.id)).where(
                SubscriptionPayment.subscription_id == sub.id, SubscriptionPayment.kind == "renewal",
                SubscriptionPayment.applied_at.is_not(None), SubscriptionPayment.period_start >= sub.current_period_end)):
            raise TransferError(409, "The next term is already paid")
    elif sub.status != S.PAST_DUE:
        raise TransferError(409, f"A {sub.status.value} membership cannot be renewed")
    plan = db.get(SubscriptionPlan, sub.plan_id)
    if plan.status != PlanStatus.ACTIVE:
        raise TransferError(409, "This plan is no longer offered; choose a new plan when the membership ends")
    return sub, _new_payment(db, sub, "renewal", f"renewal:{key}")


def customer_cancel(db: Session, c: Customer, sub_id: int, mode: str, reason: str) -> CustomerSubscription:
    sub = customer_sub(db, c, sub_id, lock=True)
    if sub.status == S.PENDING_PAYMENT:
        sub.cancel_reason, sub.cancelled_at = reason, utcnow()
        _move(db, sub, S.CANCELLED, "cancelled", "customer", customer=c, reason=reason, policy="not_paid")
    elif sub.status in (S.ACTIVE, S.PAST_DUE, S.SUSPENDED):
        if mode == "end_of_term" and sub.status == S.ACTIVE:
            sub.cancel_at_period_end, sub.cancel_reason = True, reason
            _event(db, sub, "cancel_at_period_end", "customer", customer=c, reason=reason, period_end=sub.current_period_end.isoformat())
        else:
            sub.cancellation_requested, sub.cancel_reason = True, reason       # immediate cancellation / refund: staff decide
            _event(db, sub, "cancellation_requested", "customer", customer=c, reason=reason)
    else:
        raise TransferError(409, f"A {sub.status.value} membership cannot be cancelled")
    return sub


# --- staff actions ------------------------------------------------------------------------------------------------------

def staff_sub(db: Session, user: User, sub_id: int) -> CustomerSubscription:
    sub = db.scalar(select(CustomerSubscription).where(CustomerSubscription.id == sub_id, CustomerSubscription.org_id == user.org_id)
                    .with_for_update().execution_options(populate_existing=True))
    if sub is None:
        raise TransferError(404, "Subscription not found")
    return sub


def refundable_payment(db: Session, sub: CustomerSubscription) -> tuple[SubscriptionPayment | None, str]:
    pay = db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.subscription_id == sub.id,
                                                      SubscriptionPayment.status == SubPaymentStatus.CAPTURED)
                    .order_by(SubscriptionPayment.captured_at.desc()))
    if pay is None:
        return None, "No verified payment"
    if db.scalar(select(func.count(SubscriptionRefund.id)).where(SubscriptionRefund.payment_id == pay.id,
                                                                 SubscriptionRefund.status.in_(["requested", "pending", "processed"]))):
        return None, "A refund already exists for this payment"
    if sub.refund_window_days <= 0 or utcnow() - pay.captured_at > timedelta(days=sub.refund_window_days):
        return None, f"Outside the refund window ({sub.refund_window_days} days)"
    return pay, "Eligible for a full refund"


def staff_cancel(db: Session, user: User, sub_id: int, policy: str, reason: str, refund: bool) -> CustomerSubscription:
    if not has_permission(user.role, Perm.SUBSCRIPTIONS_MANAGE):
        raise TransferError(403, "Insufficient permissions")
    sub = staff_sub(db, user, sub_id)
    if refund and not has_permission(user.role, Perm.REFUNDS_INITIATE):
        raise TransferError(403, "Refunds need refunds:initiate")
    if policy == "end_of_term":
        if sub.status != S.ACTIVE:
            raise TransferError(409, "End-of-term cancellation applies to active memberships")
        if refund:
            raise TransferError(422, "Refunds apply to immediate cancellation only")
        sub.cancel_at_period_end, sub.cancel_reason = True, reason
        _event(db, sub, "cancel_at_period_end", "staff", user=user, reason=reason)
        return sub
    pay = None
    if refund:
        pay, why = refundable_payment(db, sub)
        if pay is None:
            raise TransferError(409, f"Not eligible for a refund: {why}")
    sub.cancel_reason, sub.cancelled_at = reason, utcnow()
    _move(db, sub, S.CANCELLED, "cancelled", "staff", user=user, reason=reason, policy="immediate", refund=refund)
    if pay is not None:
        r = _request_refund(db, sub, pay, pay.amount_minor, reason, user)
        execute_refund(db, user, r)
    return sub


def suspend(db: Session, user: User, sub_id: int, reason: str) -> CustomerSubscription:
    sub = staff_sub(db, user, sub_id)
    _move(db, sub, S.SUSPENDED, "suspended", "staff", user=user, reason=reason)
    return sub


def reinstate(db: Session, user: User, sub_id: int, reason: str) -> CustomerSubscription:
    sub = staff_sub(db, user, sub_id)
    if sub.status != S.SUSPENDED:
        raise TransferError(409, "Only suspended memberships can be reinstated")
    _move(db, sub, S.ACTIVE, "reinstated", "staff", user=user, reason=reason)
    return sub


def migrate_terms(db: Session, user: User, sub_id: int, reason: str) -> CustomerSubscription:
    """Explicitly authorized plan migration: the next renewal uses the plan's current price, tax, benefits and rules."""
    sub = staff_sub(db, user, sub_id)
    if sub.status not in LIVE:
        raise TransferError(409, "Only live memberships can be migrated")
    plan = db.get(SubscriptionPlan, sub.plan_id)
    amount, tax = charge(plan)
    before = {"price_minor": sub.price_minor, "duration_months": sub.duration_months, "benefits": sub.benefits}
    sub.price_minor, sub.tax_minor, sub.tax_rate_pct, sub.duration_months = amount, tax, plan.tax_rate_pct, plan.duration_months
    sub.grace_days, sub.refund_window_days, sub.plan_name, sub.benefits = plan.grace_days, plan.refund_window_days, plan.name, plan_benefits(db, plan.id)
    _event(db, sub, "terms_migrated", "staff", user=user, reason=reason, before=before,
           after={"price_minor": amount, "duration_months": plan.duration_months, "benefits": sub.benefits})
    return sub


# --- refunds (same rules as Phase 7B) --------------------------------------------------------------------------------------

def _request_refund(db: Session, sub: CustomerSubscription, pay: SubscriptionPayment, amount: int, reason: str, user: User | None) -> SubscriptionRefund:
    r = SubscriptionRefund(org_id=sub.org_id, subscription_id=sub.id, payment_id=pay.id, amount_minor=amount, currency=pay.currency,
                           reason=reason[:500], status="requested", receipt=f"subrf-{pay.id}-{utcnow():%H%M%S%f}"[:40],
                           requested_by=user.id if user else None)
    db.add(r)
    db.flush()
    return r


def execute_refund(db: Session, user: User, r: SubscriptionRefund) -> SubscriptionRefund:
    if not has_permission(user.role, Perm.REFUNDS_INITIATE):
        raise TransferError(403, "Insufficient permissions")
    if r.status in ("pending", "processed"):
        return r
    pay = db.get(SubscriptionPayment, r.payment_id)
    p = provider()
    try:
        known = [x for x in p.payment_refunds(pay.provider_payment_id) if x.get("receipt") == r.receipt]
    except ProviderError as e:
        raise TransferError(502, f"Provider unavailable ({e.code})")
    try:
        ent = known[0] if known else p.refund(pay.provider_payment_id, r.amount_minor, r.receipt, {"subscription_id": r.subscription_id})
    except ProviderError as e:
        if e.retryable:
            r.status, r.failure_reason = "pending", f"unconfirmed: {e.code}"
        else:
            r.status, r.failure_reason = "failed", f"{e.code}: {e.message}"[:300]
        return r
    _apply_refund(db, r, ent, "staff", user)
    return r


def _apply_refund(db: Session, r: SubscriptionRefund, ent: dict, source: str, user: User | None = None) -> None:
    if r.status == "processed":
        return
    r.provider_refund_id = r.provider_refund_id or ent.get("id")
    new = {"processed": "processed", "failed": "failed"}.get(ent.get("status"), "pending")
    r.status = new
    if new == "processed":
        r.processed_at, r.failure_reason = utcnow(), None
    sub = db.get(CustomerSubscription, r.subscription_id)
    _event(db, sub, f"refund_{new}", source, user=user, refund_id=r.id, amount_minor=r.amount_minor)


def sync_refund(db: Session, user: User, refund_id: int) -> SubscriptionRefund:
    r = db.scalar(select(SubscriptionRefund).where(SubscriptionRefund.id == refund_id, SubscriptionRefund.org_id == user.org_id).with_for_update())
    if r is None:
        raise TransferError(404, "Refund not found")
    pay = db.get(SubscriptionPayment, r.payment_id)
    for ent in provider().payment_refunds(pay.provider_payment_id):
        if ent.get("receipt") == r.receipt or ent.get("id") == r.provider_refund_id:
            _apply_refund(db, r, ent, "staff", user)
    return r


# --- webhooks (routed from payments.ingest_webhook) ------------------------------------------------------------------------

def handle_webhook(db: Session, org_id: int, payload: dict) -> None:
    from app.models import PaymentWebhookEvent, WebhookStatus
    w = db.scalar(select(PaymentWebhookEvent).where(PaymentWebhookEvent.id == payload["webhook_id"]).with_for_update())
    if w is None or w.status in (WebhookStatus.PROCESSED, WebhookStatus.IGNORED):
        return
    w.attempts += 1
    pay_ent, ref_ent = w.payload.get("payment"), w.payload.get("refund")
    if pay_ent and w.event_type in ("payment.authorized", "payment.captured", "payment.failed", "order.paid"):
        pay = db.scalar(select(SubscriptionPayment).where(SubscriptionPayment.provider_order_id == pay_ent.get("order_id")))
        sub = lock_sub(db, pay.subscription_id)
        db.refresh(pay, with_for_update=True)
        apply_payment(db, sub, pay, pay_ent, "webhook")
    elif ref_ent and w.event_type.startswith("refund."):
        r = db.scalar(select(SubscriptionRefund).where((SubscriptionRefund.provider_refund_id == ref_ent.get("id"))
                                                       | (SubscriptionRefund.receipt == ref_ent.get("receipt"))).with_for_update())
        if r is not None:
            _apply_refund(db, r, ref_ent, "webhook")
    w.status, w.processed_at = WebhookStatus.PROCESSED, utcnow()


def route_webhook(db: Session, prov_order: str | None, prov_payment: str | None) -> int | None:
    """Org of a subscription payment matching a provider order / payment id (None if not a membership payment)."""
    q = select(SubscriptionPayment.org_id)
    if prov_order:
        org = db.scalar(q.where(SubscriptionPayment.provider_order_id == prov_order))
        if org is not None:
            return org
    if prov_payment:
        return db.scalar(q.where(SubscriptionPayment.provider_payment_id == prov_payment))
    return None


# --- scheduled job ------------------------------------------------------------------------------------------------------

def run_jobs(db: Session, now: datetime | None = None) -> dict:
    """Idempotent: each step only acts on rows still in the triggering state (row-locked, SKIP LOCKED)."""
    now = now or utcnow()
    out = {"payments_expired": 0, "pending_cancelled": 0, "past_due": 0, "expired": 0, "cancelled_at_end": 0, "reminders": 0}
    for pay in db.scalars(select(SubscriptionPayment).where(SubscriptionPayment.status == SubPaymentStatus.CREATED,
                                                            SubscriptionPayment.expires_at <= now).with_for_update(skip_locked=True)).all():
        pay.status, pay.failure_code = SubPaymentStatus.EXPIRED, "checkout_window_closed"
        out["payments_expired"] += 1
    db.flush()
    for sub in db.scalars(select(CustomerSubscription).where(CustomerSubscription.status == S.PENDING_PAYMENT)
                          .with_for_update(skip_locked=True)).all():
        live = db.scalar(select(func.count(SubscriptionPayment.id)).where(
            SubscriptionPayment.subscription_id == sub.id, SubscriptionPayment.status.in_([SubPaymentStatus.CREATED, SubPaymentStatus.AUTHORIZED])))
        if not live:
            sub.cancel_reason, sub.cancelled_at = "Payment not completed", now
            _move(db, sub, S.CANCELLED, "cancelled", "system", policy="payment_not_completed")
            out["pending_cancelled"] += 1
    for sub in db.scalars(select(CustomerSubscription).where(CustomerSubscription.status == S.ACTIVE, CustomerSubscription.current_period_end <= now)
                          .with_for_update(skip_locked=True)).all():
        if sub.cancel_at_period_end:
            sub.cancelled_at = now
            _move(db, sub, S.CANCELLED, "cancelled", "system", policy="end_of_term")
            out["cancelled_at_end"] += 1
        elif sub.grace_days > 0:
            _move(db, sub, S.PAST_DUE, "past_due", "system", grace_until=(sub.current_period_end + timedelta(days=sub.grace_days)).isoformat())
            out["past_due"] += 1
        else:
            _move(db, sub, S.EXPIRED, "expired", "system")
            out["expired"] += 1
    for sub in db.scalars(select(CustomerSubscription).where(CustomerSubscription.status == S.PAST_DUE).with_for_update(skip_locked=True)).all():
        if sub.current_period_end + timedelta(days=sub.grace_days) <= now:
            _move(db, sub, S.EXPIRED, "expired", "system", after_grace=True)
            out["expired"] += 1
    soon = now + timedelta(days=settings.subscription_reminder_days)
    for sub in db.scalars(select(CustomerSubscription).where(
            CustomerSubscription.status == S.ACTIVE, CustomerSubscription.current_period_end <= soon,
            CustomerSubscription.cancel_at_period_end.is_(False)).with_for_update(skip_locked=True)).all():
        if sub.reminder_sent_for != sub.current_period_end:
            sub.reminder_sent_for = sub.current_period_end
            _event(db, sub, "expiry_reminder", "system", period_end=sub.current_period_end.isoformat(),
                   channel="in_app (no e-mail / SMS provider configured)")
            out["reminders"] += 1
    return out


# --- benefits used by checkout ------------------------------------------------------------------------------------------

def free_delivery_benefit(db: Session, customer_id: int, subtotal: Decimal) -> dict | None:
    """Server-side entitlement check: ACTIVE membership, entitlement valid now, not revoked, minimum order met."""
    now = utcnow()
    row = db.execute(select(SubscriptionEntitlement, CustomerSubscription).join(
        CustomerSubscription, CustomerSubscription.id == SubscriptionEntitlement.subscription_id).where(
        SubscriptionEntitlement.customer_id == customer_id, SubscriptionEntitlement.kind == BenefitKind.FREE_DELIVERY,
        SubscriptionEntitlement.revoked_at.is_(None), SubscriptionEntitlement.valid_from <= now, SubscriptionEntitlement.valid_until > now,
        CustomerSubscription.status == S.ACTIVE).order_by(SubscriptionEntitlement.valid_until.desc())).first()
    if row is None:
        return None
    ent, sub = row
    minimum = Decimal(str(ent.config.get("min_order_value") or "0"))
    if subtotal < minimum:
        return {"subscription_id": sub.id, "applied": False, "reason": f"Free delivery for members on orders of {sub.currency} {minimum} or more"}
    return {"subscription_id": sub.id, "entitlement_id": ent.id, "applied": True, "benefit": "free_delivery"}


def org_of(db: Session, org_code: str) -> Organization:
    org = db.scalar(select(Organization).where(Organization.code == org_code))
    if org is None:
        raise TransferError(404, "Store not found")
    return org
