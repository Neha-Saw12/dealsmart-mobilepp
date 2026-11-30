"""Store POS: branch-scoped register sessions, server-priced walk-in sales, receipts, store returns, drawer and tender
reconciliation, and controlled offline billing (enrolled registers, bounded stock allocations, idempotent sync).

Reused building blocks
  * inventory.apply_movement / lock_balances: row locks in a fixed order, non-negative checks, idempotency keys, ledger.
      sale    -> POS_SALE        on_hand -= q                     key possale:{sale}:line:{line}
      return  -> RETURN_RESTOCK  on_hand += q (sellable only)     key posreturn:{return}:line:{line}
      offline allocation -> RESERVE / RELEASE  (and POS_SALE with reserved -= consumed at sync)
    POS sales take only *available* stock (on_hand - reserved): units promised to online orders are never billed twice.
  * commerce.money / availability (Decimal half-up per line), invoices.next_number (gap-free per-branch receipt numbers,
    row-locked), aftersales.policy_for (category return windows) and aftersales._line_refund (last unit absorbs rounding).
  * audit.record for every privileged action, plus the append-only pos_events trail.

Money: UPI and card tenders are recorded with the terminal / UPI reference and stay UNVERIFIED until finance matches
them to a statement (reconciliation:manage). Nothing here claims a provider confirmed a payment.
"""
import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, has_permission
from app.core.ratelimit import limiter
from app.models import (
    ApprovalKind, BillingProfile, ConflictKind, Customer, CustomerStatus, Location, LocationType, MovementType, PosApproval,
    PosCashMovement, PosEvent, PosOfflineAllocation, PosPayment, PosRegister, PosReturn, PosReturnLine, PosSale, PosSaleLine,
    PosSession, PosSessionStatus, PosSettings, PosSyncConflict, Product, ProductStatus, SaleSource, SaleStatus, Sku,
    TenderMethod, TenderStatus, User,
)
from app.models.common import utcnow
from app.services import audit
from app.services.commerce import availability, money
from app.services.inventory import InventoryError, MovementRequest, apply_movement, lock_balances
from app.services.transfers import TransferError

REF_SALE, REF_RETURN, REF_ALLOC = "pos_sale", "pos_return", "pos_offline_allocation"
ZERO = Decimal("0.00")
APPROVAL_MINUTES = 10
RETURN_REASONS = ("damaged", "defective", "wrong_item", "not_as_described", "changed_mind", "other")
S = PosSessionStatus


def _need(user: User, perm: Perm) -> None:
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")


def _hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


# --- scope -------------------------------------------------------------------------------------------------------------

def scoped_branch(db: Session, user: User, location_id: int) -> Location:
    loc = db.get(Location, location_id)
    allowed = accessible_location_ids(db, user)
    if loc is None or loc.org_id != user.org_id or (allowed is not None and loc.id not in allowed):
        raise TransferError(404, "Branch not found")
    if loc.type not in (LocationType.BRANCH, LocationType.VEHICLE):
        raise TransferError(422, "Store POS runs at branches and mobile stores, not godowns")
    return loc


def visible_location_ids(db: Session, user: User) -> set[int] | None:
    return accessible_location_ids(db, user)


