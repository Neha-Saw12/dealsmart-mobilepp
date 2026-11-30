"""Phase 7B financial reconciliation (scheduled: scripts.reconcile_payments).

Compares local attempts / transactions / refunds / order payment state with the provider and opens
ReconciliationRecords for authorized review. Report-only (`dry_run=True`) performs provider lookups but writes nothing.

The only automatic change, in apply mode, follows one auditable rule: a payment or refund state *verified by a
provider lookup* is applied through the same path as a webhook (payment_events source="reconcile").
Balances are never adjusted, refunds are never sent and orders are never re-opened by reconciliation.
"""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AttemptStatus, Order, OrderStatus, PaymentAttempt, PaymentMethod, PaymentTransaction, PaymentWebhookEvent, ReconKind,
    RefundRequest, RefundStatus, RefundTransaction, TxnStatus, WebhookStatus,
)
from app.models.common import utcnow
from app.services import payments
from app.services.payment_provider import ProviderError


def run(db: Session, org_id: int, *, dry_run: bool = True, grace_minutes: int = 10, provider_lookup: bool = True) -> list[dict]:
    now = utcnow()
    cutoff = now - timedelta(minutes=grace_minutes)
    findings: list[dict] = []

    def find(kind: ReconKind, key: str, **f):
        findings.append({"kind": kind.value, "key": key, **{k: v for k, v in f.items() if k != "details"}, "details": f.get("details", {})})
        if not dry_run:
            payments._recon(db, org_id, kind, key, **f)

    # 1. provider says paid / refunded, we never heard (missing webhook)
    if provider_lookup:
        p = payments.provider()
        stale = db.scalars(select(PaymentAttempt).where(PaymentAttempt.org_id == org_id, PaymentAttempt.status.in_(payments.ACTIVE),
                                                        PaymentAttempt.provider_order_id.is_not(None), PaymentAttempt.created_at <= cutoff)).all()
        for a in stale:
            try:
                remote = p.order_payments(a.provider_order_id)
            except ProviderError as e:
                find(ReconKind.MISSING_WEBHOOK, f"lookup:{a.id}", order_id=a.order_id, attempt_id=a.id, details={"lookup_error": e.code})
                continue
            known = set(db.scalars(select(PaymentTransaction.provider_payment_id).where(PaymentTransaction.attempt_id == a.id)))
            for pay in remote:
                if pay.get("status") in ("captured", "authorized") and pay.get("id") not in known:
                    find(ReconKind.MISSING_WEBHOOK, f"missing:{pay['id']}", order_id=a.order_id, attempt_id=a.id,
                         actual_minor=int(pay.get("amount") or 0), details={"provider_payment_id": pay["id"], "provider_status": pay["status"]})
                    if not dry_run:
                        o = payments.lock_order(db, a.order_id)
                        payments.apply_payment(db, o, a, pay, "reconcile")
        pending = db.execute(select(RefundTransaction, RefundRequest).join(RefundRequest, RefundRequest.id == RefundTransaction.refund_request_id)
                             .where(RefundRequest.org_id == org_id, RefundTransaction.status == RefundStatus.PENDING,
                                    RefundTransaction.created_at <= cutoff)).all()
        for rt, r in pending:
            txn = db.get(PaymentTransaction, r.transaction_id)
            try:
                remote = {x.get("receipt"): x for x in p.payment_refunds(txn.provider_payment_id)}
            except ProviderError:
                continue
            ent = remote.get(rt.receipt)
            if ent is None or ent.get("status") != "pending":
                find(ReconKind.REFUND_DISCREPANCY, f"refund-pending:{rt.id}", order_id=r.order_id, refund_id=r.id,
                     expected_minor=rt.amount_minor, details={"provider_status": ent.get("status") if ent else "not_found"})
                if not dry_run and ent is not None:
                    o = payments.lock_order(db, r.order_id)
                    payments._apply_refund_entity(db, o, r, rt, ent, "reconcile")

    # 2. duplicate provider events received
    for w in db.scalars(select(PaymentWebhookEvent).where(PaymentWebhookEvent.org_id == org_id, PaymentWebhookEvent.duplicate_count > 0)):
        find(ReconKind.DUPLICATE_EVENT, f"dupevent:{w.id}:{w.duplicate_count}", details={"event_id": w.event_id, "type": w.event_type,
                                                                                          "duplicates": w.duplicate_count})
    # 3. captures without a matching order (verified webhooks we could not attribute)
    for w in db.scalars(select(PaymentWebhookEvent).where(PaymentWebhookEvent.org_id == org_id, PaymentWebhookEvent.status == WebhookStatus.UNMATCHED)):
        pay = w.payload.get("payment") or {}
        if pay.get("status") == "captured":
            find(ReconKind.CAPTURE_WITHOUT_ORDER, f"orphan:{w.provider_payment_id}", actual_minor=pay.get("amount"),
                 details={"provider_payment_id": w.provider_payment_id, "provider_order_id": w.provider_order_id})
    # 4. captures per order
    txns = db.execute(select(PaymentTransaction, PaymentAttempt, Order).join(PaymentAttempt, PaymentAttempt.id == PaymentTransaction.attempt_id)
                      .join(Order, Order.id == PaymentTransaction.order_id)
                      .where(PaymentTransaction.org_id == org_id, PaymentTransaction.status == TxnStatus.CAPTURED)).all()
    per_order: dict[int, list] = {}
    for t, a, o in txns:
        per_order.setdefault(o.id, []).append(t)
        if t.amount_minor != a.amount_minor:
            find(ReconKind.AMOUNT_MISMATCH, f"amount:{t.id}", order_id=o.id, attempt_id=a.id, transaction_id=t.id,
                 expected_minor=a.amount_minor, actual_minor=t.amount_minor)
        settled = payments.refund_minor(db, o.id, [RefundStatus.REQUESTED, RefundStatus.PENDING, RefundStatus.PROCESSED])
        if o.status == OrderStatus.CANCELLED and settled < payments.captured_minor(db, o.id):
            find(ReconKind.CAPTURED_ON_CANCELLED, f"late:{t.id}", order_id=o.id, transaction_id=t.id, actual_minor=t.amount_minor)
    for oid, ts in per_order.items():
        if len(ts) > 1:
            find(ReconKind.DUPLICATE_CAPTURE, f"dup:{max(t.id for t in ts)}", order_id=oid, actual_minor=sum(t.amount_minor for t in ts))
    # 5. refunds above captured funds
    over = db.execute(select(RefundRequest.order_id, func.sum(RefundRequest.amount_minor)).where(
        RefundRequest.org_id == org_id, RefundRequest.status == RefundStatus.PROCESSED).group_by(RefundRequest.order_id)).all()
    for oid, refunded in over:
        cap = payments.captured_minor(db, oid)
        if int(refunded) > cap:
            find(ReconKind.REFUND_DISCREPANCY, f"over:{oid}", order_id=oid, expected_minor=cap, actual_minor=int(refunded))
    # 6. order payment state vs. verified facts
    for o in db.scalars(select(Order).where(Order.org_id == org_id, Order.payment_method == PaymentMethod.ONLINE)):
        exp = payments.expected_status(db, o)
        if exp != o.payment_status:
            find(ReconKind.STATUS_MISMATCH, f"status:{o.id}:{exp.value}", order_id=o.id,
                 details={"order_payment_status": o.payment_status.value, "expected": exp.value})
    # 7. attempts whose window closed but still look live (expiry job not running)
    for a in db.scalars(select(PaymentAttempt).where(PaymentAttempt.org_id == org_id, PaymentAttempt.status == AttemptStatus.CREATED,
                                                     PaymentAttempt.expires_at < now - timedelta(minutes=grace_minutes))):
        find(ReconKind.MISSING_WEBHOOK, f"stale-attempt:{a.id}", order_id=a.order_id, attempt_id=a.id,
             details={"note": "attempt past its payment window; check the expiry job and provider status"})
    return findings
