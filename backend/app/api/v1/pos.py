"""Store POS endpoints (services.pos). Every route is staff-only and branch-scoped.

Configuration (pos:manage):      GET/PUT /pos/settings/{location_id}, POST/PATCH /pos/registers, offline enroll / revoke
Cashier (pos:sell):              sessions (own), lookup, customers, quote, sales (Idempotency-Key), receipts, reprint,
                                 returns (Idempotency-Key; supervisor approval code unless pos:supervise), offline pack / sync
Supervisor (pos:supervise):      approvals, session review, allocations, sync conflicts, reports, events
Finance (reconciliation:manage): match UPI / card tenders to a statement
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.tracking import _tx
from app.core.db import get_db
from app.core.deps import accessible_location_ids, require_permission
from app.core.permissions import Perm, has_permission
from app.models import (
    Customer, PosEvent, PosPayment, PosRegister, PosReturn, PosSale, PosSession, PosSessionStatus, PosSyncConflict, SaleSource,
    TenderMethod, TenderStatus, User,
)
from app.schemas.pos import (
    AllocateIn, ApprovalIn, ApprovalOut, CashMovementIn, ConflictOut, LookupOut, MatchIn, OfflinePackOut, OfflineStatusOut,
    PaymentOut, PosCustomerOut, PosEventOut, PosSettingsIn, PosSettingsOut, QuoteIn, QuoteOut, PosReceiptOut, RegisterIn, RegisterOut,
    RegisterPatch, ResolveConflictIn, PosReturnIn, PosReturnLookupOut, PosReturnOut, PosReviewIn, SaleIn, SaleOut, SessionCloseIn, SessionOpenIn,
    SessionOut, SummaryOut, SyncIn, SyncResultOut, TenderRowOut,
)
from app.services import pos as svc
from app.services.transfers import TransferError

router = APIRouter(prefix="/pos", tags=["store pos"])
Key = Header(..., alias="Idempotency-Key", min_length=8, max_length=100)
OptKey = Header(None, alias="Idempotency-Key", min_length=8, max_length=100)
SELL = Depends(require_permission(Perm.POS_SELL))
SUPERVISE = Depends(require_permission(Perm.POS_SUPERVISE))
MANAGE = Depends(require_permission(Perm.POS_MANAGE))
IST = ZoneInfo("Asia/Kolkata")


def _name(db: Session, user_id: int | None) -> str | None:
    u = db.get(User, user_id) if user_id else None
    return u.full_name if u else None


def _payment(p: PosPayment) -> dict:
    return {"id": p.id, "method": p.method.value, "direction": p.direction, "amount": p.amount, "tendered": p.tendered, "change": p.change,
            "reference": p.reference, "status": p.status.value, "statement_reference": p.statement_reference, "matched_at": p.matched_at,
            "created_at": p.created_at}


def _register(db: Session, r: PosRegister) -> dict:
    s = svc._open_session_for_register(db, r.id)
    return {"id": r.id, "location_id": r.location_id, "code": r.code, "name": r.name, "is_active": r.is_active,
            "offline_enrolled": r.offline_enrollment_id is not None, "offline_receipt_prefix": r.offline_receipt_prefix,
            "open_session_id": s.id if s else None, "open_session_cashier": _name(db, s.cashier_id) if s else None}


def _session(db: Session, user: User, s: PosSession) -> dict:
    reg = db.get(PosRegister, s.register_id)
    supervisor = has_permission(user.role, Perm.POS_SUPERVISE)
    blind = s.status == PosSessionStatus.OPEN and not supervisor    # blind count: the cashier never sees expected cash first
    return {"id": s.id, "location_id": s.location_id, "register_id": s.register_id, "register_code": reg.code, "cashier_id": s.cashier_id,
            "cashier_name": _name(db, s.cashier_id), "status": s.status.value, "currency": s.currency, "opening_float": s.opening_float,
            "opened_at": s.opened_at, "closed_at": s.closed_at, "counted_cash": s.counted_cash, "expected_cash": s.expected_cash,
            "variance": s.variance, "close_note": s.close_note, "reviewed_by": s.reviewed_by, "reviewed_at": s.reviewed_at,
            "review_note": s.review_note, "totals": None if blind else svc.session_totals(db, s)}


def _sale(db: Session, sale: PosSale, replayed: bool = False) -> dict:
    reg = db.get(PosRegister, sale.register_id)
    c = db.get(Customer, sale.customer_id) if sale.customer_id else None
    return {"id": sale.id, "number": sale.number, "location_id": sale.location_id, "register_id": sale.register_id, "register_code": reg.code,
            "session_id": sale.session_id, "cashier_id": sale.cashier_id, "cashier_name": _name(db, sale.cashier_id) or "",
            "source": sale.source.value, "status": sale.status.value, "customer_id": sale.customer_id,
            "customer_name": c.full_name if c else sale.guest_name, "subtotal": sale.subtotal, "discount_total": sale.discount_total,
            "tax_total": sale.tax_total, "grand_total": sale.grand_total, "change_given": sale.change_given, "currency": sale.currency,
            "prices_include_tax": sale.prices_include_tax, "discount_approved_by": sale.discount_approved_by, "reprint_count": sale.reprint_count,
            "sold_at": sale.sold_at, "synced_at": sale.synced_at,
            "lines": [{k: getattr(ln, k) for k in ("id", "sku_id", "sku_code", "barcode", "product_name", "quantity", "catalog_unit_price", "unit_price",
                                                    "tax_rate_pct", "line_subtotal", "line_discount", "line_tax", "line_total", "discount_reason",
                                                    "returned_quantity", "stock_deducted")} for ln in sale.lines],
            "payments": [_payment(p) for p in svc.sale_payments(db, sale.id)], "replayed": replayed}


def _return(db: Session, r: PosReturn, replayed: bool = False) -> dict:
    sale = db.get(PosSale, r.sale_id)
    return {"id": r.id, "number": r.number, "sale_id": r.sale_id, "sale_number": sale.number, "location_id": r.location_id,
            "register_id": r.register_id, "session_id": r.session_id, "reason": r.reason, "note": r.note, "refund_total": r.refund_total,
            "currency": r.currency, "created_by": r.created_by, "created_by_name": _name(db, r.created_by) or "", "approved_by": r.approved_by,
            "approved_by_name": _name(db, r.approved_by) or "", "created_at": r.created_at,
            "lines": [{k: getattr(ln, k) for k in ("id", "sale_line_id", "sku_code", "product_name", "quantity", "condition", "refund_amount",
                                                    "restocked_quantity")} for ln in r.lines],
            "payments": [_payment(p) for p in svc.return_payments(db, r.id)], "replayed": replayed}


def _scope(db: Session, user: User, stmt, col, location_id: int | None):
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(col.in_(allowed))
    if location_id is not None:
        svc.scoped_branch(db, user, location_id)
        stmt = stmt.where(col == location_id)
    return stmt


def _day_range(date_from: date | None, date_to: date | None) -> tuple[datetime, datetime]:
    """Business days in India Standard Time (the receipt dates customers and cashiers see)."""
    today = datetime.now(IST).date()
    start = datetime.combine(date_from or today, time.min, IST)
    end = datetime.combine((date_to or date_from or today) + timedelta(days=1), time.min, IST)
    if end <= start:
        raise TransferError(422, "The end date is before the start date")
    return start, end


# --- configuration ----------------------------------------------------------------------------------------------------

@router.get("/settings/{location_id}", response_model=PosSettingsOut | None)
def get_settings(location_id: int, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        svc.scoped_branch(db, user, location_id)
        s = svc.settings_for(db, user.org_id, location_id)
    return s and {**{k: getattr(s, k) for k in PosSettingsIn.model_fields}, "location_id": s.location_id, "updated_at": s.updated_at}


@router.put("/settings/{location_id}", response_model=PosSettingsOut)
def put_settings(location_id: int, body: PosSettingsIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        s = svc.upsert_settings(db, user, location_id, body.model_dump())
        out = {**{k: getattr(s, k) for k in PosSettingsIn.model_fields}, "location_id": s.location_id, "updated_at": s.updated_at}
    return out


@router.get("/registers", response_model=list[RegisterOut])
def registers(location_id: int | None = None, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        stmt = _scope(db, user, select(PosRegister).where(PosRegister.org_id == user.org_id), PosRegister.location_id, location_id)
        out = [_register(db, r) for r in db.scalars(stmt.order_by(PosRegister.location_id, PosRegister.code))]
    return out


@router.post("/registers", response_model=RegisterOut, status_code=201)
def create_register(body: RegisterIn, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _register(db, svc.create_register(db, user, body.location_id, body.code, body.name))
    return out


@router.patch("/registers/{register_id}", response_model=RegisterOut)
def update_register(register_id: int, body: RegisterPatch, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        out = _register(db, svc.update_register(db, user, register_id, body.name, body.is_active))
    return out


# --- sessions ---------------------------------------------------------------------------------------------------------

@router.post("/sessions", response_model=SessionOut, status_code=201)
def open_session(body: SessionOpenIn, key: str | None = OptKey, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = _session(db, user, svc.open_session(db, user, body.register_id, body.opening_float, key))
    return out


@router.get("/sessions/current", response_model=SessionOut | None)
def current_session(db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        s = svc.current_session(db, user)
        out = _session(db, user, s) if s else None
    return out


@router.get("/sessions", response_model=list[SessionOut])
def sessions(location_id: int | None = None, register_id: int | None = None, status: PosSessionStatus | None = None,
             limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        stmt = _scope(db, user, select(PosSession).where(PosSession.org_id == user.org_id), PosSession.location_id, location_id)
        if not has_permission(user.role, Perm.POS_SUPERVISE):
            stmt = stmt.where(PosSession.cashier_id == user.id)               # cashiers see their own shifts
        if register_id is not None:
            stmt = stmt.where(PosSession.register_id == register_id)
        if status is not None:
            stmt = stmt.where(PosSession.status == status)
        out = [_session(db, user, s) for s in db.scalars(stmt.order_by(PosSession.id.desc()).limit(limit).offset(offset))]
    return out


@router.get("/sessions/{session_id}", response_model=SessionOut)
def session(session_id: int, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        s = svc.get_session(db, user, session_id)
        if s.cashier_id != user.id and not has_permission(user.role, Perm.POS_SUPERVISE):
            raise TransferError(404, "Session not found")
        out = _session(db, user, s)
    return out


@router.post("/sessions/{session_id}/close", response_model=SessionOut)
def close_session(session_id: int, body: SessionCloseIn, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = _session(db, user, svc.close_session(db, user, session_id, body.counted_cash, body.note))
    return out


@router.post("/sessions/{session_id}/review", response_model=SessionOut)
def review_session(session_id: int, body: PosReviewIn, db: Session = Depends(get_db), user: User = SUPERVISE):
    with _tx(db):
        out = _session(db, user, svc.review_session(db, user, session_id, body.note))
    return out


@router.post("/sessions/{session_id}/cash", status_code=201)
def cash_movement(session_id: int, body: CashMovementIn, db: Session = Depends(get_db), user: User = SELL) -> dict:
    with _tx(db):
        m = svc.cash_movement(db, user, session_id, body.kind, body.amount, body.reason, body.approval_code)
        out = {"id": m.id, "kind": m.kind, "amount": str(m.amount), "approved_by": m.approved_by}
    return out


@router.post("/approvals", response_model=ApprovalOut, status_code=201)
def approval(body: ApprovalIn, db: Session = Depends(get_db), user: User = SUPERVISE):
    """A single-use code (10 minutes) the supervisor reads out to the cashier. Only its hash is stored."""
    with _tx(db):
        ap, code = svc.create_approval(db, user, body.session_id, body.kind, body.max_discount_pct, body.max_amount, body.reason)
        out = {"id": ap.id, "kind": ap.kind.value, "code": code, "expires_at": ap.expires_at, "max_discount_pct": ap.max_discount_pct,
               "max_amount": ap.max_amount}
    return out


# --- billing ----------------------------------------------------------------------------------------------------------

@router.get("/lookup", response_model=list[LookupOut])
def lookup(session_id: int, q: str = Query(min_length=1, max_length=100), db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        s = svc.get_session(db, user, session_id)
        out = svc.lookup(db, user, s.location_id, q)
    return out


@router.get("/customers", response_model=list[PosCustomerOut])
def customers(q: str = Query(min_length=6, max_length=255), db: Session = Depends(get_db), user: User = SELL):
    return svc.find_customers(db, user, q)


@router.post("/quote", response_model=QuoteOut)
def quote(body: QuoteIn, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = svc.quote(db, user, body.session_id, [ln.model_dump() for ln in body.lines], body.reservation_reference)
    return out


@router.post("/sales", response_model=SaleOut, status_code=201)
def create_sale(body: SaleIn, key: str = Key, db: Session = Depends(get_db), user: User = SELL):
    """Bills the basket at server prices. The Idempotency-Key makes a retried tap or a lost response bill exactly once."""
    with _tx(db):
        sale, replayed = svc.create_sale(db, user, body.model_dump(), key)
        out = _sale(db, sale, replayed)
    return out


@router.get("/sales", response_model=list[SaleOut])
def sales(location_id: int | None = None, register_id: int | None = None, session_id: int | None = None, number: str | None = None,
          source: SaleSource | None = None, date_from: date | None = None, date_to: date | None = None,
          limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        stmt = _scope(db, user, select(PosSale).where(PosSale.org_id == user.org_id), PosSale.location_id, location_id)
        if not has_permission(user.role, Perm.POS_SUPERVISE):
            stmt = stmt.where(PosSale.cashier_id == user.id)
        for col, v in ((PosSale.register_id, register_id), (PosSale.session_id, session_id), (PosSale.source, source)):
            if v is not None:
                stmt = stmt.where(col == v)
        if number:
            stmt = stmt.where(PosSale.number.ilike(f"%{number.strip()}%"))
        if date_from or date_to:
            start, end = _day_range(date_from, date_to)
            stmt = stmt.where(PosSale.sold_at >= start, PosSale.sold_at < end)
        out = [_sale(db, s) for s in db.scalars(stmt.order_by(PosSale.id.desc()).limit(limit).offset(offset))]
    return out


@router.get("/sales/by-number", response_model=PosReturnLookupOut)
def sale_by_number(number: str = Query(min_length=3, max_length=60), db: Session = Depends(get_db), user: User = SELL):
    """Receipt-based return lookup: the sale with per-line return eligibility and what is refundable per method."""
    with _tx(db):
        sale = svc.lookup_sale(db, user, number)
        out = {"sale": _sale(db, sale), "lines": svc.returnable(db, sale),
               "refundable_by_method": {m.value: v for m, v in svc._paid_by_method(db, sale.id).items()}}
    return out


@router.get("/sales/{sale_id}", response_model=SaleOut)
def sale(sale_id: int, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = _sale(db, svc.get_sale(db, user, sale_id))
    return out


@router.get("/sales/{sale_id}/receipt", response_model=PosReceiptOut)
def receipt(sale_id: int, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = svc.receipt(db, svc.get_sale(db, user, sale_id))
    return out


@router.post("/sales/{sale_id}/reprint", response_model=PosReceiptOut)
def reprint(sale_id: int, db: Session = Depends(get_db), user: User = SELL):
    """Duplicate copy: counted and audited; the printout is marked as a duplicate."""
    with _tx(db):
        out = svc.receipt(db, svc.reprint(db, user, sale_id))
    return out


# --- returns ----------------------------------------------------------------------------------------------------------

@router.post("/returns", response_model=PosReturnOut, status_code=201)
def create_return(body: PosReturnIn, key: str = Key, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        ret, replayed = svc.create_return(db, user, body.model_dump(), key)
        out = _return(db, ret, replayed)
    return out


@router.get("/returns", response_model=list[PosReturnOut])
def returns(location_id: int | None = None, sale_id: int | None = None, date_from: date | None = None, date_to: date | None = None,
            limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        stmt = _scope(db, user, select(PosReturn).where(PosReturn.org_id == user.org_id), PosReturn.location_id, location_id)
        if not has_permission(user.role, Perm.POS_SUPERVISE):
            stmt = stmt.where(PosReturn.created_by == user.id)
        if sale_id is not None:
            stmt = stmt.where(PosReturn.sale_id == sale_id)
        if date_from or date_to:
            start, end = _day_range(date_from, date_to)
            stmt = stmt.where(PosReturn.created_at >= start, PosReturn.created_at < end)
        out = [_return(db, r) for r in db.scalars(stmt.order_by(PosReturn.id.desc()).limit(limit).offset(offset))]
    return out


@router.get("/returns/{return_id}", response_model=PosReturnOut)
def get_return(return_id: int, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = _return(db, svc.get_return(db, user, return_id))
    return out


# --- reconciliation and reports ---------------------------------------------------------------------------------------

@router.get("/payments", response_model=list[TenderRowOut])
def payments(status: TenderStatus | None = None, method: TenderMethod | None = None, location_id: int | None = None,
             date_from: date | None = None, date_to: date | None = None, limit: int = Query(100, le=500), offset: int = 0,
             db: Session = Depends(get_db), user: User = SUPERVISE):
    with _tx(db):
        stmt = _scope(db, user, select(PosPayment).where(PosPayment.org_id == user.org_id), PosPayment.location_id, location_id)
        if status is not None:
            stmt = stmt.where(PosPayment.status == status)
        if method is not None:
            stmt = stmt.where(PosPayment.method == method)
        if date_from or date_to:
            start, end = _day_range(date_from, date_to)
            stmt = stmt.where(PosPayment.created_at >= start, PosPayment.created_at < end)
        out = []
        for p in db.scalars(stmt.order_by(PosPayment.id.desc()).limit(limit).offset(offset)):
            doc = db.get(PosSale, p.sale_id).number if p.sale_id else db.get(PosReturn, p.return_id).number
            out.append({**_payment(p), "currency": db.get(PosSession, p.session_id).currency, "location_id": p.location_id, "session_id": p.session_id,
                        "sale_id": p.sale_id, "return_id": p.return_id,
                        "document_number": doc})
    return out


@router.post("/payments/{payment_id}/match", response_model=PaymentOut)
def match_payment(payment_id: int, body: MatchIn, db: Session = Depends(get_db),
                  user: User = Depends(require_permission(Perm.RECONCILIATION_MANAGE))):
    with _tx(db):
        out = _payment(svc.match_payment(db, user, payment_id, body.statement_reference))
    return out


@router.get("/reports/summary", response_model=SummaryOut)
def summary(location_id: int | None = None, date_from: date | None = None, date_to: date | None = None, db: Session = Depends(get_db),
            user: User = SUPERVISE):
    with _tx(db):
        start, end = _day_range(date_from, date_to)
        out = svc.summary(db, user, location_id, start, end)
    return out


@router.get("/events", response_model=list[PosEventOut])
def events(location_id: int | None = None, session_id: int | None = None, sale_id: int | None = None, limit: int = Query(100, le=500),
           offset: int = 0, db: Session = Depends(get_db), user: User = SUPERVISE):
    with _tx(db):
        stmt = _scope(db, user, select(PosEvent).where(PosEvent.org_id == user.org_id), PosEvent.location_id, location_id)
        if session_id is not None:
            stmt = stmt.where(PosEvent.session_id == session_id)
        if sale_id is not None:
            stmt = stmt.where(PosEvent.sale_id == sale_id)
        out = [{"id": e.id, "event": e.event, "actor_user_id": e.actor_user_id, "actor_name": _name(db, e.actor_user_id), "register_id": e.register_id,
                "session_id": e.session_id, "sale_id": e.sale_id, "return_id": e.return_id, "details": e.details, "created_at": e.created_at}
               for e in db.scalars(stmt.order_by(PosEvent.id.desc()).limit(limit).offset(offset))]
    return out


# --- offline billing --------------------------------------------------------------------------------------------------

@router.post("/registers/{register_id}/offline/enroll", response_model=OfflineStatusOut)
def enroll(register_id: int, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        svc.enroll_offline(db, user, register_id)
        out = svc.offline_status(db, user, register_id)
    return out


@router.post("/registers/{register_id}/offline/revoke", response_model=OfflineStatusOut)
def revoke(register_id: int, db: Session = Depends(get_db), user: User = MANAGE):
    with _tx(db):
        svc.revoke_offline(db, user, register_id)
        out = svc.offline_status(db, user, register_id)
    return out


@router.get("/registers/{register_id}/offline", response_model=OfflineStatusOut)
def offline_status(register_id: int, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = svc.offline_status(db, user, register_id)
    return out


@router.post("/registers/{register_id}/allocations", response_model=OfflineStatusOut)
def allocate(register_id: int, body: AllocateIn, db: Session = Depends(get_db), user: User = SUPERVISE):
    with _tx(db):
        svc.allocate(db, user, register_id, [i.model_dump() for i in body.items])
        out = svc.offline_status(db, user, register_id)
    return out


@router.post("/registers/{register_id}/allocations/release", response_model=OfflineStatusOut)
def release(register_id: int, db: Session = Depends(get_db), user: User = SUPERVISE):
    with _tx(db):
        svc.release_allocations(db, user, register_id)
        out = svc.offline_status(db, user, register_id)
    return out


@router.get("/registers/{register_id}/offline-pack", response_model=OfflinePackOut)
def offline_pack(register_id: int, db: Session = Depends(get_db), user: User = SELL):
    with _tx(db):
        out = svc.offline_pack(db, user, register_id)
    return out


@router.post("/registers/{register_id}/sync", response_model=list[SyncResultOut])
def sync(register_id: int, body: SyncIn, db: Session = Depends(get_db), user: User = SELL):
    """Idempotent: every offline sale carries its device-generated id; sending a batch again records nothing twice."""
    with _tx(db):
        out = svc.sync(db, user, register_id, [s.model_dump() for s in body.sales])
    return out


@router.get("/conflicts", response_model=list[ConflictOut])
def conflicts(location_id: int | None = None, register_id: int | None = None, open_only: bool = True, limit: int = Query(100, le=500),
              db: Session = Depends(get_db), user: User = SUPERVISE):
    with _tx(db):
        stmt = _scope(db, user, select(PosSyncConflict).where(PosSyncConflict.org_id == user.org_id), PosSyncConflict.location_id, location_id)
        if register_id is not None:
            stmt = stmt.where(PosSyncConflict.register_id == register_id)
        if open_only:
            stmt = stmt.where(PosSyncConflict.resolved_at.is_(None))
        out = []
        for c in db.scalars(stmt.order_by(PosSyncConflict.id.desc()).limit(limit)):
            out.append({"id": c.id, "location_id": c.location_id, "register_id": c.register_id, "register_code": db.get(PosRegister, c.register_id).code,
                        "sale_id": c.sale_id, "sale_number": db.get(PosSale, c.sale_id).number if c.sale_id else None,
                        "offline_client_id": c.offline_client_id, "kind": c.kind.value, "details": c.details, "created_at": c.created_at,
                        "resolved_at": c.resolved_at, "resolution": c.resolution})
    return out


@router.post("/conflicts/{conflict_id}/resolve", response_model=dict)
def resolve_conflict(conflict_id: int, body: ResolveConflictIn, db: Session = Depends(get_db), user: User = SUPERVISE):
    with _tx(db):
        c = svc.resolve_conflict(db, user, conflict_id, body.resolution, body.retry_stock)
        out = {"id": c.id, "resolved_at": c.resolved_at.isoformat(), "resolution": c.resolution}
    return out