def get_register(db: Session, user: User, register_id: int, lock: bool = False) -> PosRegister:
    stmt = select(PosRegister).where(PosRegister.id == register_id, PosRegister.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    reg = db.scalar(stmt)
    allowed = accessible_location_ids(db, user)
    if reg is None or (allowed is not None and reg.location_id not in allowed):
        raise TransferError(404, "Register not found")
    return reg


def get_session(db: Session, user: User, session_id: int, lock: bool = False) -> PosSession:
    stmt = select(PosSession).where(PosSession.id == session_id, PosSession.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    s = db.scalar(stmt)
    allowed = accessible_location_ids(db, user)
    if s is None or (allowed is not None and s.location_id not in allowed):
        raise TransferError(404, "Session not found")
    return s


def get_sale(db: Session, user: User, sale_id: int, lock: bool = False) -> PosSale:
    stmt = select(PosSale).where(PosSale.id == sale_id, PosSale.org_id == user.org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    sale = db.scalar(stmt)
    allowed = accessible_location_ids(db, user)
    if sale is None or (allowed is not None and sale.location_id not in allowed):
        raise TransferError(404, "Sale not found")
    return sale


def get_return(db: Session, user: User, return_id: int) -> PosReturn:
    r = db.scalar(select(PosReturn).where(PosReturn.id == return_id, PosReturn.org_id == user.org_id))
    allowed = accessible_location_ids(db, user)
    if r is None or (allowed is not None and r.location_id not in allowed):
        raise TransferError(404, "Return not found")
    return r


def _own_open_session(db: Session, user: User, session_id: int) -> PosSession:
    """Register ownership: only the cashier who opened the session bills on it, and only while it is open."""
    s = get_session(db, user, session_id, lock=True)
    if s.cashier_id != user.id:
        raise TransferError(403, "This register session belongs to another cashier")
    if s.status != S.OPEN:
        raise TransferError(409, "This register session is closed; open a new one")
    return s


def _event(db: Session, location_id: int, event: str, user: User, *, register_id=None, session_id=None, sale_id=None,
           return_id=None, **details) -> None:
    db.add(PosEvent(org_id=user.org_id, location_id=location_id, register_id=register_id,
                    session_id=session_id, sale_id=sale_id, return_id=return_id, event=event, actor_user_id=user.id,
                    details=json.loads(json.dumps(details, default=str))))
    audit.record(db, user, user.org_id, f"pos.{event}", "pos_sale" if sale_id else "pos_return" if return_id else "pos_session" if session_id
                 else "pos_register", sale_id or return_id or session_id or register_id or location_id, location_id=location_id,
                 data=json.loads(json.dumps(details, default=str)))


# --- settings and registers -------------------------------------------------------------------------------------------

def settings_for(db: Session, org_id: int, location_id: int) -> PosSettings | None:
    return db.scalar(select(PosSettings).where(PosSettings.org_id == org_id, PosSettings.location_id == location_id))


def active_settings(db: Session, org_id: int, location_id: int) -> PosSettings:
    s = settings_for(db, org_id, location_id)
    if s is None or not s.enabled:
        raise TransferError(422, "Store POS is not enabled for this branch (Store POS > Branch settings)")
    return s


def upsert_settings(db: Session, user: User, location_id: int, values: dict) -> PosSettings:
    _need(user, Perm.POS_MANAGE)
    loc = scoped_branch(db, user, location_id)
    s = db.scalar(select(PosSettings).where(PosSettings.location_id == loc.id).with_for_update())
    if s is None:
        s = PosSettings(org_id=user.org_id, location_id=loc.id, updated_by=user.id, **values)
        db.add(s)
    else:
        for k, v in values.items():
            setattr(s, k, v)
        s.updated_by = user.id
    db.flush()
    _event(db, loc.id, "settings_updated", user, **values)
    return s


def create_register(db: Session, user: User, location_id: int, code: str, name: str) -> PosRegister:
    _need(user, Perm.POS_MANAGE)
    loc = scoped_branch(db, user, location_id)
    reg = PosRegister(org_id=user.org_id, location_id=loc.id, code=code.strip().upper(), name=name.strip(), created_by=user.id)
    db.add(reg)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, f"Register code {code.strip().upper()} is already used")
    _event(db, loc.id, "register_created", user, register_id=reg.id, code=reg.code, name=reg.name)
    return reg


def update_register(db: Session, user: User, register_id: int, name: str | None, is_active: bool | None) -> PosRegister:
    _need(user, Perm.POS_MANAGE)
    reg = get_register(db, user, register_id, lock=True)
    if is_active is False and _open_session_for_register(db, reg.id) is not None:
        raise TransferError(409, "Close the open session on this register first")
    if name is not None:
        reg.name = name.strip()
    if is_active is not None:
        reg.is_active = is_active
    _event(db, reg.location_id, "register_updated", user, register_id=reg.id, name=name, is_active=is_active)
    return reg


def _open_session_for_register(db: Session, register_id: int) -> PosSession | None:
    return db.scalar(select(PosSession).where(PosSession.register_id == register_id, PosSession.status == S.OPEN))


# --- sessions ---------------------------------------------------------------------------------------------------------

def open_session(db: Session, user: User, register_id: int, opening_float: Decimal, key: str | None) -> PosSession:
    _need(user, Perm.POS_SELL)
    reg = get_register(db, user, register_id, lock=True)       # serializes openings on this register
    if key:
        prior = db.scalar(select(PosSession).where(PosSession.cashier_id == user.id, PosSession.idempotency_key == key))
        if prior is not None:
            return prior
    if not reg.is_active:
        raise TransferError(409, "This register is deactivated")
    st = active_settings(db, user.org_id, reg.location_id)
    if (other := _open_session_for_register(db, reg.id)) is not None:
        who = db.get(User, other.cashier_id)
        raise TransferError(409, f"Register {reg.code} is in use by {who.full_name if who else 'another cashier'}; they must close it first")
    if db.scalar(select(PosSession.id).where(PosSession.cashier_id == user.id, PosSession.status == S.OPEN)) is not None:
        raise TransferError(409, "You already have an open register session; close it before opening another")
    s = PosSession(org_id=user.org_id, location_id=reg.location_id, register_id=reg.id, cashier_id=user.id, status=S.OPEN,
                   currency=st.currency, opening_float=money(opening_float), idempotency_key=key)
    db.add(s)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "This register or cashier already has an open session")
    _event(db, reg.location_id, "session_opened", user, register_id=reg.id, session_id=s.id, opening_float=s.opening_float)
    return s


def current_session(db: Session, user: User) -> PosSession | None:
    return db.scalar(select(PosSession).where(PosSession.cashier_id == user.id, PosSession.status == S.OPEN))


def session_totals(db: Session, s: PosSession) -> dict:
    pays = db.execute(select(PosPayment.direction, PosPayment.method, PosPayment.status, func.sum(PosPayment.amount), func.count())
                      .where(PosPayment.session_id == s.id).group_by(PosPayment.direction, PosPayment.method, PosPayment.status)).all()
    by_method: dict[str, dict] = {m.value: {"in": ZERO, "out": ZERO, "unverified": ZERO} for m in TenderMethod}
    for direction, method, status, amount, _n in pays:
        by_method[method.value][direction] += Decimal(amount)
        if status == TenderStatus.UNVERIFIED:
            by_method[method.value]["unverified"] += Decimal(amount) if direction == "in" else -Decimal(amount)
    cash = dict(db.execute(select(PosCashMovement.kind, func.sum(PosCashMovement.amount)).where(PosCashMovement.session_id == s.id)
                           .group_by(PosCashMovement.kind)).all())
    paid_in, paid_out = Decimal(cash.get("paid_in") or 0), Decimal(cash.get("paid_out") or 0)
    sales = db.execute(select(func.count(), func.coalesce(func.sum(PosSale.grand_total), 0), func.coalesce(func.sum(PosSale.discount_total), 0),
                              func.coalesce(func.sum(PosSale.tax_total), 0)).where(PosSale.session_id == s.id)).one()
    rets = db.execute(select(func.count(), func.coalesce(func.sum(PosReturn.refund_total), 0)).where(PosReturn.session_id == s.id)).one()
    expected = money(Decimal(s.opening_float) + by_method["cash"]["in"] - by_method["cash"]["out"] + paid_in - paid_out)
    return {"sales_count": sales[0], "sales_total": money(Decimal(sales[1])), "discount_total": money(Decimal(sales[2])),
            "tax_total": money(Decimal(sales[3])), "returns_count": rets[0], "refunds_total": money(Decimal(rets[1])),
            "by_method": {k: {kk: money(vv) for kk, vv in v.items()} for k, v in by_method.items()},
            "paid_in": money(paid_in), "paid_out": money(paid_out), "opening_float": money(Decimal(s.opening_float)), "expected_cash": expected}


def close_session(db: Session, user: User, session_id: int, counted: Decimal, note: str | None) -> PosSession:
    """Blind count: the cashier enters the counted drawer; expected cash and the variance are computed here, under the
    session lock, so no sale or refund can land between the computation and the close."""
    _need(user, Perm.POS_SELL)
    s = get_session(db, user, session_id, lock=True)
    if s.cashier_id != user.id and not has_permission(user.role, Perm.POS_SUPERVISE):
        raise TransferError(403, "Only the session's cashier or a supervisor can close it")
    counted = money(counted)
    if s.status != S.OPEN:
        if s.counted_cash == counted:
            return s                                             # retried close
        raise TransferError(409, "This session is already closed")
    st = settings_for(db, s.org_id, s.location_id)
    t = session_totals(db, s)
    s.expected_cash, s.counted_cash = t["expected_cash"], counted
    s.variance = money(counted - t["expected_cash"])
    s.closed_at, s.closed_by, s.close_note, s.version = utcnow(), user.id, note, s.version + 1
    tol = Decimal(st.cash_variance_tolerance) if st else ZERO
    s.status = S.RECONCILED if abs(s.variance) <= tol else S.CLOSED
    _event(db, s.location_id, "session_closed", user, register_id=s.register_id, session_id=s.id, counted=counted,
           expected=s.expected_cash, variance=s.variance, within_tolerance=s.status == S.RECONCILED, note=note)
    return s


def review_session(db: Session, user: User, session_id: int, note: str) -> PosSession:
    _need(user, Perm.POS_SUPERVISE)
    s = get_session(db, user, session_id, lock=True)
    if s.status == S.RECONCILED:
        return s
    if s.status != S.CLOSED:
        raise TransferError(409, "Close the session before reviewing its variance")
    if s.cashier_id == user.id:
        raise TransferError(403, "A different supervisor must review a variance on your own session")
    s.status, s.reviewed_by, s.reviewed_at, s.review_note, s.version = S.RECONCILED, user.id, utcnow(), note, s.version + 1
    _event(db, s.location_id, "session_reviewed", user, register_id=s.register_id, session_id=s.id, variance=s.variance, note=note)
    return s


def cash_movement(db: Session, user: User, session_id: int, kind: str, amount: Decimal, reason: str, approval_code: str | None) -> PosCashMovement:
    s = _own_open_session(db, user, session_id)
    amount = money(amount)
    approver = None
    if kind == "paid_out":
        if amount > session_totals(db, s)["expected_cash"]:
            raise TransferError(409, "The drawer does not hold that much cash")
        if has_permission(user.role, Perm.POS_SUPERVISE):
            approver = user.id
        else:
            ap = _use_approval(db, user, s, ApprovalKind.PAID_OUT, approval_code, need_amount=amount)
            approver = ap.approved_by
    m = PosCashMovement(org_id=s.org_id, session_id=s.id, kind=kind, amount=amount, reason=reason, created_by=user.id, approved_by=approver)
    db.add(m)
    db.flush()
    _event(db, s.location_id, f"cash_{kind}", user, register_id=s.register_id, session_id=s.id, amount=amount, reason=reason, approved_by=approver)
    return m


# --- supervisor approvals ---------------------------------------------------------------------------------------------

def _code_hash(session_id: int, code: str) -> str:
    return hashlib.sha256(f"pos-approval:{session_id}:{code.strip().upper()}".encode()).hexdigest()


def create_approval(db: Session, user: User, session_id: int, kind: ApprovalKind, max_discount_pct: Decimal | None,
                    max_amount: Decimal | None, reason: str) -> tuple[PosApproval, str]:
    _need(user, Perm.POS_SUPERVISE)
    s = get_session(db, user, session_id, lock=True)
    if s.status != S.OPEN:
        raise TransferError(409, "Approvals are given for an open register session")
    if kind == ApprovalKind.DISCOUNT and max_discount_pct is None:
        raise TransferError(422, "Set the highest discount percentage you approve")
    if kind in (ApprovalKind.RETURN, ApprovalKind.PAID_OUT) and max_amount is None:
        raise TransferError(422, "Set the highest amount you approve")
    code = secrets.token_hex(4).upper()
    ap = PosApproval(org_id=s.org_id, location_id=s.location_id, session_id=s.id, kind=kind, max_discount_pct=max_discount_pct,
                     max_amount=money(max_amount) if max_amount is not None else None, reason=reason, code_hash=_code_hash(s.id, code),
                     approved_by=user.id, expires_at=utcnow() + timedelta(minutes=APPROVAL_MINUTES))
    db.add(ap)
    db.flush()
    _event(db, s.location_id, "approval_issued", user, register_id=s.register_id, session_id=s.id, approval_id=ap.id, kind=kind.value,
           max_discount_pct=max_discount_pct, max_amount=ap.max_amount, reason=reason)
    return ap, code


def _use_approval(db: Session, user: User, s: PosSession, kind: ApprovalKind, code: str | None, *, need_pct: Decimal | None = None,
                  need_amount: Decimal | None = None) -> PosApproval:
    label = {"discount": "This discount", "return": "This return", "paid_out": "This paid-out"}[kind.value]
    if not code:
        raise TransferError(403, {"message": f"{label} needs a supervisor approval code", "approval_required": kind.value})
    if not limiter.hit(f"pos_approval|{s.id}", 10, 300):
        raise TransferError(429, "Too many approval code attempts; ask the supervisor for a new code in a few minutes")
    ap = db.scalar(select(PosApproval).where(PosApproval.session_id == s.id, PosApproval.code_hash == _code_hash(s.id, code),
                                             PosApproval.kind == kind).with_for_update())
    if ap is None or ap.used_at is not None or ap.expires_at < utcnow():
        raise TransferError(403, {"message": "The approval code is wrong, used or expired", "approval_required": kind.value})
    if need_pct is not None and Decimal(ap.max_discount_pct or 0) < need_pct:
        raise TransferError(403, {"message": f"The approval covers up to {ap.max_discount_pct}% only", "approval_required": kind.value})
    if need_amount is not None and Decimal(ap.max_amount or 0) < need_amount:
        raise TransferError(403, {"message": f"The approval covers up to {ap.max_amount} only", "approval_required": kind.value})
    ap.used_at, ap.used_by = utcnow(), user.id
    return ap


# --- product lookup and customers --------------------------------------------------------------------------------------

def _sellable_stmt(org_id: int):
    """In-store sellable: active SKU of an active product with a price. Hidden-from-shop products are still sold in store."""
    return select(Sku, Product).join(Product, Product.id == Sku.product_id).where(
        Sku.org_id == org_id, Sku.is_active, Sku.price > 0, Product.status == ProductStatus.ACTIVE)


def lookup(db: Session, user: User, location_id: int, q: str, limit: int = 20) -> list[dict]:
    """Barcode / SKU code first (exact), then name search. Scanner input is an exact barcode followed by Enter."""
    q = q.strip()
    if not q:
        return []
    exact = db.execute(_sellable_stmt(user.org_id).where(or_(Sku.barcode == q, func.upper(Sku.code) == q.upper()))).all()
    rows = exact or db.execute(_sellable_stmt(user.org_id).where(or_(Product.name.ilike(f"%{q}%"), Sku.code.ilike(f"%{q}%")))
                               .order_by(Product.name, Sku.code).limit(limit)).all()
    avail = availability(db, location_id, [sku.id for sku, _ in rows])
    return [{"sku_id": sku.id, "sku_code": sku.code, "barcode": sku.barcode, "product_name": p.name, "attributes": sku.attributes or {},
             "unit_price": money(Decimal(sku.price)), "tax_rate_pct": Decimal(p.tax_rate_pct), "available": int(avail.get(sku.id, 0)),
             "exact": bool(exact)} for sku, p in rows]


def _mask(v: str | None, keep: int = 4) -> str | None:
    if not v:
        return None
    return ("•" * max(len(v) - keep, 0)) + v[-keep:]


def find_customers(db: Session, user: User, q: str) -> list[dict]:
    """Registered-customer selection at the till: exact phone or e-mail only (no browsing of customer data)."""
    _need(user, Perm.POS_SELL)
    q = q.strip()
    if len(q) < 6:
        return []
    rows = db.scalars(select(Customer).where(Customer.org_id == user.org_id, Customer.status == CustomerStatus.ACTIVE,
                                             or_(func.lower(Customer.email) == q.lower(), Customer.phone == q)).limit(5))
    return [{"id": c.id, "full_name": c.full_name, "email_masked": (c.email[:2] + "•••" + c.email[c.email.index("@"):]) if "@" in c.email else None,
             "phone_masked": _mask(c.phone)} for c in rows]


# --- pricing ----------------------------------------------------------------------------------------------------------

def line_math(catalog_price: Decimal, unit_price: Decimal, qty: int, rate_pct: Decimal, incl: bool, extra_discount: Decimal) -> dict:
    """One line, Decimal half-up to 0.01 (same rules as online checkout). The discount and any price override reduce the
    taxable amount; line_discount is everything below catalog price x quantity."""
    rate = Decimal(rate_pct) / 100
    gross_catalog = money(Decimal(catalog_price) * qty)
    net = money(Decimal(unit_price) * qty) - extra_discount
    if net < 0:
        raise TransferError(422, "A discount cannot exceed the line amount")
    if incl:
        tax, total = money(net - net / (1 + rate)), net
    else:
        tax = money(net * rate)
        total = net + tax
    return {"line_subtotal": gross_catalog, "line_discount": money(gross_catalog - net), "line_tax": tax, "line_total": money(total)}


def price(db: Session, org_id: int, location_id: int, st: PosSettings, lines_in: list[dict], held: dict[int, int] | None = None) -> dict:
    """Authoritative pricing of a basket. Client prices are never trusted; overrides only lower the price."""
    if not lines_in:
        raise TransferError(422, "Add at least one item")
    ids = [ln["sku_id"] for ln in lines_in]
    if len(set(ids)) != len(ids):
        raise TransferError(422, "List each item once (change the quantity instead)")
    found = {sku.id: (sku, p) for sku, p in db.execute(_sellable_stmt(org_id).where(Sku.id.in_(ids))).all()}
    avail = availability(db, location_id, ids)
    lines, issues, max_pct = [], [], ZERO
    for ln in lines_in:
        qty = ln["quantity"]
        if ln["sku_id"] not in found:
            issues.append({"sku_id": ln["sku_id"], "problem": "not_sellable"})
            continue
        sku, prod = found[ln["sku_id"]]
        catalog = money(Decimal(sku.price))
        unit = money(Decimal(ln["override_unit_price"])) if ln.get("override_unit_price") is not None else catalog
        if unit > catalog:
            raise TransferError(422, f"{sku.code}: a price override can only lower the price")
        if unit <= 0:
            raise TransferError(422, f"{sku.code}: the price must be above zero")
        gross = money(unit * qty)
        if ln.get("discount_pct") is not None and ln.get("discount_amount") is not None:
            raise TransferError(422, f"{sku.code}: give a discount percentage or an amount, not both")
        extra = money(gross * Decimal(ln["discount_pct"]) / 100) if ln.get("discount_pct") is not None else money(Decimal(ln.get("discount_amount") or 0))
        if extra > gross:
            raise TransferError(422, f"{sku.code}: the discount exceeds the line amount")
        m = line_math(catalog, unit, qty, Decimal(prod.tax_rate_pct), st.prices_include_tax, extra)
        pct = (m["line_discount"] * 100 / m["line_subtotal"]).quantize(Decimal("0.01")) if m["line_subtotal"] else ZERO
        if m["line_discount"] > 0 and not (ln.get("discount_reason") or "").strip():
            raise TransferError(422, f"{sku.code}: give a reason for the discount or price override")
        max_pct = max(max_pct, pct)
        available = int(avail.get(sku.id, 0)) + (held or {}).get(sku.id, 0)   # units reserved for the customer being served
        if available < qty:
            issues.append({"sku_id": sku.id, "sku_code": sku.code, "problem": "insufficient_stock", "available": available})
        lines.append({"sku_id": sku.id, "sku_code": sku.code, "barcode": sku.barcode, "product_name": prod.name, "quantity": qty,
                      "catalog_unit_price": catalog, "unit_price": unit, "tax_rate_pct": Decimal(prod.tax_rate_pct), **m,
                      "discount_pct": pct, "discount_reason": (ln.get("discount_reason") or "").strip() or None, "available": available})
    t = {k: money(sum((ln[f"line_{k2}"] for ln in lines), ZERO)) for k, k2 in
         (("subtotal", "subtotal"), ("discount_total", "discount"), ("tax_total", "tax"), ("grand_total", "total"))}
    return {"lines": lines, **t, "currency": st.currency, "prices_include_tax": st.prices_include_tax, "issues": issues,
            "max_discount_pct": max_pct, "cashier_discount_limit_pct": Decimal(st.max_cashier_discount_pct),
            "approval_required": max_pct > Decimal(st.max_cashier_discount_pct)}


def quote(db: Session, user: User, session_id: int, lines_in: list[dict], reservation_reference: str | None = None) -> dict:
    _need(user, Perm.POS_SELL)
    s = get_session(db, user, session_id)
    if s.cashier_id != user.id or s.status != S.OPEN:
        raise TransferError(409, "Open your own register session to bill")
    held = {}
    if reservation_reference:
        from app.services.mobile_retail import reservation_for_pickup
        held = {ln.sku_id: ln.quantity for ln in reservation_for_pickup(db, user, s.location_id, reservation_reference).lines}
    q = price(db, user.org_id, s.location_id, active_settings(db, user.org_id, s.location_id), lines_in, held)
    q["approval_required"] = q["approval_required"] and not has_permission(user.role, Perm.POS_SUPERVISE)
    return q


# --- sales ------------------------------------------------------------------------------------------------------------

def _tenders(tenders: list[dict], total: Decimal) -> list[dict]:
    """Validates split tender: amounts add up to the total exactly; cash may be over-tendered (change); UPI / card need
    the terminal / UPI reference and are recorded unverified."""
    if total == 0 and not tenders:
        return []
    if not tenders:
        raise TransferError(422, "Record how the customer paid")
    if sum(1 for t in tenders if t["method"] == TenderMethod.CASH) > 1:
        raise TransferError(422, "Record cash once (enter the total cash handed over)")
    out, applied = [], ZERO
    for t in tenders:
        amount = money(Decimal(t["amount"]))
        if amount <= 0:
            raise TransferError(422, "Each payment must be above zero")
        applied += amount
        if t["method"] == TenderMethod.CASH:
            tendered = money(Decimal(t["tendered"])) if t.get("tendered") is not None else amount
            if tendered < amount:
                raise TransferError(422, "Cash handed over is less than the cash amount")
            out.append({"method": TenderMethod.CASH, "amount": amount, "tendered": tendered, "change": money(tendered - amount),
                        "reference": None, "status": TenderStatus.RECEIVED})
        else:
            ref = (t.get("reference") or "").strip()
            if len(ref) < 4:
                raise TransferError(422, f"Enter the {'UPI transaction' if t['method'] == TenderMethod.UPI else 'card approval'} reference shown on the terminal")
            if t.get("tendered") is not None:
                raise TransferError(422, "Only cash can be over-tendered")
            out.append({"method": t["method"], "amount": amount, "tendered": None, "change": None, "reference": ref, "status": TenderStatus.UNVERIFIED})
    if applied != total:
        raise TransferError(422, f"Payments add up to {applied}, the total is {total}")
    return out


def _customer(db: Session, user: User, customer_id: int | None) -> Customer | None:
    if customer_id is None:
        return None
    c = db.scalar(select(Customer).where(Customer.id == customer_id, Customer.org_id == user.org_id, Customer.status == CustomerStatus.ACTIVE))
    if c is None:
        raise TransferError(404, "Customer not found")
    return c


def _number(db: Session, loc: Location, series: str, suffix: str, ts: datetime) -> str:
    from app.services.invoices import next_number
    return next_number(db, loc.org_id, f"{series}{loc.id}", f"{loc.code}{suffix}", ts)


def create_sale(db: Session, user: User, body: dict, key: str) -> tuple[PosSale, bool]:
    _need(user, Perm.POS_SELL)
    s = _own_open_session(db, user, body["session_id"])          # session row lock: one sale at a time per register
    h = _hash(body)
    prior = db.scalar(select(PosSale).where(PosSale.org_id == user.org_id, PosSale.idempotency_key == key))
    if prior is not None:
        if prior.request_hash != h:
            raise TransferError(409, "This Idempotency-Key was already used for a different sale")
        return prior, True
    reg = db.get(PosRegister, s.register_id)
    if not reg.is_active:
        raise TransferError(409, "This register is deactivated")
    st = active_settings(db, user.org_id, s.location_id)
    from app.services import mobile_retail
    reservation = None
    if body.get("reservation_reference"):     # pickup of a customer's reservation at a mobile store's stop
        reservation = mobile_retail.reservation_for_pickup(db, user, s.location_id, body["reservation_reference"])
    held = {ln.sku_id: ln.quantity for ln in reservation.lines} if reservation else {}
    q = price(db, user.org_id, s.location_id, st, body["lines"], held)
    store = mobile_retail.check_expiry_for_sale(db, s.location_id, [(ln["sku_id"], ln["quantity"]) for ln in q["lines"]])
    if q["issues"]:
        raise TransferError(409, {"message": "Some items cannot be sold", "issues": q["issues"]})
    if body.get("expected_grand_total") is not None and money(Decimal(body["expected_grand_total"])) != q["grand_total"]:
        raise TransferError(409, {"message": "Prices changed since the basket was priced; review the new total",
                                  "grand_total": str(q["grand_total"])})
    approval, approver = None, None
    if q["max_discount_pct"] > 0:
        if q["max_discount_pct"] > Decimal(st.max_cashier_discount_pct) and not has_permission(user.role, Perm.POS_SUPERVISE):
            approval = _use_approval(db, user, s, ApprovalKind.DISCOUNT, body.get("approval_code"), need_pct=q["max_discount_pct"])
            approver = approval.approved_by
        else:
            approver = user.id
    tenders = _tenders(body.get("tenders") or [], q["grand_total"])
    c = _customer(db, user, body.get("customer_id"))
    if reservation is not None:
        if c is not None and c.id != reservation.customer_id:
            raise TransferError(409, "This reservation belongs to another customer")
        c = db.get(Customer, reservation.customer_id)       # the receipt goes to the customer who reserved
    now = utcnow()
    sale = PosSale(org_id=user.org_id, location_id=s.location_id, register_id=s.register_id, session_id=s.id, cashier_id=user.id,
                   number=f"pending-{uuid.uuid4()}", source=SaleSource.ONLINE, status=SaleStatus.COMPLETED, customer_id=c.id if c else None,
                   guest_name=None if c else (body.get("guest_name") or None), guest_phone=None if c else (body.get("guest_phone") or None),
                   subtotal=q["subtotal"], discount_total=q["discount_total"], tax_total=q["tax_total"], grand_total=q["grand_total"],
                   change_given=sum((t["change"] or ZERO for t in tenders), ZERO), currency=st.currency, prices_include_tax=st.prices_include_tax,
                   approval_id=approval.id if approval else None, discount_approved_by=approver, idempotency_key=key, request_hash=h,
                   sold_at=now, lines=[PosSaleLine(**{k: ln[k] for k in ("sku_id", "sku_code", "barcode", "product_name", "quantity",
                                                                         "catalog_unit_price", "unit_price", "tax_rate_pct", "line_subtotal",
                                                                         "line_discount", "line_tax", "line_total", "discount_reason")})
                                       for ln in q["lines"]])
    db.add(sale)
    db.flush()
    lock_balances(db, user.org_id, {(s.location_id, ln.sku_id) for ln in sale.lines})
    for ln in sorted(sale.lines, key=lambda x: x.sku_id):
        try:
            apply_movement(db, user, MovementRequest(location_id=s.location_id, sku_id=ln.sku_id, type=MovementType.POS_SALE,
                                                     on_hand_delta=-ln.quantity, reserved_delta=-min(ln.quantity, held.get(ln.sku_id, 0)),
                                                     reference_type=REF_SALE, reference_id=str(sale.id)),
                           f"possale:{sale.id}:line:{ln.id}")
        except InventoryError as e:
            raise TransferError(409, {"message": f"{ln.sku_code}: not enough stock at this branch ({e}); nothing was billed"})
        if store is not None:
            mobile_retail.consume_lots(db, store, ln.sku_id, ln.quantity)
    for t in tenders:
        db.add(PosPayment(org_id=user.org_id, location_id=s.location_id, session_id=s.id, sale_id=sale.id, direction="in", created_by=user.id, **t))
    if approval:
        approval.used_for = f"sale:{sale.id}"
    sale.number = _number(db, db.get(Location, s.location_id), "POS", "", now)
    db.flush()
    if reservation is not None:
        mobile_retail.finish_pickup(db, user, reservation, sale, {ln.sku_id: ln.quantity for ln in sale.lines})
    if sale.customer_id:
        from app.services.customer_notifications import notify
        notify(db, sale.org_id, sale.customer_id, "store_receipt", "Your receipt", f"Receipt {sale.number}: {sale.currency} {sale.grand_total}",
               {"sale_id": sale.id}, f"receipt:{sale.id}")
    _event(db, s.location_id, "sale", user, register_id=s.register_id, session_id=s.id, sale_id=sale.id, number=sale.number,
           grand_total=sale.grand_total, discount_total=sale.discount_total, tenders=[{"method": t["method"].value, "amount": t["amount"]} for t in tenders],
           discount_approved_by=approver, approval_id=approval.id if approval else None, customer_id=sale.customer_id)
    return sale, False


def reprint(db: Session, user: User, sale_id: int) -> PosSale:
    _need(user, Perm.POS_SELL)
    sale = get_sale(db, user, sale_id, lock=True)
    sale.reprint_count += 1
    _event(db, sale.location_id, "receipt_reprinted", user, register_id=sale.register_id, session_id=sale.session_id, sale_id=sale.id,
           number=sale.number, copy=sale.reprint_count)
    return sale


def sale_payments(db: Session, sale_id: int) -> list[PosPayment]:
    return list(db.scalars(select(PosPayment).where(PosPayment.sale_id == sale_id).order_by(PosPayment.id)))


def receipt(db: Session, sale: PosSale) -> dict:
    """Receipt data rebuilt from the immutable sale record (first print and every reprint)."""
    loc = db.get(Location, sale.location_id)
    reg = db.get(PosRegister, sale.register_id)
    cashier = db.get(User, sale.cashier_id)
    profile = db.scalar(select(BillingProfile).where(BillingProfile.org_id == sale.org_id))
    st = settings_for(db, sale.org_id, sale.location_id)
    c = db.get(Customer, sale.customer_id) if sale.customer_id else None
    breakdown: dict[str, dict] = {}
    for ln in sale.lines:
        b = breakdown.setdefault(str(ln.tax_rate_pct), {"rate_pct": str(ln.tax_rate_pct), "taxable": ZERO, "tax": ZERO})
        b["taxable"] += Decimal(ln.line_total) - Decimal(ln.line_tax)
        b["tax"] += Decimal(ln.line_tax)
    return {"number": sale.number, "sold_at": sale.sold_at, "source": sale.source.value, "copy_number": sale.reprint_count,
            "seller": {"legal_name": profile.legal_name, "address": profile.address, "gstin": profile.gstin} if profile else None,
            "branch": {"code": loc.code, "name": loc.name, "address": loc.address, "city": loc.city},
            "register_code": reg.code, "cashier": cashier.full_name if cashier else None,
            "customer": c.full_name if c else sale.guest_name, "header": st.receipt_header if st else None, "footer": st.receipt_footer if st else None,
            "currency": sale.currency, "prices_include_tax": sale.prices_include_tax,
            "lines": [{"sku_code": ln.sku_code, "product_name": ln.product_name, "quantity": ln.quantity, "unit_price": ln.unit_price,
                       "catalog_unit_price": ln.catalog_unit_price, "line_discount": ln.line_discount, "tax_rate_pct": ln.tax_rate_pct,
                       "line_tax": ln.line_tax, "line_total": ln.line_total, "returned_quantity": ln.returned_quantity} for ln in sale.lines],
            "subtotal": sale.subtotal, "discount_total": sale.discount_total, "tax_total": sale.tax_total, "grand_total": sale.grand_total,
            "tax_breakdown": [{**b, "taxable": money(b["taxable"]), "tax": money(b["tax"])} for b in breakdown.values()],
            "tenders": [{"method": p.method.value, "amount": p.amount, "tendered": p.tendered, "change": p.change, "reference": p.reference,
                         "verified": p.status != TenderStatus.UNVERIFIED} for p in sale_payments(db, sale.id)],
            "change_given": sale.change_given}


# --- store returns ----------------------------------------------------------------------------------------------------

def returnable(db: Session, sale: PosSale) -> list[dict]:
    from app.services.aftersales import policy_for
    now = utcnow()
    out = []
    for ln in sale.lines:
        cat = db.scalar(select(Product.category_id).join(Sku, Sku.product_id == Product.id).where(Sku.id == ln.sku_id))
        pol = policy_for(db, sale.org_id, cat)
        left = ln.quantity - ln.returned_quantity
        reason, deadline = None, None
        if pol is None or not pol.returnable:
            reason = "This item cannot be returned (no return policy for its category)"
        else:
            deadline = sale.sold_at + timedelta(days=pol.window_days)
            if now > deadline:
                reason = f"The {pol.window_days}-day return window has closed"
            elif left <= 0:
                reason = "Already returned"
        out.append({"sale_line_id": ln.id, "sku_id": ln.sku_id, "sku_code": ln.sku_code, "product_name": ln.product_name,
                    "quantity": ln.quantity, "returned_quantity": ln.returned_quantity, "returnable_quantity": left if reason is None else 0,
                    "eligible": reason is None, "reason": reason, "deadline": deadline, "unit_refund": money(Decimal(ln.line_total) / ln.quantity)})
    return out


def lookup_sale(db: Session, user: User, number: str) -> PosSale:
    _need(user, Perm.POS_SELL)
    stmt = select(PosSale).where(PosSale.org_id == user.org_id, PosSale.number == number.strip())
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(PosSale.location_id.in_(allowed))
    sale = db.scalar(stmt)
    if sale is None:
        raise TransferError(404, "No sale with this receipt number at your branches")
    return sale


def _paid_by_method(db: Session, sale_id: int) -> dict[TenderMethod, Decimal]:
    paid = {m: ZERO for m in TenderMethod}
    for p in db.scalars(select(PosPayment).where(PosPayment.sale_id == sale_id)):
        paid[p.method] += Decimal(p.amount)
    refunded = db.execute(select(PosPayment.method, func.sum(PosPayment.amount)).join(PosReturn, PosReturn.id == PosPayment.return_id)
                          .where(PosReturn.sale_id == sale_id).group_by(PosPayment.method)).all()
    for m, amt in refunded:
        paid[m] -= Decimal(amt)
    return paid


def create_return(db: Session, user: User, body: dict, key: str) -> tuple[PosReturn, bool]:
    """Receipt-based return at the sale's branch. Locks the session, then the sale (so concurrent returns of the same
    receipt serialize and can never refund a unit twice), restocks sellable units once, refunds by the original tenders."""
    from app.services.aftersales import _line_refund
    _need(user, Perm.POS_SELL)
    s = _own_open_session(db, user, body["session_id"])
    sale = get_sale(db, user, body["sale_id"], lock=True)
    h = _hash(body)
    prior = db.scalar(select(PosReturn).where(PosReturn.org_id == user.org_id, PosReturn.idempotency_key == key))
    if prior is not None:
        if prior.request_hash != h:
            raise TransferError(409, "This Idempotency-Key was already used for a different return")
        return prior, True
    if sale.location_id != s.location_id:
        raise TransferError(409, "Returns are accepted at the branch where the item was bought")
    if body["reason"] not in RETURN_REASONS:
        raise TransferError(422, "Unknown return reason")
    elig = {e["sale_line_id"]: e for e in returnable(db, sale)}
    by_line = {ln.id: ln for ln in sale.lines}
    seen, ret_lines, total = set(), [], ZERO
    for item in body["lines"]:
        lid, qty, cond = item["sale_line_id"], item["quantity"], item["condition"]
        if lid in seen or lid not in by_line:
            raise TransferError(422, "Each returned line must be a line of this receipt, listed once")
        seen.add(lid)
        e = elig[lid]
        if not e["eligible"]:
            raise TransferError(409, f"{e['sku_code']}: {e['reason']}")
        if not 1 <= qty <= e["returnable_quantity"]:
            raise TransferError(409, f"{e['sku_code']}: at most {e['returnable_quantity']} can be returned")
        ln = by_line[lid]
        unit_minor = int(Decimal(ln.line_total) * 100) // ln.quantity
        refund = (Decimal(_line_refund(ln, unit_minor, qty, ln.returned_quantity)) / 100).quantize(Decimal("0.01"))
        total += refund
        ret_lines.append((ln, qty, cond, refund))
    if not ret_lines:
        raise TransferError(422, "Choose at least one item to return")
    total = money(total)
    # refund split: never more per method than the sale took by that method (minus earlier refunds)
    left = _paid_by_method(db, sale.id)
    refunds, applied = [], ZERO
    for r in body.get("refunds") or []:
        amt = money(Decimal(r["amount"]))
        if amt <= 0:
            raise TransferError(422, "Each refund must be above zero")
        if amt > left[r["method"]]:
            raise TransferError(409, f"At most {left[r['method']]} can be refunded by {r['method'].value} for this receipt")
        left[r["method"]] -= amt
        ref = (r.get("reference") or "").strip()
        if r["method"] != TenderMethod.CASH and len(ref) < 4:
            raise TransferError(422, "Enter the reversal / refund reference from the card terminal or UPI app")
        refunds.append({"method": r["method"], "amount": amt, "reference": ref or None,
                        "status": TenderStatus.RECEIVED if r["method"] == TenderMethod.CASH else TenderStatus.UNVERIFIED})
        applied += amt
    if applied != total:
        raise TransferError(422, {"message": f"Refunds add up to {applied}, the refund due is {total}", "refund_total": str(total)})
    cash_out = sum((r["amount"] for r in refunds if r["method"] == TenderMethod.CASH), ZERO)
    if cash_out and cash_out > session_totals(db, s)["expected_cash"]:
        raise TransferError(409, "The drawer does not hold enough cash for this refund")
    approval = None
    if has_permission(user.role, Perm.POS_SUPERVISE):
        approver = user.id
    else:
        approval = _use_approval(db, user, s, ApprovalKind.RETURN, body.get("approval_code"), need_amount=total)
        approver = approval.approved_by
    now = utcnow()
    ret = PosReturn(org_id=user.org_id, location_id=s.location_id, register_id=s.register_id, session_id=s.id, sale_id=sale.id,
                    number=f"pending-{uuid.uuid4()}", reason=body["reason"], note=body.get("note"), refund_total=total, currency=sale.currency,
                    created_by=user.id, approved_by=approver, approval_id=approval.id if approval else None, idempotency_key=key,
                    request_hash=h, created_at=now,
                    lines=[PosReturnLine(sale_line_id=ln.id, sku_id=ln.sku_id, sku_code=ln.sku_code, product_name=ln.product_name,
                                         quantity=qty, condition=cond, refund_amount=refund) for ln, qty, cond, refund in ret_lines])
    db.add(ret)
    for ln, qty, _c, _r in ret_lines:
        ln.returned_quantity += qty
    db.flush()
    restock = [rl for rl in ret.lines if rl.condition == "sellable" and by_line[rl.sale_line_id].stock_deducted]
    lock_balances(db, user.org_id, {(s.location_id, rl.sku_id) for rl in restock})
    for rl in sorted(restock, key=lambda x: x.sku_id):
        apply_movement(db, user, MovementRequest(location_id=s.location_id, sku_id=rl.sku_id, type=MovementType.RETURN_RESTOCK,
                                                 on_hand_delta=rl.quantity, reference_type=REF_RETURN, reference_id=str(ret.id),
                                                 reason=f"Store return of {sale.number}"), f"posreturn:{ret.id}:line:{rl.id}")
        rl.restocked_quantity = rl.quantity
    for r in refunds:
        db.add(PosPayment(org_id=user.org_id, location_id=s.location_id, session_id=s.id, return_id=ret.id, direction="out", created_by=user.id,
                          tendered=None, change=None, **r))
    sale.status = SaleStatus.RETURNED if all(ln.returned_quantity == ln.quantity for ln in sale.lines) else SaleStatus.PARTIALLY_RETURNED
    sale.version += 1
    if approval:
        approval.used_for = f"return:{ret.id}"
    ret.number = _number(db, db.get(Location, s.location_id), "POSR", "-R", now)
    db.flush()
    _event(db, s.location_id, "return", user, register_id=s.register_id, session_id=s.id, sale_id=sale.id, return_id=ret.id,
           number=ret.number, sale_number=sale.number, refund_total=total, approved_by=approver,
           lines=[{"sku": rl.sku_code, "quantity": rl.quantity, "condition": rl.condition, "restocked": rl.restocked_quantity} for rl in ret.lines],
           refunds=[{"method": r["method"].value, "amount": r["amount"]} for r in refunds])
    return ret, False


def return_payments(db: Session, return_id: int) -> list[PosPayment]:
    return list(db.scalars(select(PosPayment).where(PosPayment.return_id == return_id).order_by(PosPayment.id)))


# --- tender reconciliation --------------------------------------------------------------------------------------------

def match_payment(db: Session, user: User, payment_id: int, statement_reference: str) -> PosPayment:
    """Finance matches a UPI / card tender (or refund) to an acquirer / bank statement line. This is the only way a
    non-cash POS payment leaves UNVERIFIED; there is no provider integration for in-store terminals."""
    _need(user, Perm.RECONCILIATION_MANAGE)
    p = db.scalar(select(PosPayment).where(PosPayment.id == payment_id, PosPayment.org_id == user.org_id).with_for_update())
    allowed = accessible_location_ids(db, user)
    if p is None or (allowed is not None and p.location_id not in allowed):
        raise TransferError(404, "Payment not found")
    if p.method == TenderMethod.CASH:
        raise TransferError(409, "Cash is reconciled by the drawer count, not a statement")
    ref = statement_reference.strip()
    if p.status == TenderStatus.MATCHED:
        if p.statement_reference == ref:
            return p
        raise TransferError(409, "Already matched to another statement line")
    p.status, p.statement_reference, p.matched_by, p.matched_at = TenderStatus.MATCHED, ref, user.id, utcnow()
    _event(db, p.location_id, "tender_matched", user, session_id=p.session_id, sale_id=p.sale_id, return_id=p.return_id,
           payment_id=p.id, method=p.method.value, amount=p.amount, statement_reference=ref)
    return p


# --- reports ----------------------------------------------------------------------------------------------------------

def summary(db: Session, user: User, location_id: int | None, start: datetime, end: datetime) -> dict:
    _need(user, Perm.POS_SUPERVISE)
    allowed = accessible_location_ids(db, user)
    if location_id is not None:
        scoped_branch(db, user, location_id)

    def scope(stmt, col):
        stmt = stmt.where(col.in_(allowed)) if allowed is not None else stmt
        return stmt.where(col == location_id) if location_id is not None else stmt

    sale_rng = (PosSale.org_id == user.org_id, PosSale.sold_at >= start, PosSale.sold_at < end)
    totals = db.execute(scope(select(func.count(), func.coalesce(func.sum(PosSale.subtotal), 0), func.coalesce(func.sum(PosSale.discount_total), 0),
                                     func.coalesce(func.sum(PosSale.tax_total), 0), func.coalesce(func.sum(PosSale.grand_total), 0))
                              .where(*sale_rng), PosSale.location_id)).one()
    rets = db.execute(scope(select(func.count(), func.coalesce(func.sum(PosReturn.refund_total), 0)).where(
        PosReturn.org_id == user.org_id, PosReturn.created_at >= start, PosReturn.created_at < end), PosReturn.location_id)).one()
    pays = db.execute(scope(select(PosPayment.method, PosPayment.direction, PosPayment.status, func.sum(PosPayment.amount)).where(
        PosPayment.org_id == user.org_id, PosPayment.created_at >= start, PosPayment.created_at < end), PosPayment.location_id)
        .group_by(PosPayment.method, PosPayment.direction, PosPayment.status)).all()
    by_register = db.execute(scope(select(PosRegister.code, func.count(PosSale.id), func.sum(PosSale.grand_total)).join(
        PosRegister, PosRegister.id == PosSale.register_id).where(*sale_rng), PosSale.location_id).group_by(PosRegister.code).order_by(PosRegister.code)).all()
    by_cashier = db.execute(scope(select(User.full_name, func.count(PosSale.id), func.sum(PosSale.grand_total), func.sum(PosSale.discount_total)).join(
        User, User.id == PosSale.cashier_id).where(*sale_rng), PosSale.location_id).group_by(User.full_name).order_by(User.full_name)).all()
    top = db.execute(scope(select(PosSaleLine.sku_code, PosSaleLine.product_name, func.sum(PosSaleLine.quantity), func.sum(PosSaleLine.line_total))
                           .join(PosSale, PosSale.id == PosSaleLine.sale_id).where(*sale_rng), PosSale.location_id)
                     .group_by(PosSaleLine.sku_code, PosSaleLine.product_name).order_by(func.sum(PosSaleLine.line_total).desc()).limit(10)).all()
    sess = db.execute(scope(select(PosSession.status, func.count(), func.coalesce(func.sum(PosSession.variance), 0)).where(
        PosSession.org_id == user.org_id, PosSession.opened_at >= start, PosSession.opened_at < end), PosSession.location_id)
        .group_by(PosSession.status)).all()
    return {"start": start, "end": end, "sales_count": totals[0], "gross": money(Decimal(totals[1])), "discounts": money(Decimal(totals[2])),
            "tax": money(Decimal(totals[3])), "net_sales": money(Decimal(totals[4])), "returns_count": rets[0], "refunds": money(Decimal(rets[1])),
            "net_after_refunds": money(Decimal(totals[4]) - Decimal(rets[1])),
            "payments": [{"method": m.value, "direction": d, "status": st.value, "amount": money(Decimal(a))} for m, d, st, a in pays],
            "by_register": [{"register": c, "sales": n, "total": money(Decimal(t or 0))} for c, n, t in by_register],
            "by_cashier": [{"cashier": c, "sales": n, "total": money(Decimal(t or 0)), "discounts": money(Decimal(dsc or 0))} for c, n, t, dsc in by_cashier],
            "top_products": [{"sku_code": c, "product_name": p, "quantity": int(q), "total": money(Decimal(t))} for c, p, q, t in top],
            "sessions": [{"status": st.value, "count": n, "variance": money(Decimal(v))} for st, n, v in sess]}


# --- offline billing --------------------------------------------------------------------------------------------------

def offline_prefix(reg: PosRegister, enrollment_id: str) -> str:
    return f"OFF-{reg.code}-{enrollment_id.replace('-', '')[:6].upper()}"


def enroll_offline(db: Session, user: User, register_id: int) -> PosRegister:
    _need(user, Perm.POS_MANAGE)
    reg = get_register(db, user, register_id, lock=True)
    st = active_settings(db, user.org_id, reg.location_id)
    if not st.offline_enabled:
        raise TransferError(422, "Offline billing is not enabled for this branch")
    if not reg.is_active:
        raise TransferError(409, "This register is deactivated")
    if reg.offline_enrollment_id is not None:
        return reg                                                    # already enrolled: revoke first to rotate
    eid = str(uuid.uuid4())
    reg.offline_enrollment_id, reg.offline_receipt_prefix = eid, offline_prefix(reg, eid)
    reg.offline_enrolled_at, reg.offline_enrolled_by, reg.offline_last_seq = utcnow(), user.id, 0
    _event(db, reg.location_id, "offline_enrolled", user, register_id=reg.id, enrollment_id=eid, prefix=reg.offline_receipt_prefix)
    return reg


def revoke_offline(db: Session, user: User, register_id: int) -> PosRegister:
    """Stops new offline billing on the register. Sales already made offline still synchronize (flagged), and held
    allocations stay until released, so nothing sold offline is ever lost."""
    _need(user, Perm.POS_MANAGE)
    reg = get_register(db, user, register_id, lock=True)
    if reg.offline_enrollment_id is None:
        return reg
    _event(db, reg.location_id, "offline_revoked", user, register_id=reg.id, enrollment_id=reg.offline_enrollment_id)
    reg.offline_enrollment_id, reg.offline_receipt_prefix = None, None
    return reg


def _issued_enrollments(db: Session, reg: PosRegister) -> set[str]:
    rows = db.scalars(select(PosEvent.details).where(PosEvent.register_id == reg.id, PosEvent.event == "offline_enrolled"))
    return {d.get("enrollment_id") for d in rows}


def allocate(db: Session, user: User, register_id: int, items: list[dict]) -> list[PosOfflineAllocation]:
    """Reserves units for an enrolled register (RESERVE): offline sales draw on these, never on stock promised elsewhere."""
    _need(user, Perm.POS_SUPERVISE)
    reg = get_register(db, user, register_id, lock=True)
    if reg.offline_enrollment_id is None:
        raise TransferError(409, "Enroll the register for offline billing first")
    ids = [i["sku_id"] for i in items]
    if len(set(ids)) != len(ids):
        raise TransferError(422, "List each item once")
    found = {sku.id for sku, _ in db.execute(_sellable_stmt(user.org_id).where(Sku.id.in_(ids))).all()}
    if missing := [i for i in ids if i not in found]:
        raise TransferError(422, f"Not sellable: {missing}")
    lock_balances(db, user.org_id, {(reg.location_id, i) for i in ids})
    out = []
    for it in sorted(items, key=lambda x: x["sku_id"]):
        a = _allocation(db, reg, it["sku_id"])
        a.seq += 1
        try:
            apply_movement(db, user, MovementRequest(location_id=reg.location_id, sku_id=a.sku_id, type=MovementType.RESERVE,
                                                     reserved_delta=it["quantity"], reference_type=REF_ALLOC, reference_id=str(reg.id),
                                                     reason="Offline billing allocation"), f"posalloc:{reg.id}:{a.sku_id}:{a.seq}")
        except InventoryError as e:
            raise TransferError(409, f"SKU {a.sku_id}: {e}")
        a.held += it["quantity"]
        a.updated_by = user.id
        out.append(a)
    _event(db, reg.location_id, "offline_allocated", user, register_id=reg.id, items=items)
    return out


def _allocation(db: Session, reg: PosRegister, sku_id: int) -> PosOfflineAllocation:
    stmt = select(PosOfflineAllocation).where(PosOfflineAllocation.register_id == reg.id, PosOfflineAllocation.sku_id == sku_id).with_for_update()
    a = db.scalar(stmt)
    if a is None:
        try:
            with db.begin_nested():
                db.add(PosOfflineAllocation(org_id=reg.org_id, location_id=reg.location_id, register_id=reg.id, sku_id=sku_id, held=0, seq=0))
        except IntegrityError:
            pass
        a = db.scalar(stmt)
    return a


def release_allocations(db: Session, user: User, register_id: int) -> int:
    _need(user, Perm.POS_SUPERVISE)
    reg = get_register(db, user, register_id, lock=True)
    rows = list(db.scalars(select(PosOfflineAllocation).where(PosOfflineAllocation.register_id == reg.id, PosOfflineAllocation.held > 0)))
    lock_balances(db, user.org_id, {(reg.location_id, a.sku_id) for a in rows})
    n = 0
    for a in sorted(rows, key=lambda x: x.sku_id):
        a = _allocation(db, reg, a.sku_id)
        a.seq += 1
        apply_movement(db, user, MovementRequest(location_id=reg.location_id, sku_id=a.sku_id, type=MovementType.RELEASE, reserved_delta=-a.held,
                                                 reference_type=REF_ALLOC, reference_id=str(reg.id), reason="Offline allocation released"),
                       f"posalloc:{reg.id}:{a.sku_id}:{a.seq}")
        n += a.held
        a.held, a.updated_by = 0, user.id
    _event(db, reg.location_id, "offline_released", user, register_id=reg.id, units=n)
    return n


def offline_pack(db: Session, user: User, register_id: int) -> dict:
    """What an enrolled register may sell offline: its allocations with price and tax snapshots, limits, numbering."""
    _need(user, Perm.POS_SELL)
    reg = get_register(db, user, register_id)
    st = active_settings(db, user.org_id, reg.location_id)
    if reg.offline_enrollment_id is None or not st.offline_enabled:
        raise TransferError(409, "This register is not enrolled for offline billing")
    s = current_session(db, user)
    if s is None or s.register_id != reg.id:
        raise TransferError(409, "Open a session on this register first")
    rows = db.execute(select(PosOfflineAllocation, Sku, Product).join(Sku, Sku.id == PosOfflineAllocation.sku_id)
                      .join(Product, Product.id == Sku.product_id).where(PosOfflineAllocation.register_id == reg.id, PosOfflineAllocation.held > 0)
                      .order_by(Product.name)).all()
    now = utcnow()
    return {"register_id": reg.id, "register_code": reg.code, "enrollment_id": reg.offline_enrollment_id, "receipt_prefix": reg.offline_receipt_prefix,
            "last_synced_seq": reg.offline_last_seq, "session_id": s.id, "currency": st.currency, "prices_include_tax": st.prices_include_tax,
            "max_sale_total": st.offline_max_sale_total, "generated_at": now, "valid_until": now + timedelta(hours=st.offline_pack_hours),
            "items": [{"sku_id": sku.id, "sku_code": sku.code, "barcode": sku.barcode, "product_name": p.name, "unit_price": money(Decimal(sku.price)),
                       "tax_rate_pct": Decimal(p.tax_rate_pct), "allocated": a.held} for a, sku, p in rows]}


def _conflict(db: Session, reg: PosRegister, kind: ConflictKind, dedup: str, *, sale_id=None, client_id=None, **details) -> None:
    exists = db.scalar(select(PosSyncConflict.id).where(PosSyncConflict.register_id == reg.id, PosSyncConflict.dedup_key == dedup))
    if exists is None:
        db.add(PosSyncConflict(org_id=reg.org_id, location_id=reg.location_id, register_id=reg.id, sale_id=sale_id, offline_client_id=client_id,
                               kind=kind, dedup_key=dedup, details=json.loads(json.dumps(details, default=str))))
        db.flush()


def sync(db: Session, user: User, register_id: int, sales: list[dict]) -> list[dict]:
    """Idempotent upload of offline sales (cash only). Each sale is applied in its own savepoint: one bad sale never
    blocks the others and never disappears (rejected payloads are kept as conflicts for a supervisor)."""
    _need(user, Perm.POS_SELL)
    reg = get_register(db, user, register_id, lock=True)            # one synchronization per register at a time
    issued = _issued_enrollments(db, reg)
    st = settings_for(db, reg.org_id, reg.location_id)
    results = []
    for raw in sorted(sales, key=lambda x: (x["enrollment_id"], x["seq"])):
        cid = raw["client_id"]
        prior = db.scalar(select(PosSale).where(PosSale.register_id == reg.id, PosSale.offline_client_id == cid))
        if prior is not None:
            results.append({"client_id": cid, "status": "duplicate", "sale_id": prior.id, "number": prior.number, "conflicts": []})
            continue
        try:
            with db.begin_nested():
                sale, conflicts = _apply_offline_sale(db, user, reg, st, issued, raw)
            results.append({"client_id": cid, "status": "recorded", "sale_id": sale.id, "number": sale.number, "conflicts": conflicts})
        except TransferError as e:
            detail = e.detail if isinstance(e.detail, str) else json.dumps(e.detail, default=str)
            _conflict(db, reg, ConflictKind.REJECTED, f"rejected:{cid}", client_id=cid, reason=detail, payload=raw)
            _event(db, reg.location_id, "offline_sale_rejected", user, register_id=reg.id, client_id=cid, reason=detail)
            results.append({"client_id": cid, "status": "rejected", "sale_id": None, "number": raw.get("number"), "conflicts": ["rejected"],
                            "reason": detail})
    _gaps(db, reg)
    return results


def _apply_offline_sale(db: Session, user: User, reg: PosRegister, st: PosSettings | None, issued: set[str], raw: dict) -> tuple[PosSale, list[str]]:
    cid, eid, seq = raw["client_id"], raw["enrollment_id"], raw["seq"]
    conflicts: list[str] = []
    if eid not in issued:
        raise TransferError(422, "Unknown offline enrollment for this register")
    if raw["number"] != f"{offline_prefix(reg, eid)}-{seq:05d}":
        raise TransferError(422, "The offline receipt number does not match the register enrollment and sequence")
    s = db.scalar(select(PosSession).where(PosSession.id == raw["session_id"], PosSession.register_id == reg.id).with_for_update())
    if s is None:
        raise TransferError(422, "The session is not a session of this register")
    tenders = raw["tenders"]
    if any(t["method"] != TenderMethod.CASH for t in tenders) or len(tenders) != 1:
        raise TransferError(422, "Offline sales are cash only (one cash payment)")
    if st is None:
        raise TransferError(422, "Store POS settings are missing for this branch")
    ids = [ln["sku_id"] for ln in raw["lines"]]
    if not ids or len(set(ids)) != len(ids):
        raise TransferError(422, "Each item must be listed once")
    skus = {sku.id: (sku, p) for sku, p in db.execute(select(Sku, Product).join(Product, Product.id == Sku.product_id)
                                                      .where(Sku.org_id == reg.org_id, Sku.id.in_(ids))).all()}
    lines = []
    for ln in raw["lines"]:
        if ln["sku_id"] not in skus:
            raise TransferError(422, f"Unknown item {ln['sku_id']}")
        sku, prod = skus[ln["sku_id"]]
        charged, rate = money(Decimal(ln["unit_price"])), Decimal(ln["tax_rate_pct"])
        m = line_math(charged, charged, ln["quantity"], rate, st.prices_include_tax, ZERO)
        if charged != money(Decimal(sku.price)) or rate != Decimal(prod.tax_rate_pct):
            conflicts.append("price_mismatch")
            _conflict(db, reg, ConflictKind.PRICE_MISMATCH, f"price:{cid}:{sku.id}", client_id=cid, sku_code=sku.code, charged=charged,
                      catalog=money(Decimal(sku.price)), charged_tax_rate=rate, catalog_tax_rate=Decimal(prod.tax_rate_pct))
        lines.append(PosSaleLine(sku_id=sku.id, sku_code=sku.code, barcode=sku.barcode, product_name=prod.name, quantity=ln["quantity"],
                                 catalog_unit_price=charged, unit_price=charged, tax_rate_pct=rate, discount_reason=None, **m))
    grand = money(sum((ln.line_total for ln in lines), ZERO))
    if money(Decimal(raw["grand_total"])) != grand:
        raise TransferError(422, f"Offline totals do not add up (device {raw['grand_total']}, recomputed {grand})")
    cash = tenders[0]
    amount, tendered = money(Decimal(cash["amount"])), money(Decimal(cash.get("tendered") or cash["amount"]))
    if amount != grand or tendered < amount:
        raise TransferError(422, "The cash payment does not match the total")
    sold_at = raw["sold_at"]
    sale = PosSale(org_id=reg.org_id, location_id=reg.location_id, register_id=reg.id, session_id=s.id, cashier_id=s.cashier_id,
                   number=raw["number"], source=SaleSource.OFFLINE, status=SaleStatus.COMPLETED, guest_name=raw.get("guest_name") or None,
                   subtotal=money(sum((ln.line_subtotal for ln in lines), ZERO)), discount_total=ZERO,
                   tax_total=money(sum((ln.line_tax for ln in lines), ZERO)), grand_total=grand, change_given=money(tendered - amount),
                   currency=st.currency, prices_include_tax=st.prices_include_tax, idempotency_key=f"offline:{reg.id}:{cid}",
                   request_hash=_hash(raw), offline_client_id=cid, offline_seq=seq, offline_enrollment_id=eid, sold_at=sold_at,
                   synced_at=utcnow(), lines=lines)
    db.add(sale)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, f"Receipt number {raw['number']} was already used by another offline sale")
    if eid != reg.offline_enrollment_id:
        conflicts.append("enrollment_revoked")
        _conflict(db, reg, ConflictKind.ENROLLMENT_REVOKED, f"revoked:{cid}", sale_id=sale.id, client_id=cid, enrollment_id=eid)
    if s.status != S.OPEN:
        conflicts.append("session_closed")
        _conflict(db, reg, ConflictKind.SESSION_CLOSED, f"closed:{cid}", sale_id=sale.id, client_id=cid, session_id=s.id,
                  cash=amount, note="Synchronized after the session was counted: its drawer count did not include this cash")
    # stock: consume the register's allocation first, then free stock; if the ledger cannot take it, the sale stays
    # recorded (the goods and the cash are gone) with stock pending and an open conflict. Never deducted twice (keys).
    lock_balances(db, reg.org_id, {(reg.location_id, ln.sku_id) for ln in lines})
    for ln in sorted(sale.lines, key=lambda x: x.sku_id):
        a = _allocation(db, reg, ln.sku_id)
        take = min(a.held, ln.quantity)
        try:
            with db.begin_nested():
                apply_movement(db, user, MovementRequest(location_id=reg.location_id, sku_id=ln.sku_id, type=MovementType.POS_SALE,
                                                         on_hand_delta=-ln.quantity, reserved_delta=-take, reference_type=REF_SALE,
                                                         reference_id=str(sale.id), reason="Offline sale"), f"possale:{sale.id}:line:{ln.id}")
            a.held -= take
            from app.services.mobile_retail import consume_lots, store_for_location
            if (van := store_for_location(db, reg.location_id)) is not None:
                consume_lots(db, van, ln.sku_id, ln.quantity)
            if take < ln.quantity:
                conflicts.append("over_allocation")
                _conflict(db, reg, ConflictKind.OVER_ALLOCATION, f"over:{cid}:{ln.sku_id}", sale_id=sale.id, client_id=cid, sku_code=ln.sku_code,
                          sold=ln.quantity, allocated=take, note="The extra units came from free branch stock")
        except InventoryError as e:
            ln.stock_deducted = False
            conflicts.append("insufficient_stock")
            _conflict(db, reg, ConflictKind.INSUFFICIENT_STOCK, f"stock:{sale.id}:{ln.id}", sale_id=sale.id, client_id=cid, sale_line_id=ln.id,
                      sku_code=ln.sku_code, quantity=ln.quantity, error=str(e))
    db.add(PosPayment(org_id=reg.org_id, location_id=reg.location_id, session_id=s.id, sale_id=sale.id, direction="in", method=TenderMethod.CASH,
                      amount=amount, tendered=tendered, change=money(tendered - amount), status=TenderStatus.RECEIVED, created_by=s.cashier_id))
    if eid == reg.offline_enrollment_id and seq > reg.offline_last_seq:
        reg.offline_last_seq = seq
    gap = db.scalar(select(PosSyncConflict).where(PosSyncConflict.register_id == reg.id, PosSyncConflict.dedup_key == f"gap:{eid}:{seq}",
                                                  PosSyncConflict.resolved_at.is_(None)))
    if gap is not None:
        gap.resolved_at, gap.resolution, gap.sale_id = utcnow(), "The missing receipt arrived in a later synchronization", sale.id
    db.flush()
    _event(db, reg.location_id, "offline_sale_synced", user, register_id=reg.id, session_id=s.id, sale_id=sale.id, number=sale.number,
           client_id=cid, sold_at=sold_at, grand_total=grand, conflicts=sorted(set(conflicts)))
    return sale, sorted(set(conflicts))


