"""Phase 7B online payments and refunds.

Truth comes from the provider, never the browser:
  * an order becomes PAID only after a capture is verified by a server-side provider lookup or a signed webhook;
  * the checkout-handler signature is checked but treated as a hint (we still fetch the payment from Razorpay);
  * provider payments are matched by provider order id -> local attempt -> order, so a customer cannot attach a
    payment id to an unrelated order.

Order payment_status is *derived* (`recompute`) from verified transactions and refunds, so out-of-order events
converge on the same answer and a late FAILED never overwrites a verified capture.

Late capture (order already cancelled / reservation expired): the money is recorded, the order stays cancelled
(stock is never re-reserved), `refund_required` is set, a reconciliation record and a REQUESTED refund are opened
for an authorized finance user to execute.
"""
import json
import logging
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import Perm, has_permission
from app.models import (
    AttemptStatus, Customer, Order, OrderStatus, Organization, PaymentAttempt, PaymentEvent, PaymentMethod, PaymentStatus,
    PaymentTransaction, PaymentWebhookEvent, ReconciliationRecord, ReconKind, RefundRequest, RefundStatus,
    RefundTransaction, TxnStatus, User, WebhookStatus,
)
from app.models.common import utcnow
from app.services import audit, outbox
from app.services.payment_provider import ProviderError, ProviderNotConfigured, get_provider  # noqa: F401
from app.services.transfers import TransferError

log = logging.getLogger("dealsmart.payments")
TOPIC_WEBHOOK = "payment.webhook"
ACTIVE = (AttemptStatus.CREATED, AttemptStatus.AUTHORIZED)
RANK = {TxnStatus.FAILED: 0, TxnStatus.AUTHORIZED: 1, TxnStatus.CAPTURED: 2}
PROVIDER_STATUS = {"authorized": TxnStatus.AUTHORIZED, "captured": TxnStatus.CAPTURED, "refunded": TxnStatus.CAPTURED,
                   "failed": TxnStatus.FAILED}
REFUND_RANK = {RefundStatus.FAILED: 0, RefundStatus.PENDING: 1, RefundStatus.PROCESSED: 2}
COMMITTED_REFUND = (RefundStatus.REQUESTED, RefundStatus.PENDING, RefundStatus.PROCESSED)


def to_minor(amount: Decimal) -> int:
    q = Decimal(amount).quantize(Decimal("0.01"))
    if q != Decimal(amount):
        raise TransferError(422, "Amount has more than 2 decimal places")
    return int(q * 100)


def from_minor(v: int) -> Decimal:
    return (Decimal(v) / 100).quantize(Decimal("0.01"))


def provider():
    try:
        return get_provider()
    except ProviderNotConfigured:
        raise TransferError(503, "Online payments are not available right now")


def _event(db: Session, o: Order, event: str, source: str, *, attempt=None, txn=None, refund=None, user: User | None = None,
           customer: Customer | None = None, **details) -> None:
    db.add(PaymentEvent(org_id=o.org_id, order_id=o.id, attempt_id=attempt.id if attempt else None,
                        transaction_id=txn.id if txn else None, refund_id=refund.id if refund else None, event=event,
                        source=source, actor_user_id=user.id if user else None,
                        actor_customer_id=customer.id if customer else None, details=details))
    audit.record(db, user, o.org_id, f"payment.{event}", "order", o.id, location_id=o.location_id,
                 data={"reference": o.reference, "source": source, **details})
    from app.services import customer_notifications
    customer_notifications.on_payment_event(db, o, event, details, refund=refund)


def _recon(db: Session, org_id: int, kind: ReconKind, key: str, **fields) -> None:
    """Opens a reconciliation record unless an open one with the same key exists."""
    db.execute(pg_insert(ReconciliationRecord).values(org_id=org_id, kind=kind.name, dedup_key=key[:150], created_at=utcnow(),
                                                      details=fields.pop("details", {}), **fields)
               .on_conflict_do_nothing(index_elements=["org_id", "dedup_key"], index_where=ReconciliationRecord.resolved_at.is_(None)))


def lock_order(db: Session, order_id: int) -> Order:
    return db.scalar(select(Order).where(Order.id == order_id).with_for_update().execution_options(populate_existing=True))


# --- derived order payment state ---------------------------------------------------------------------------

def captured_minor(db: Session, order_id: int) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(PaymentTransaction.amount_minor), 0)).where(
        PaymentTransaction.order_id == order_id, PaymentTransaction.status == TxnStatus.CAPTURED)))


