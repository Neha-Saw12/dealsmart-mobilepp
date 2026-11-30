"""Phase 7B endpoints.

/customer/orders/{id}/payments...  customer token; own orders only (start, verify, status, refunds)
/customer/invoices...              customer's own invoices (+ PDF)
/payments/webhooks/razorpay        provider webhook: no login, HMAC signature over the raw body, rate limited
/payments/...                      staff: transactions, refunds (refunds:initiate), reconciliation, provider sync
/invoices/...                      staff: invoices, credit notes, billing profile
"""

import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.api.v1.auth import client_ip
from app.api.v1.commerce import _tx, current_customer
from app.core.config import settings
from app.core.ratelimit import LimiterUnavailable, limiter
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm, has_permission
from app.models import (
    AttemptStatus, BillingProfile, BranchCommerceSettings, Customer, Invoice, Order, Organization, PaymentAttempt, PaymentEvent,
    PaymentStatus, PaymentTransaction, ReconciliationRecord, RefundRequest, RefundStatus, TxnStatus, User,
)
from app.models.common import utcnow
from app.schemas import (
    BillingProfileIn, BillingProfileOut, CheckoutPaymentOut, CreditNoteIn, CustomerPaymentStatusOut, CustomerRefundOut,
    InvoiceBriefOut, InvoiceOut, OrderPaymentOut, PaymentEventOut, PaymentSummaryOut, PaymentTxnOut,
    ReasonIn, ReconOut, ReconRunOut, RefundCreateIn, RefundOut, ResolveIn, TxnListItemOut, VerifyPaymentIn,
)
from app.services import audit, commerce, invoices, payments, reconciliation
from app.services.payment_provider import configured, get_provider
from app.services.monitoring import WEBHOOK_REJECTED_METRIC
from app.services.transfers import TransferError

log = logging.getLogger("dealsmart.payments")

customer_pay = APIRouter(prefix="/customer", tags=["customer payments"])
webhooks = APIRouter(prefix="/payments/webhooks", tags=["payment webhooks"])
staff = APIRouter(prefix="/payments", tags=["payments"])
invoice_router = APIRouter(prefix="/invoices", tags=["invoices"])

def limit(key: str, per_minute: int) -> None:
    """Sliding window shared by every API worker (app/core/ratelimit.py)."""
    if not limiter.hit(f"payments|{key}", per_minute, 60):
        raise HTTPException(429, "Too many requests; slow down")


FINAL = (PaymentStatus.PAID, PaymentStatus.FAILED, PaymentStatus.REFUNDED, PaymentStatus.PARTIALLY_REFUNDED, PaymentStatus.CANCELLED)


# --- customer ----------------------------------------------------------------------------------------------------

def _checkout_out(db: Session, a: PaymentAttempt, o: Order, c: Customer) -> CheckoutPaymentOut:
    org = db.get(Organization, o.org_id)
    return CheckoutPaymentOut(attempt_id=a.id, status=a.status.value, provider=a.provider,
                              key_id=get_provider().key_id if configured() else None, provider_order_id=a.provider_order_id,
                              amount_minor=a.amount_minor, currency=a.currency, order_id=o.id, order_reference=o.reference,
                              merchant_name=org.name, prefill={"name": c.full_name, "email": c.email, "contact": c.phone},
                              expires_at=a.expires_at, failure_code=a.failure_code, failure_reason=a.failure_reason)