def _gaps(db: Session, reg: PosRegister) -> None:
    """Missing offline receipt numbers of the current enrollment become open conflicts (never silently ignored)."""
    if reg.offline_enrollment_id is None or reg.offline_last_seq == 0:
        return
    seen = set(db.scalars(select(PosSale.offline_seq).where(PosSale.register_id == reg.id, PosSale.offline_enrollment_id == reg.offline_enrollment_id)))
    for n in sorted(set(range(1, reg.offline_last_seq + 1)) - seen)[:200]:
        _conflict(db, reg, ConflictKind.SEQUENCE_GAP, f"gap:{reg.offline_enrollment_id}:{n}", missing_number=f"{reg.offline_receipt_prefix}-{n:05d}")


def offline_status(db: Session, user: User, register_id: int) -> dict:
    reg = get_register(db, user, register_id)
    allocs = db.execute(select(PosOfflineAllocation, Sku.code).join(Sku, Sku.id == PosOfflineAllocation.sku_id)
                        .where(PosOfflineAllocation.register_id == reg.id).order_by(Sku.code)).all()
    open_conflicts = db.scalar(select(func.count()).select_from(PosSyncConflict).where(PosSyncConflict.register_id == reg.id,
                                                                                         PosSyncConflict.resolved_at.is_(None)))
    synced = db.scalar(select(func.count()).select_from(PosSale).where(PosSale.register_id == reg.id, PosSale.source == SaleSource.OFFLINE))
    return {"register_id": reg.id, "enrolled": reg.offline_enrollment_id is not None, "enrollment_id": reg.offline_enrollment_id,
            "receipt_prefix": reg.offline_receipt_prefix, "enrolled_at": reg.offline_enrolled_at, "last_synced_seq": reg.offline_last_seq,
            "synced_sales": synced, "open_conflicts": open_conflicts,
            "allocations": [{"sku_id": a.sku_id, "sku_code": code, "held": a.held} for a, code in allocs]}