def refund_minor(db: Session, order_id: int, statuses) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(RefundRequest.amount_minor), 0)).where(
        RefundRequest.order_id == order_id, RefundRequest.status.in_(statuses))))


def expected_status(db: Session, o: Order) -> PaymentStatus:
    captured = captured_minor(db, o.id)
    attempts = db.scalars(select(PaymentAttempt).where(PaymentAttempt.order_id == o.id).order_by(PaymentAttempt.id)).all()
    if captured == 0:
        if any(a.status == AttemptStatus.AUTHORIZED for a in attempts):
            return PaymentStatus.AUTHORIZED
        if o.status == OrderStatus.CANCELLED:
            return PaymentStatus.CANCELLED
        if attempts and attempts[-1].status == AttemptStatus.FAILED:
            return PaymentStatus.FAILED
        return PaymentStatus.PENDING
    refunded = refund_minor(db, o.id, [RefundStatus.PROCESSED])
    if refunded >= captured:
        return PaymentStatus.REFUNDED
    if refund_minor(db, o.id, [RefundStatus.PENDING]):
        return PaymentStatus.REFUND_PENDING
    if refunded:
        return PaymentStatus.PARTIALLY_REFUNDED
    return PaymentStatus.PAID if captured >= to_minor(o.grand_total) else PaymentStatus.PENDING


def recompute(db: Session, o: Order, source: str, user: User | None = None) -> None:
    if o.payment_method != PaymentMethod.ONLINE:
        return  # cash orders keep the Phase 7A staff-recorded state
    db.flush()
    new = expected_status(db, o)
    if new != o.payment_status:
        from app.services import commerce
        old = o.payment_status
        o.payment_status, o.version = new, o.version + 1
        if new == PaymentStatus.PAID and o.paid_at is None:
            o.paid_at = utcnow()
        commerce._event(db, o, "payment_status", user=user, payment_from=old.value, payment_to=new.value, source=source)
    if new == PaymentStatus.REFUNDED:
        o.refund_required = False
    cap = db.scalar(select(PaymentTransaction.provider_payment_id).where(
        PaymentTransaction.order_id == o.id, PaymentTransaction.status == TxnStatus.CAPTURED).order_by(PaymentTransaction.id))
    if cap:
        o.payment_reference = cap


# --- customer checkout -------------------------------------------------------------------------------------------

def start_payment(db: Session, c: Customer, order_id: int, key: str) -> tuple[PaymentAttempt, bool]:
    from app.services.commerce import customer_order
    o = customer_order(db, c, order_id, lock=True)
    prior = db.scalar(select(PaymentAttempt).where(PaymentAttempt.order_id == o.id, PaymentAttempt.idempotency_key == key))
    if prior is not None:
        return prior, True
    if o.payment_method != PaymentMethod.ONLINE:
        raise TransferError(409, "This order is paid on delivery / at pickup")
    if o.payment_status in (PaymentStatus.PAID, PaymentStatus.AUTHORIZED) or captured_minor(db, o.id):
        raise TransferError(409, "This order is already paid")
    now = utcnow()
    if o.status != OrderStatus.PLACED or o.reservation_state != "reserved" or (
            o.reservation_expires_at is not None and o.reservation_expires_at <= now):
        raise TransferError(409, "This order can no longer be paid; its reservation has ended")
    if o.currency not in settings.payment_currencies:
        raise TransferError(422, f"Online payment is not available in {o.currency}")
    amount = to_minor(o.grand_total)
    if amount <= 0:
        raise TransferError(422, "Nothing to pay")
    live = db.scalars(select(PaymentAttempt).where(PaymentAttempt.order_id == o.id, PaymentAttempt.status.in_(ACTIVE))
                       .with_for_update()).all()
    for a in live:
        if a.status == AttemptStatus.AUTHORIZED:
            raise TransferError(409, "A payment is already being confirmed for this order")
        if a.expires_at > now and a.amount_minor == amount and a.provider_order_id:
            return a, True   # same live provider order: never create a duplicate
    # A new provider order is about to be created: first ask the provider about the attempts it replaces (the app may
    # have been closed after the customer paid, before verification or the webhook). Never start a second charge blind.
    try:
        for a in live:
            if a.provider_order_id:
                for pay in sorted(provider().order_payments(a.provider_order_id), key=lambda x: RANK.get(PROVIDER_STATUS.get(x.get("status")), -1)):
                    apply_payment(db, o, a, pay, "customer", customer=c)
    except ProviderError:
        raise TransferError(503, "We could not check your earlier payment attempt with the bank yet; please try again shortly")
    paid = next((a for a in live if a.status in (AttemptStatus.CAPTURED, AttemptStatus.AUTHORIZED)), None)
    if paid is not None:
        return paid, True    # the interrupted attempt had gone through: report it (committed), never charge again
    for a in live:
        if a.status in ACTIVE:
            a.status, a.failure_code, a.failure_reason = AttemptStatus.EXPIRED, "superseded", "Replaced by a new attempt"
            _event(db, o, "attempt_expired", "customer", attempt=a, customer=c)
    p = provider()
    a = PaymentAttempt(org_id=o.org_id, order_id=o.id, provider=p.name, amount_minor=amount, currency=o.currency,
                       status=AttemptStatus.CREATED, idempotency_key=key, expires_at=o.reservation_expires_at)
    db.add(a)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Another payment for this order is starting; retry in a moment")
    try:
        po = p.create_order(amount, o.currency, f"{o.reference}-A{a.id}", {"org_id": o.org_id, "order_id": o.id, "attempt_id": a.id})
    except ProviderError as e:
        a.status, a.failure_code, a.failure_reason = AttemptStatus.FAILED, e.code, e.message
        _event(db, o, "provider_order_failed", "customer", attempt=a, customer=c, code=e.code)
        recompute(db, o, "customer")
        return a, False
    if po.get("amount") != amount or po.get("currency") != o.currency or not po.get("id"):
        a.status, a.failure_code, a.failure_reason = AttemptStatus.FAILED, "provider_mismatch", "Provider order did not match the amount"
        _event(db, o, "provider_order_mismatch", "customer", attempt=a, customer=c)
        return a, False
    a.provider_order_id = po["id"]
    _event(db, o, "attempt_created", "customer", attempt=a, customer=c, amount_minor=amount, currency=o.currency,
           provider_order_id=po["id"])
    recompute(db, o, "customer")
    return a, False