@customer_pay.post("/orders/{order_id}/payments", response_model=CheckoutPaymentOut, status_code=201)
def start_payment(order_id: int, response: Response, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
                  c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Creates (or reuses) the provider order for this order's exact server-side total."""
    limit(f"cust:{c.id}", settings.customer_payment_requests_per_minute)
    with _tx(db):
        a, replay = payments.start_payment(db, c, order_id, key)
        out = _checkout_out(db, a, db.get(Order, a.order_id), c)
    if a.status == AttemptStatus.FAILED:
        raise HTTPException(502, {"message": "The payment provider is unavailable; try again", "attempt_id": a.id})
    if replay:
        response.status_code = 200
    return out


@customer_pay.post("/orders/{order_id}/payments/verify", response_model=CustomerPaymentStatusOut)
def verify_payment(order_id: int, body: VerifyPaymentIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Checkout handler response. Not proof by itself: the payment is fetched from the provider before anything changes."""
    limit(f"cust:{c.id}", settings.customer_payment_requests_per_minute)
    with _tx(db):
        o = payments.verify_checkout(db, c, order_id, body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature)
        out = _customer_status(db, o)
    return out


def _customer_status(db: Session, o: Order) -> CustomerPaymentStatusOut:
    attempts = db.scalars(select(PaymentAttempt).where(PaymentAttempt.order_id == o.id).order_by(PaymentAttempt.id)).all()
    refunds = db.scalars(select(RefundRequest).where(RefundRequest.order_id == o.id).order_by(RefundRequest.id)).all()
    return CustomerPaymentStatusOut(order_id=o.id, payment_method=o.payment_method, payment_status=o.payment_status,
                                    amount_minor=payments.to_minor(o.grand_total), currency=o.currency,
                                    attempts=attempts, refunds=[CustomerRefundOut.model_validate(r, from_attributes=True) for r in refunds],
                                    final=o.payment_status in FINAL)


@customer_pay.get("/orders/{order_id}/payment", response_model=CustomerPaymentStatusOut)
def my_payment_status(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = _customer_status(db, commerce.customer_order(db, c, order_id))
    return out


@customer_pay.get("/orders/{order_id}/refunds", response_model=list[CustomerRefundOut])
def my_refunds(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        o = commerce.customer_order(db, c, order_id)
        rows = db.scalars(select(RefundRequest).where(RefundRequest.order_id == o.id).order_by(RefundRequest.id)).all()
    return [CustomerRefundOut.model_validate(r, from_attributes=True) for r in rows]


@customer_pay.get("/invoices", response_model=list[InvoiceBriefOut])
def my_invoices(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    return db.scalars(select(Invoice).where(Invoice.customer_id == c.id, Invoice.org_id == c.org_id).order_by(Invoice.id.desc())).all()


@customer_pay.get("/invoices/{invoice_id}", response_model=InvoiceOut)
def my_invoice(invoice_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        inv = invoices.customer_invoice(db, c, invoice_id)
    return inv


@customer_pay.get("/invoices/{invoice_id}/pdf")
def my_invoice_pdf(invoice_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        inv = invoices.customer_invoice(db, c, invoice_id)
    return _pdf(inv)


def _pdf(inv: Invoice) -> Response:
    name = inv.number.replace("/", "-")
    return Response(invoices.render_pdf(inv), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}.pdf"', "Cache-Control": "private, no-store"})


# --- webhook --------------------------------------------------------------------------------------------------------

@webhooks.post("/razorpay", include_in_schema=True)
async def razorpay_webhook(request: Request, db: Session = Depends(get_db)):
    """Verifies X-Razorpay-Signature over the raw body, stores the (redacted) event once, queues processing."""
    limit(f"webhook:{client_ip(request)}", settings.webhook_requests_per_minute)   # proxy-aware client address
    raw = await request.body()
    if len(raw) > 256_000:
        raise HTTPException(413, "Payload too large")
    try:
        with _tx(db):
            w, dup = payments.ingest_webhook(db, raw, request.headers.get("x-razorpay-signature"), request.headers.get("x-razorpay-event-id"))
    except HTTPException as e:
        if e.status_code == 400:      # bad signature / malformed body: counted for monitoring (scripts.monitor)
            log.warning("payment webhook rejected", extra={"event": "payments.webhook_rejected",
                                                       "detail": str(e.detail)[:80]})
            try:
                limiter.add(WEBHOOK_REJECTED_METRIC, 3600)
            except LimiterUnavailable:
                pass
        raise
    return {"status": "duplicate" if dup else "accepted"}


# --- staff: payments ----------------------------------------------------------------------------------------------

def _orders_scope(db: Session, user: User):
    return commerce.visible_orders_stmt(db, user).with_only_columns(Order.id)


@staff.get("/summary", response_model=PaymentSummaryOut)
def payment_summary(db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_READ))):
    scope = _orders_scope(db, user)
    cnt = lambda m, *w: db.scalar(select(func.count()).select_from(m).where(m.org_id == user.org_id, m.order_id.in_(scope), *w))  # noqa: E731
    totals: dict[str, dict[str, int]] = {}
    for cur, s in db.execute(select(PaymentTransaction.currency, func.sum(PaymentTransaction.amount_minor)).where(
            PaymentTransaction.org_id == user.org_id, PaymentTransaction.order_id.in_(scope),
            PaymentTransaction.status == TxnStatus.CAPTURED).group_by(PaymentTransaction.currency)):
        totals.setdefault(cur, {"captured_minor": 0, "refunded_minor": 0})["captured_minor"] = int(s)
    for cur, s in db.execute(select(RefundRequest.currency, func.sum(RefundRequest.amount_minor)).where(
            RefundRequest.org_id == user.org_id, RefundRequest.order_id.in_(scope),
            RefundRequest.status == RefundStatus.PROCESSED).group_by(RefundRequest.currency)):
        totals.setdefault(cur, {"captured_minor": 0, "refunded_minor": 0})["refunded_minor"] = int(s)
    recon = 0
    if has_permission(user.role, Perm.RECONCILIATION_MANAGE):
        recon = db.scalar(select(func.count()).select_from(ReconciliationRecord).where(
            ReconciliationRecord.org_id == user.org_id, ReconciliationRecord.resolved_at.is_(None)))
    return PaymentSummaryOut(
        currency_totals=totals, captured=cnt(PaymentTransaction, PaymentTransaction.status == TxnStatus.CAPTURED),
        pending=cnt(PaymentAttempt, PaymentAttempt.status.in_(payments.ACTIVE)),
        failed=cnt(PaymentTransaction, PaymentTransaction.status == TxnStatus.FAILED),
        refund_requests_open=cnt(RefundRequest, RefundRequest.status.in_([RefundStatus.REQUESTED, RefundStatus.FAILED])),
        refunds_pending=cnt(RefundRequest, RefundRequest.status == RefundStatus.PENDING),
        reconciliation_open=recon, provider_configured=configured())


@staff.get("/transactions", response_model=list[TxnListItemOut])
def list_transactions(status_: TxnStatus | None = Query(None, alias="status"), q: str | None = Query(None, max_length=64),
                      location_id: int | None = None, limit_: int = Query(50, alias="limit", le=200), offset: int = 0,
                      db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_READ))):
    stmt = (select(PaymentTransaction, Order, Customer).join(Order, Order.id == PaymentTransaction.order_id)
            .join(Customer, Customer.id == Order.customer_id)
            .where(PaymentTransaction.org_id == user.org_id, PaymentTransaction.order_id.in_(_orders_scope(db, user))))
    if status_:
        stmt = stmt.where(PaymentTransaction.status == status_)
    if location_id:
        stmt = stmt.where(Order.location_id == location_id)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(PaymentTransaction.provider_payment_id.ilike(like) | Order.reference.ilike(like))
    rows = db.execute(stmt.order_by(PaymentTransaction.id.desc()).limit(limit_).offset(offset)).all()
    see = commerce.can_see_contact(user)
    return [TxnListItemOut(**PaymentTxnOut.model_validate(t).model_dump(), order_id=o.id, order_reference=o.reference,
                           location_id=o.location_id, customer_name=c.full_name if see else None) for t, o, c in rows]


def _order_payment(db: Session, user: User, o: Order) -> OrderPaymentOut:
    q = lambda m: db.scalars(select(m).where(m.order_id == o.id).order_by(m.id)).all()  # noqa: E731
    txns = q(PaymentTransaction)
    captured = payments.captured_minor(db, o.id)
    refunded = payments.refund_minor(db, o.id, [RefundStatus.PROCESSED])
    committed = payments.refund_minor(db, o.id, payments.COMMITTED_REFUND)
    s = db.scalar(select(BranchCommerceSettings).where(BranchCommerceSettings.location_id == o.location_id))
    return OrderPaymentOut(order_id=o.id, order_reference=o.reference, payment_method=o.payment_method, payment_status=o.payment_status,
                           amount_minor=payments.to_minor(o.grand_total), currency=o.currency, captured_minor=captured,
                           refunded_minor=refunded, refundable_minor=max(captured - committed, 0), refund_required=o.refund_required,
                           online_payments_available=bool(s and s.online_payments_enabled and configured()),
                           attempts=q(PaymentAttempt), transactions=txns, refunds=q(RefundRequest),
                           invoices=q(Invoice) if has_permission(user.role, Perm.INVOICES_READ) else [],
                           events=q(PaymentEvent))


@staff.get("/orders/{order_id}", response_model=OrderPaymentOut)
def order_payment(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_READ))):
    with _tx(db):
        out = _order_payment(db, user, commerce.get_order(db, user, order_id))
    return out


@staff.post("/orders/{order_id}/sync", response_model=OrderPaymentOut)
def sync_order(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.RECONCILIATION_MANAGE))):
    """Provider lookup now (e.g. customer says they paid; webhook delayed). Applies only provider-verified state."""
    with _tx(db):
        o = commerce.get_order(db, user, order_id, lock=True)
        try:
            payments.sync_order(db, o, "staff", user)
        except payments.ProviderError as e:
            raise TransferError(502, f"Provider unavailable ({e.code})")
        out = _order_payment(db, user, o)
    return out


# --- staff: refunds -------------------------------------------------------------------------------------------------

def _refund_out(db: Session, r: RefundRequest) -> RefundOut:
    return RefundOut.model_validate(r).model_copy(update={"order_reference": db.scalar(select(Order.reference).where(Order.id == r.order_id))})


@staff.get("/refunds", response_model=list[RefundOut])
def list_refunds(status_: RefundStatus | None = Query(None, alias="status"), limit_: int = Query(50, alias="limit", le=200), offset: int = 0,
                 db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_READ))):
    stmt = payments.visible_refunds_stmt(db, user)
    if status_:
        stmt = stmt.where(RefundRequest.status == status_)
    return [_refund_out(db, r) for r in db.scalars(stmt.order_by(RefundRequest.id.desc()).limit(limit_).offset(offset))]


@staff.get("/refunds/{refund_id}", response_model=RefundOut)
def refund_detail(refund_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_READ))):
    with _tx(db):
        out = _refund_out(db, payments.get_refund(db, user, refund_id))
    return out


@staff.get("/refunds/{refund_id}/events", response_model=list[PaymentEventOut])
def refund_events(refund_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_READ))):
    with _tx(db):
        r = payments.get_refund(db, user, refund_id)
    return db.scalars(select(PaymentEvent).where(PaymentEvent.refund_id == r.id).order_by(PaymentEvent.id)).all()


@staff.post("/orders/{order_id}/refunds", response_model=RefundOut, status_code=201)
def create_refund(order_id: int, body: RefundCreateIn, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
                  db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REFUNDS_INITIATE))):
    with _tx(db):
        out = _refund_out(db, payments.create_refund(db, user, order_id, body.amount, body.reason, key))
    return out


@staff.post("/refunds/{refund_id}/execute", response_model=RefundOut)
def execute_refund(refund_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REFUNDS_INITIATE))):
    with _tx(db):
        out = _refund_out(db, payments.execute_refund(db, user, refund_id))
    return out


@staff.post("/refunds/{refund_id}/reject", response_model=RefundOut)
def reject_refund(refund_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REFUNDS_INITIATE))):
    with _tx(db):
        out = _refund_out(db, payments.reject_refund(db, user, refund_id, body.reason))
    return out


@staff.post("/refunds/{refund_id}/sync", response_model=RefundOut)
def sync_refund(refund_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REFUNDS_INITIATE))):
    with _tx(db):
        out = _refund_out(db, payments.sync_refund(db, user, refund_id))
    return out


# --- staff: reconciliation ------------------------------------------------------------------------------------------

@staff.get("/reconciliation", response_model=list[ReconOut])
def list_recon(include_resolved: bool = False, db: Session = Depends(get_db),
               user: User = Depends(require_permission(Perm.RECONCILIATION_MANAGE))):
    stmt = select(ReconciliationRecord).where(ReconciliationRecord.org_id == user.org_id)
    if not include_resolved:
        stmt = stmt.where(ReconciliationRecord.resolved_at.is_(None))
    return db.scalars(stmt.order_by(ReconciliationRecord.id.desc()).limit(200)).all()


@staff.post("/reconciliation/run", response_model=ReconRunOut)
def run_recon(dry_run: bool = True, grace_minutes: int = Query(10, ge=0, le=1440), db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.RECONCILIATION_MANAGE))):
    with _tx(db):
        found = reconciliation.run(db, user.org_id, dry_run=dry_run, grace_minutes=grace_minutes,
                                   provider_lookup=configured())
        if dry_run:
            db.rollback()
        else:
            audit.record(db, user, user.org_id, "payments.reconciliation_run", "organization", user.org_id, data={"findings": len(found)})
    return ReconRunOut(dry_run=dry_run, findings=found)


@staff.post("/reconciliation/{record_id}/resolve", response_model=ReconOut)
def resolve_recon(record_id: int, body: ResolveIn, db: Session = Depends(get_db),
                  user: User = Depends(require_permission(Perm.RECONCILIATION_MANAGE))):
    with _tx(db):
        r = db.scalar(select(ReconciliationRecord).where(ReconciliationRecord.id == record_id, ReconciliationRecord.org_id == user.org_id)
                      .with_for_update())
        if r is None:
            raise TransferError(404, "Record not found")
        if r.resolved_at is not None:
            raise TransferError(409, "Already resolved")
        r.resolved_at, r.resolved_by, r.resolution = utcnow(), user.id, body.resolution
        audit.record(db, user, user.org_id, "payments.reconciliation_resolved", "reconciliation", r.id,
                     data={"kind": r.kind.value, "resolution": body.resolution})
    return r


# --- staff: invoices ----------------------------------------------------------------------------------------------------

def _invoice_out(db: Session, inv: Invoice) -> InvoiceOut:
    return InvoiceOut.model_validate(inv, from_attributes=True).model_copy(
        update={"order_reference": db.scalar(select(Order.reference).where(Order.id == inv.order_id))})


@invoice_router.get("", response_model=list[InvoiceBriefOut])
def list_invoices(kind: str | None = Query(None, pattern="^(invoice|credit_note)$"), q: str | None = Query(None, max_length=60),
                  limit_: int = Query(50, alias="limit", le=200), offset: int = 0,
                  db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVOICES_READ))):
    stmt = invoices.visible_invoices_stmt(db, user)
    if kind:
        stmt = stmt.where(Invoice.kind == kind.upper())
    if q:
        stmt = stmt.where(Invoice.number.ilike(f"%{q.strip()}%"))
    return db.scalars(stmt.order_by(Invoice.id.desc()).limit(limit_).offset(offset)).all()


@invoice_router.get("/billing-profile", response_model=BillingProfileOut | None)
def get_billing(db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVOICES_READ))):
    return db.scalar(select(BillingProfile).where(BillingProfile.org_id == user.org_id))


@invoice_router.put("/billing-profile", response_model=BillingProfileOut)
def put_billing(body: BillingProfileIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.COMMERCE_CONFIGURE))):
    values = {**body.model_dump(), "updated_by": user.id, "updated_at": utcnow()}
    db.execute(pg_insert(BillingProfile).values(org_id=user.org_id, created_at=utcnow(), **values)
               .on_conflict_do_update(constraint="uq_billing_profile_org", set_=values))
    audit.record(db, user, user.org_id, "invoices.billing_profile", "organization", user.org_id, data=body.model_dump())
    db.commit()
    return db.scalar(select(BillingProfile).where(BillingProfile.org_id == user.org_id))


@invoice_router.get("/{invoice_id}", response_model=InvoiceOut)
def invoice_detail(invoice_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVOICES_READ))):
    with _tx(db):
        out = _invoice_out(db, invoices.get_invoice(db, user, invoice_id))
    return out


@invoice_router.get("/{invoice_id}/pdf")
def invoice_pdf(invoice_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVOICES_READ))):
    with _tx(db):
        inv = invoices.get_invoice(db, user, invoice_id)
    return _pdf(inv)


@invoice_router.post("/orders/{order_id}", response_model=InvoiceOut, status_code=201)
def issue_invoice(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVOICES_ISSUE))):
    with _tx(db):
        out = _invoice_out(db, invoices.issue_invoice(db, user, order_id))
    return out


@invoice_router.post("/{invoice_id}/credit-notes", response_model=InvoiceOut, status_code=201)
def credit_note(invoice_id: int, body: CreditNoteIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.INVOICES_ISSUE))):
    with _tx(db):
        out = _invoice_out(db, invoices.issue_credit_note(db, user, invoice_id, body.refund_request_id))
    return out