def resolve_conflict(db: Session, user: User, conflict_id: int, resolution: str, retry_stock: bool) -> PosSyncConflict:
    _need(user, Perm.POS_SUPERVISE)
    c = db.scalar(select(PosSyncConflict).where(PosSyncConflict.id == conflict_id, PosSyncConflict.org_id == user.org_id).with_for_update())
    allowed = accessible_location_ids(db, user)
    if c is None or (allowed is not None and c.location_id not in allowed):
        raise TransferError(404, "Conflict not found")
    if c.resolved_at is not None:
        return c
    if c.kind == ConflictKind.INSUFFICIENT_STOCK:
        ln = db.get(PosSaleLine, c.details["sale_line_id"])
        if not ln.stock_deducted:
            if not retry_stock:
                raise TransferError(409, "Deduct the stock (after an approved stock adjustment) to resolve this conflict")
            sale = db.get(PosSale, ln.sale_id)
            lock_balances(db, user.org_id, {(sale.location_id, ln.sku_id)})
            try:
                apply_movement(db, user, MovementRequest(location_id=sale.location_id, sku_id=ln.sku_id, type=MovementType.POS_SALE,
                                                         on_hand_delta=-ln.quantity, reference_type=REF_SALE, reference_id=str(sale.id),
                                                         reason="Offline sale: stock deducted after review"), f"possale:{sale.id}:line:{ln.id}")
            except InventoryError as e:
                raise TransferError(409, f"Still not enough stock: {e}. Record the stock correction first")
            ln.stock_deducted = True
    c.resolved_at, c.resolved_by, c.resolution = utcnow(), user.id, resolution
    _event(db, c.location_id, "conflict_resolved", user, register_id=c.register_id, sale_id=c.sale_id, conflict_id=c.id, kind=c.kind.value,
           resolution=resolution)
    return c