def verify_checkout(db: Session, c: Customer, order_id: int, provider_order_id: str, payment_id: str, signature: str) -> Order:
    """Checkout handler response: the signature is checked, then the payment is fetched from the provider (the proof)."""
    from app.services.commerce import customer_order
    o = customer_order(db, c, order_id, lock=True)
    a = db.scalar(select(PaymentAttempt).where(PaymentAttempt.order_id == o.id, PaymentAttempt.provider_order_id == provider_order_id))
    if a is None:
        raise TransferError(404, "Payment not found for this order")
    p = provider()
    if not p.verify_checkout(a.provider_order_id, payment_id, signature):   # order id from our record, not the client
        raise TransferError(400, "Payment signature could not be verified")
    try:
        payment = p.fetch_payment(payment_id)
    except ProviderError:
        raise TransferError(502, "Could not confirm the payment with the provider yet; it will be confirmed automatically")
    if payment.get("order_id") != a.provider_order_id:
        raise TransferError(422, "This payment does not belong to this order")
    apply_payment(db, o, a, payment, "verify", customer=c)
    return o


# --- applying verified provider state ----------------------------------------------------------------------------------

def _refundable(db: Session, txn: PaymentTransaction, exclude_id: int | None = None) -> int:
    used = db.scalar(select(func.coalesce(func.sum(RefundRequest.amount_minor), 0)).where(
        RefundRequest.transaction_id == txn.id, RefundRequest.status.in_(COMMITTED_REFUND),
        *([RefundRequest.id != exclude_id] if exclude_id else [])))
    return txn.amount_minor - int(used)


def _auto_refund_request(db: Session, o: Order, txn: PaymentTransaction, key: str, reason: str, source: str) -> None:
    amount = _refundable(db, txn)
    if amount <= 0 or db.scalar(select(RefundRequest.id).where(RefundRequest.org_id == o.org_id, RefundRequest.idempotency_key == key)):
        return
    r = RefundRequest(org_id=o.org_id, order_id=o.id, transaction_id=txn.id, amount_minor=amount, currency=txn.currency,
                      reason=reason, status=RefundStatus.REQUESTED, idempotency_key=key)
    db.add(r)
    db.flush()
    o.refund_required = True
    _event(db, o, "refund_requested", source, refund=r, txn=txn, amount_minor=amount, reason=reason, automatic=True)


def apply_payment(db: Session, o: Order, a: PaymentAttempt, p: dict, source: str, *, customer: Customer | None = None,
                  user: User | None = None, _depth: int = 0) -> PaymentTransaction | None:
    """Applies one provider payment entity. Caller holds the order row lock. Idempotent and monotonic."""
    if p.get("order_id") != a.provider_order_id:
        return None
    new = PROVIDER_STATUS.get(p.get("status"))
    if new is None:
        return None  # "created": nothing happened yet
    pid = str(p["id"])
    db.execute(pg_insert(PaymentTransaction).values(
        org_id=o.org_id, order_id=o.id, attempt_id=a.id, provider=a.provider, provider_payment_id=pid,
        amount_minor=int(p.get("amount") or 0) or a.amount_minor, currency=p.get("currency") or a.currency, status=new.name,
        created_at=utcnow(), updated_at=utcnow()).on_conflict_do_nothing(constraint="uq_txn_provider_payment"))
    txn = db.scalar(select(PaymentTransaction).where(PaymentTransaction.provider == a.provider, PaymentTransaction.provider_payment_id == pid)
                    .with_for_update().execution_options(populate_existing=True))
    first_seen = txn.verified_at is None
    old = None if first_seen else txn.status
    if old is not None and RANK[new] <= RANK[old]:
        if new != old:
            _event(db, o, "stale_event_ignored", source, attempt=a, txn=txn, kept=old.value, ignored=new.value)
        return txn
    txn.status, txn.verified_at, txn.method = new, utcnow(), p.get("method")
    if int(p.get("amount") or 0) != a.amount_minor or p.get("currency") != a.currency:
        _recon(db, o.org_id, ReconKind.AMOUNT_MISMATCH, f"amount:{txn.id}", order_id=o.id, attempt_id=a.id, transaction_id=txn.id,
               expected_minor=a.amount_minor, actual_minor=int(p.get("amount") or 0),
               details={"currency": p.get("currency"), "expected_currency": a.currency})
    if new == TxnStatus.FAILED:
        txn.failure_code = str(p.get("error_code") or "payment_failed")[:80]
        txn.failure_reason = str(p.get("error_description") or p.get("error_reason") or "")[:300] or None
        if a.status == AttemptStatus.CREATED:
            a.status, a.failure_code, a.failure_reason = AttemptStatus.FAILED, txn.failure_code, txn.failure_reason
        _event(db, o, "payment_failed", source, attempt=a, txn=txn, customer=customer, user=user, code=txn.failure_code)
    elif new == TxnStatus.AUTHORIZED:
        a.status = AttemptStatus.AUTHORIZED if a.status in (AttemptStatus.CREATED, AttemptStatus.FAILED) else a.status
        _event(db, o, "payment_authorized", source, attempt=a, txn=txn, customer=customer, user=user, amount_minor=txn.amount_minor)
        exact = int(p.get("amount") or 0) == a.amount_minor and p.get("currency") == a.currency
        if not exact:
            _event(db, o, "capture_refused", source, attempt=a, txn=txn, reason="authorized amount differs from the order")
        elif o.status != OrderStatus.CANCELLED and o.reservation_state == "reserved" and _depth == 0:
            try:
                captured = provider().capture(pid, a.amount_minor, a.currency)
                return apply_payment(db, o, a, captured, source, customer=customer, user=user, _depth=1)
            except (ProviderError, TransferError) as e:
                _event(db, o, "capture_deferred", source, attempt=a, txn=txn, code=getattr(e, "code", "unavailable"))
        elif o.status == OrderStatus.CANCELLED:
            _event(db, o, "authorization_not_captured", source, attempt=a, txn=txn, reason="order cancelled")
    else:  # captured
        txn.captured_at = utcnow()
        others = db.scalar(select(func.count()).select_from(PaymentTransaction).where(
            PaymentTransaction.order_id == o.id, PaymentTransaction.status == TxnStatus.CAPTURED, PaymentTransaction.id != txn.id))
        a.status = AttemptStatus.CAPTURED
        _event(db, o, "payment_captured", source, attempt=a, txn=txn, customer=customer, user=user, amount_minor=txn.amount_minor,
               provider_payment_id=pid)
        if others:
            _recon(db, o.org_id, ReconKind.DUPLICATE_CAPTURE, f"dup:{txn.id}", order_id=o.id, transaction_id=txn.id,
                   actual_minor=txn.amount_minor)
            _auto_refund_request(db, o, txn, f"auto-duplicate:{txn.id}", "Duplicate payment for the same order", source)
        elif o.status == OrderStatus.CANCELLED or o.reservation_state != "reserved" and o.status == OrderStatus.PLACED:
            _recon(db, o.org_id, ReconKind.CAPTURED_ON_CANCELLED, f"late:{txn.id}", order_id=o.id, transaction_id=txn.id,
                   actual_minor=txn.amount_minor, details={"order_status": o.status.value})
            _auto_refund_request(db, o, txn, f"auto-late:{txn.id}", "Payment captured after the order was cancelled", source)
        else:
            o.reservation_expires_at = None   # paid: the reservation is held until the store confirms or cancels
    recompute(db, o, source, user)
    return txn


def sync_order(db: Session, o: Order, source: str, user: User | None = None) -> int:
    """Provider lookup for every attempt of a locked order (missing webhooks, timeouts, staff 'refresh')."""
    p = provider()
    n = 0
    for a in db.scalars(select(PaymentAttempt).where(PaymentAttempt.order_id == o.id, PaymentAttempt.provider_order_id.is_not(None))
                        .order_by(PaymentAttempt.id)).all():
        for pay in sorted(p.order_payments(a.provider_order_id), key=lambda x: RANK.get(PROVIDER_STATUS.get(x.get("status")), -1)):
            if apply_payment(db, o, a, pay, source, user=user) is not None:
                n += 1
    for r in db.scalars(select(RefundRequest).where(RefundRequest.order_id == o.id, RefundRequest.status == RefundStatus.PENDING)).all():
        _sync_refund(db, o, r, source, user)
    recompute(db, o, source, user)
    return n


def on_order_cancelled(db: Session, o: Order, source: str, user: User | None = None, customer: Customer | None = None) -> None:
    """Called by commerce._cancel. Ends live attempts; money already captured becomes a refund request (never auto-sent)."""
    if o.payment_method != PaymentMethod.ONLINE:
        return
    for a in db.scalars(select(PaymentAttempt).where(PaymentAttempt.order_id == o.id, PaymentAttempt.status == AttemptStatus.CREATED)):
        a.status, a.failure_code, a.failure_reason = AttemptStatus.EXPIRED, "order_cancelled", "Order cancelled before payment"
        _event(db, o, "attempt_expired", source, attempt=a, user=user, customer=customer)
    for txn in db.scalars(select(PaymentTransaction).where(PaymentTransaction.order_id == o.id, PaymentTransaction.status == TxnStatus.CAPTURED)).all():
        _auto_refund_request(db, o, txn, f"auto-cancel:{txn.id}", f"Order cancelled: {o.cancel_reason or 'no reason'}", source)
    recompute(db, o, source, user)


def settle_before_expiry(db: Session, o: Order) -> bool:
    """Expiry job: ask the provider before releasing an unpaid online order. True if it turned out to be paid."""
    if o.payment_method != PaymentMethod.ONLINE:
        return False
    try:
        sync_order(db, o, "system")
    except (ProviderError, TransferError):
        log.warning("provider lookup failed before expiring order %s; expiring (a late capture becomes a refund)", o.id)
    return captured_minor(db, o.id) > 0


# --- webhooks ---------------------------------------------------------------------------------------------------

def _pick(d: dict | None, keys) -> dict | None:
    return {k: d.get(k) for k in keys if k in d} if d else None


def ingest_webhook(db: Session, raw: bytes, signature: str | None, event_id: str | None) -> tuple[PaymentWebhookEvent, bool]:
    p = provider()
    if not p.verify_webhook(raw, signature):
        raise TransferError(400, "Invalid webhook signature")
    try:
        data = json.loads(raw)
        etype = str(data["event"])
    except (ValueError, KeyError, TypeError):
        raise TransferError(400, "Malformed webhook body")
    body = data.get("payload") or {}
    pay = (body.get("payment") or {}).get("entity")
    ref = (body.get("refund") or {}).get("entity")
    order = (body.get("order") or {}).get("entity")
    import hashlib
    eid = (event_id or hashlib.sha256(raw).hexdigest())[:100]
    # redacted: ids, amounts, status, method; notes we set ourselves. No card / contact / VPA data is kept.
    redacted = {"event": etype, "created_at": data.get("created_at"),
                "payment": _pick(pay, ("id", "order_id", "amount", "currency", "status", "method", "error_code", "error_description", "captured")),
                "refund": _pick(ref, ("id", "payment_id", "amount", "currency", "status", "receipt")),
                "order": _pick(order, ("id", "amount", "currency", "status"))}
    existing = db.scalar(select(PaymentWebhookEvent).where(PaymentWebhookEvent.provider == p.name, PaymentWebhookEvent.event_id == eid)
                         .with_for_update())
    if existing is not None:
        existing.duplicate_count += 1
        return existing, True
    prov_order = (pay or {}).get("order_id") or (order or {}).get("id")
    prov_payment = (pay or {}).get("id") or (ref or {}).get("payment_id")
    org_id = None
    if prov_order:
        org_id = db.scalar(select(PaymentAttempt.org_id).where(PaymentAttempt.provider == p.name, PaymentAttempt.provider_order_id == prov_order))
    if org_id is None and prov_payment:
        org_id = db.scalar(select(PaymentTransaction.org_id).where(PaymentTransaction.provider == p.name,
                                                                   PaymentTransaction.provider_payment_id == prov_payment))
    sub_org = None
    if org_id is None:  # membership payments (prepaid subscriptions) use the same provider account and webhook
        from app.services.subscriptions import route_webhook
        sub_org = route_webhook(db, prov_order, prov_payment)
        org_id = sub_org
    matched = org_id is not None
    if org_id is None:  # our own notes on the provider order identify the org even without a local attempt
        notes = (pay or order or {}).get("notes") or {}
        try:
            org_id = db.scalar(select(Organization.id).where(Organization.id == int(notes.get("org_id"))))
        except (TypeError, ValueError):
            org_id = None
        redacted["notes"] = {k: notes.get(k) for k in ("org_id", "order_id", "attempt_id") if k in notes}
    w = PaymentWebhookEvent(org_id=org_id, provider=p.name, event_id=eid, event_type=etype[:60], provider_order_id=prov_order,
                            provider_payment_id=prov_payment, payload=redacted,
                            status=WebhookStatus.PENDING if matched else WebhookStatus.UNMATCHED)
    db.add(w)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:  # concurrent delivery of the same event
        w = db.scalar(select(PaymentWebhookEvent).where(PaymentWebhookEvent.provider == p.name, PaymentWebhookEvent.event_id == eid).with_for_update())
        w.duplicate_count += 1
        return w, True
    if matched:
        from app.services.subscriptions import TOPIC_SUBSCRIPTION
        outbox.enqueue_unique(db, org_id, TOPIC_SUBSCRIPTION if sub_org is not None else TOPIC_WEBHOOK, f"webhook:{w.id}", {"webhook_id": w.id})
    elif org_id is not None and (pay or {}).get("status") == "captured":
        _recon(db, org_id, ReconKind.CAPTURE_WITHOUT_ORDER, f"orphan:{prov_payment}", actual_minor=(pay or {}).get("amount"),
               details={"provider_payment_id": prov_payment, "provider_order_id": prov_order, "webhook_event_id": w.id})
    return w, False


def handle_webhook_event(db: Session, org_id: int, payload: dict) -> None:
    """Outbox handler (worker). Retried with backoff on failure; idempotent."""
    w = db.scalar(select(PaymentWebhookEvent).where(PaymentWebhookEvent.id == payload["webhook_id"]).with_for_update())
    if w is None or w.status in (WebhookStatus.PROCESSED, WebhookStatus.IGNORED):
        return
    w.attempts += 1
    pay, ref = w.payload.get("payment"), w.payload.get("refund")
    if w.event_type in ("payment.authorized", "payment.captured", "payment.failed", "order.paid") and pay:
        a = db.scalar(select(PaymentAttempt).where(PaymentAttempt.provider == w.provider, PaymentAttempt.provider_order_id == pay.get("order_id")))
        o = lock_order(db, a.order_id)
        db.refresh(a, with_for_update=True)
        apply_payment(db, o, a, pay, "webhook")
    elif w.event_type.startswith("refund.") and ref:
        rt = db.scalar(select(RefundTransaction).where(RefundTransaction.provider == w.provider,
                                                       RefundTransaction.provider_refund_id == ref.get("id")))
        if rt is None and ref.get("receipt"):
            rt = db.scalar(select(RefundTransaction).where(RefundTransaction.receipt == ref.get("receipt")))
        if rt is None:
            w.status, w.last_error = WebhookStatus.UNMATCHED, "No local refund for this provider refund"
            w.processed_at = utcnow()
            return
        r = db.get(RefundRequest, rt.refund_request_id)
        o = lock_order(db, r.order_id)
        _apply_refund_entity(db, o, r, rt, ref, "webhook")
    else:
        w.status, w.processed_at = WebhookStatus.IGNORED, utcnow()
        return
    w.status, w.processed_at, w.last_error = WebhookStatus.PROCESSED, utcnow(), None


# --- refunds -------------------------------------------------------------------------------------------------

def _refund_order(db: Session, user: User, order_id: int) -> Order:
    from app.services.commerce import get_order
    get_order(db, user, order_id)            # scope check (404 outside scope / org)
    return lock_order(db, order_id)


def create_refund(db: Session, user: User, order_id: int, amount: Decimal | None, reason: str, key: str) -> RefundRequest:
    if not has_permission(user.role, Perm.REFUNDS_INITIATE):
        raise TransferError(403, "Insufficient permissions")
    o = _refund_order(db, user, order_id)
    prior = db.scalar(select(RefundRequest).where(RefundRequest.org_id == o.org_id, RefundRequest.idempotency_key == f"staff:{key}"))
    if prior is not None:
        if prior.order_id != o.id:
            raise TransferError(409, "Idempotency key already used for another refund")
        return prior
    if o.payment_method != PaymentMethod.ONLINE:
        raise TransferError(409, "Cash payments are refunded outside the payment provider")
    txns = db.scalars(select(PaymentTransaction).where(PaymentTransaction.order_id == o.id, PaymentTransaction.status == TxnStatus.CAPTURED)
                      .order_by(PaymentTransaction.id).with_for_update()).all()
    if not txns:
        raise TransferError(409, "There is no verified captured payment to refund")
    txn = max(txns, key=lambda t: _refundable(db, t))
    available = _refundable(db, txn)
    if available <= 0:
        raise TransferError(409, "Nothing left to refund on this order")
    want = to_minor(amount) if amount is not None else available
    if want <= 0:
        raise TransferError(422, "Refund amount must be positive")
    if want > available:
        raise TransferError(409, f"Refund exceeds the refundable amount {o.currency} {from_minor(available)}")
    r = RefundRequest(org_id=o.org_id, order_id=o.id, transaction_id=txn.id, amount_minor=want, currency=txn.currency, reason=reason,
                      status=RefundStatus.REQUESTED, idempotency_key=f"staff:{key}", requested_by_user_id=user.id)
    db.add(r)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Duplicate refund request")
    _event(db, o, "refund_requested", "staff", refund=r, txn=txn, user=user, amount_minor=want, reason=reason)
    _execute(db, o, r, user)
    return r


def execute_refund(db: Session, user: User, refund_id: int) -> RefundRequest:
    """Sends a REQUESTED (customer cancellation / late capture) or FAILED refund to the provider."""
    if not has_permission(user.role, Perm.REFUNDS_INITIATE):
        raise TransferError(403, "Insufficient permissions")
    r = get_refund(db, user, refund_id)
    o = lock_order(db, r.order_id)
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == r.id).with_for_update().execution_options(populate_existing=True))
    if r.status in (RefundStatus.PENDING, RefundStatus.PROCESSED):
        return r   # retried click: idempotent
    if r.status == RefundStatus.REJECTED:
        raise TransferError(409, "This refund request was rejected")
    _execute(db, o, r, user)
    return r


def _execute(db: Session, o: Order, r: RefundRequest, user: User) -> None:
    txn = db.scalar(select(PaymentTransaction).where(PaymentTransaction.id == r.transaction_id).with_for_update())
    if txn.status != TxnStatus.CAPTURED:
        raise TransferError(409, "The payment is not captured")
    if r.amount_minor > _refundable(db, txn, exclude_id=r.id):
        raise TransferError(409, "Refund exceeds the captured amount still refundable")
    p = provider()
    r.initiated_by = user.id
    # retry safety: a previous call may have reached the provider before timing out; adopt it instead of refunding twice
    if r.transactions:
        try:
            known = [x for x in p.payment_refunds(txn.provider_payment_id) if str(x.get("receipt", "")).startswith(f"rf{r.id}-")]
        except ProviderError as e:
            raise TransferError(502, f"Provider unavailable ({e.code}); try again later")
        for ent in known:
            rt = next((t for t in r.transactions if t.receipt == ent.get("receipt")), None)
            if rt is not None and ent.get("status") != "failed":
                _apply_refund_entity(db, o, r, rt, ent, "staff", user)
                return
    rt = RefundTransaction(refund_request_id=r.id, provider=txn.provider, receipt=f"rf{r.id}-{len(r.transactions) + 1}",
                           amount_minor=r.amount_minor, status=RefundStatus.PENDING)
    db.add(rt)
    db.flush()
    r.status = RefundStatus.PENDING
    try:
        ent = p.refund(txn.provider_payment_id, r.amount_minor, rt.receipt, {"order_id": o.id, "refund_request_id": r.id})
    except ProviderError as e:
        if e.retryable:   # outcome unknown: stays PENDING; sync / webhook / retry resolves it by receipt
            rt.failure_reason = f"unconfirmed: {e.code}"
            _event(db, o, "refund_unconfirmed", "staff", refund=r, user=user, code=e.code)
        else:
            rt.status, rt.failure_reason = RefundStatus.FAILED, f"{e.code}: {e.message}"[:300]
            r.status, r.failure_reason = RefundStatus.FAILED, rt.failure_reason
            _event(db, o, "refund_failed", "staff", refund=r, user=user, code=e.code)
        recompute(db, o, "staff", user)
        return
    _event(db, o, "refund_sent", "staff", refund=r, user=user, amount_minor=r.amount_minor, provider_refund_id=ent.get("id"))
    _apply_refund_entity(db, o, r, rt, ent, "staff", user)


def _apply_refund_entity(db: Session, o: Order, r: RefundRequest, rt: RefundTransaction, ent: dict, source: str,
                         user: User | None = None) -> None:
    new = {"processed": RefundStatus.PROCESSED, "failed": RefundStatus.FAILED}.get(ent.get("status"), RefundStatus.PENDING)
    if ent.get("id") and not rt.provider_refund_id:
        rt.provider_refund_id = str(ent["id"])
    if REFUND_RANK[new] < REFUND_RANK.get(rt.status, 1) or (rt.status == RefundStatus.PROCESSED):
        return   # a processed refund is never downgraded by a late / duplicate event
    if int(ent.get("amount") or rt.amount_minor) != rt.amount_minor:
        _recon(db, o.org_id, ReconKind.REFUND_DISCREPANCY, f"refund-amount:{rt.id}", order_id=o.id, refund_id=r.id,
               expected_minor=rt.amount_minor, actual_minor=int(ent.get("amount") or 0))
    rt.status = new
    if r.status != RefundStatus.PROCESSED:
        r.status = new
        r.provider_refund_id = rt.provider_refund_id
        if new == RefundStatus.PROCESSED:
            r.processed_at, r.failure_reason = utcnow(), None
            _event(db, o, "refund_processed", source, refund=r, user=user, amount_minor=r.amount_minor, provider_refund_id=rt.provider_refund_id)
            from app.services.aftersales import on_refund_processed   # returns linked to this refund complete now
            on_refund_processed(db, r)
            from app.services import failed_returns                   # an undeliverable order's return completes too
            failed_returns.on_refund_processed(db, r)
        elif new == RefundStatus.FAILED:
            r.failure_reason = rt.failure_reason = "Provider reported the refund failed"
            _event(db, o, "refund_failed", source, refund=r, user=user)
    recompute(db, o, source, user)


def _sync_refund(db: Session, o: Order, r: RefundRequest, source: str, user: User | None = None) -> None:
    txn = db.get(PaymentTransaction, r.transaction_id)
    for ent in provider().payment_refunds(txn.provider_payment_id):
        rt = next((t for t in r.transactions if t.receipt == ent.get("receipt") or (t.provider_refund_id and t.provider_refund_id == ent.get("id"))), None)
        if rt is not None:
            _apply_refund_entity(db, o, r, rt, ent, source, user)


def sync_refund(db: Session, user: User, refund_id: int) -> RefundRequest:
    r = get_refund(db, user, refund_id)
    o = lock_order(db, r.order_id)
    try:
        _sync_refund(db, o, r, "staff", user)
    except ProviderError as e:
        raise TransferError(502, f"Provider unavailable ({e.code})")
    return r


def reject_refund(db: Session, user: User, refund_id: int, reason: str) -> RefundRequest:
    if not has_permission(user.role, Perm.REFUNDS_INITIATE):
        raise TransferError(403, "Insufficient permissions")
    r = get_refund(db, user, refund_id)
    o = lock_order(db, r.order_id)
    if r.status not in (RefundStatus.REQUESTED, RefundStatus.FAILED):
        raise TransferError(409, f"A {r.status.value} refund cannot be rejected")
    r.status, r.failure_reason = RefundStatus.REJECTED, reason
    _event(db, o, "refund_rejected", "staff", refund=r, user=user, reason=reason)
    recompute(db, o, "staff", user)
    return r


def visible_refunds_stmt(db: Session, user: User):
    from app.services.commerce import visible_orders_stmt
    return select(RefundRequest).where(RefundRequest.org_id == user.org_id,
                                       RefundRequest.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id)))


def get_refund(db: Session, user: User, refund_id: int) -> RefundRequest:
    r = db.scalar(visible_refunds_stmt(db, user).where(RefundRequest.id == refund_id))
    if r is None:
        raise TransferError(404, "Refund not found")
    return r
