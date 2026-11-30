"""Phase 7C analytics: one aggregation layer for the dashboard, report pages and exports (no duplicated logic).

Definitions (see DEALSMART_PHASE7C_REPORTING_IMPLEMENTATION_REPORT.md §2):
  recognized order   = customer order whose payment is verified (cash recorded by staff, or a provider-verified
                       capture) -> payment_status in RECOGNIZED, and which is not cancelled.
                       Recognition date = orders.paid_at (business-day boundaries in the report time zone).
  gross sales        = SUM(orders.grand_total) of recognized orders (incl. tax and delivery fees).
                       Order totals are used, never payment transactions, so duplicate captures / repeated webhooks
                       cannot double-count; extra captures appear only in the financial report.
  refunds            = SUM(processed refund amounts) by refund processed date, on recognized (non-cancelled) orders.
  net sales          = gross sales - refunds.
  average order value= gross sales / recognized orders.
  pending / unpaid   = excluded from sales; reported separately as "unpaid order value".
All queries aggregate in PostgreSQL and are restricted to the caller's organization and location scope.
"""
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, time as dtime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, case, distinct, func, literal, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import accessible_location_ids
from app.models import (
    Category, InventoryBalance, InventoryMovement, Location, LocationType, Order, OrderException, OrderItem, OrderStatus,
    PaymentMethod, PaymentStatus, Product, Region, RefundRequest, RefundStatus, Sku, User,
)
from app.services.transfers import TransferError

RECOGNIZED = (PaymentStatus.PAID, PaymentStatus.PARTIALLY_REFUNDED, PaymentStatus.REFUND_PENDING, PaymentStatus.REFUNDED)
UNPAID = (PaymentStatus.PENDING, PaymentStatus.AUTHORIZED, PaymentStatus.FAILED)
GRANULARITY = ("day", "week", "month")
ZERO = Decimal("0.00")


@dataclass(frozen=True)
class Filters:
    date_from: date
    date_to: date
    tz: str
    start: datetime          # UTC, inclusive
    end: datetime            # UTC, exclusive
    scope: frozenset | None  # None = whole organization
    region_id: int | None
    location_id: int | None
    org_id: int

    def key(self) -> tuple:
        return (self.org_id, self.date_from, self.date_to, self.tz, self.scope, self.region_id, self.location_id)

    def previous(self) -> "Filters":
        days = (self.date_to - self.date_from).days + 1
        return resolve_dates(self, self.date_from - timedelta(days=days), self.date_from - timedelta(days=1))


def resolve_dates(f: Filters, d1: date, d2: date) -> Filters:
    z = ZoneInfo(f.tz)
    return Filters(d1, d2, f.tz, datetime.combine(d1, dtime.min, z).astimezone(UTC),
                   datetime.combine(d2 + timedelta(days=1), dtime.min, z).astimezone(UTC), f.scope, f.region_id, f.location_id, f.org_id)


def resolve(db: Session, user: User, date_from: date | None, date_to: date | None, tz: str | None = None,
            region_id: int | None = None, location_id: int | None = None, channel: str | None = None) -> Filters:
    tz = tz or settings.report_timezone
    try:
        z = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise TransferError(422, f"Unknown time zone {tz!r}")
    today = datetime.now(z).date()
    date_to = date_to or today
    date_from = date_from or (date_to - timedelta(days=29))
    if date_from > date_to:
        raise TransferError(422, "date_from must not be after date_to")
    if (date_to - date_from).days + 1 > settings.report_max_days:
        raise TransferError(422, f"Reporting periods are limited to {settings.report_max_days} days")
    if channel not in (None, "online"):
        raise TransferError(422, "Only the 'online' channel exists (no POS / offline sales are recorded)")
    allowed = accessible_location_ids(db, user)
    if location_id is not None:
        loc = db.scalar(select(Location).where(Location.id == location_id, Location.org_id == user.org_id))
        if loc is None or (allowed is not None and loc.id not in allowed):
            raise TransferError(404, "Location not found")
    if region_id is not None and db.scalar(select(Region.id).where(Region.id == region_id, Region.org_id == user.org_id)) is None:
        raise TransferError(404, "Region not found")
    base = Filters(date_from, date_to, tz, datetime.min, datetime.min, frozenset(allowed) if allowed is not None else None,
                   region_id, location_id, user.org_id)
    return resolve_dates(base, date_from, date_to)


def loc_conditions(col, f: Filters) -> list:
    out = []
    if f.scope is not None:
        out.append(col.in_(f.scope))
    if f.region_id is not None:
        out.append(col.in_(select(Location.id).where(Location.region_id == f.region_id)))
    if f.location_id is not None:
        out.append(col == f.location_id)
    return out


def recognized(f: Filters):
    return [Order.org_id == f.org_id, Order.paid_at >= f.start, Order.paid_at < f.end, Order.payment_status.in_(RECOGNIZED),
            Order.status != OrderStatus.CANCELLED, *loc_conditions(Order.location_id, f)]


def refunds_q(f: Filters):
    """Processed refunds in range on recognized (non-cancelled) orders: (order_id, location_id, currency, amount_minor)."""
    return (select(RefundRequest.order_id, Order.location_id, RefundRequest.currency, RefundRequest.amount_minor)
            .join(Order, Order.id == RefundRequest.order_id)
            .where(RefundRequest.org_id == f.org_id, RefundRequest.status == RefundStatus.PROCESSED,
                   RefundRequest.processed_at >= f.start, RefundRequest.processed_at < f.end,
                   Order.status != OrderStatus.CANCELLED, *loc_conditions(Order.location_id, f)))


def money(v) -> Decimal:
    return Decimal(v or 0).quantize(Decimal("0.01"))


# --- small per-user cache: key = user + role + org + scope + filters + data version (never crosses permission
# boundaries, invalidated by any order or refund change) ----------
_cache: dict[tuple, tuple[float, object]] = {}


def data_version(db: Session, org_id: int) -> tuple:
    """Changes whenever an order (status / payment) or a refund changes, so cached sales figures are never stale."""
    return tuple(db.execute(select(select(func.max(Order.updated_at)).where(Order.org_id == org_id).scalar_subquery(),
                             select(func.max(RefundRequest.updated_at)).where(RefundRequest.org_id == org_id).scalar_subquery())).one())


def cached(name: str, db: Session, user: User, f: Filters, extra: tuple, fn):
    key = (name, user.id, user.role, f.key(), extra, data_version(db, f.org_id))
    hit = _cache.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < settings.report_cache_seconds:
        return hit[1]
    value = fn()
    if len(_cache) > 2000:
        _cache.clear()
    _cache[key] = (now, value)
    return value


# --- sales ---------------------------------------------------------------------------------------------------------

def sales_summary(db: Session, f: Filters) -> dict:
    rows = db.execute(select(Order.currency, func.sum(Order.grand_total), func.sum(Order.tax_total), func.sum(Order.delivery_fee),
                             func.count(Order.id)).where(*recognized(f)).group_by(Order.currency)).all()
    rq = refunds_q(f).subquery()
    refunds = dict(db.execute(select(rq.c.currency, func.sum(rq.c.amount_minor)).group_by(rq.c.currency)).all())
    by_cur: dict[str, dict] = {}
    for cur, gross, tax, fees, n in rows:
        by_cur[cur] = {"currency": cur, "gross_sales": money(gross), "tax_collected": money(tax), "delivery_fees": money(fees),
                       "paid_orders": n}
    for cur in refunds:
        by_cur.setdefault(cur, {"currency": cur, "gross_sales": ZERO, "tax_collected": ZERO, "delivery_fees": ZERO, "paid_orders": 0})
    for cur, d in by_cur.items():
        d["refunds"] = money(Decimal(refunds.get(cur, 0)) / 100)
        d["net_sales"] = d["gross_sales"] - d["refunds"]
        d["average_order_value"] = money(d["gross_sales"] / d["paid_orders"]) if d["paid_orders"] else None
    placed = and_(Order.org_id == f.org_id, Order.created_at >= f.start, Order.created_at < f.end, *loc_conditions(Order.location_id, f))
    counts = db.execute(select(
        func.count(Order.id),
        func.count(Order.id).filter(Order.status == OrderStatus.CANCELLED),
        func.coalesce(func.sum(Order.grand_total).filter(Order.status != OrderStatus.CANCELLED, Order.payment_status.in_(UNPAID)), 0),
    ).where(placed)).one()
    methods = db.execute(select(Order.payment_method, func.count(Order.id), func.sum(Order.grand_total))
                         .where(*recognized(f)).group_by(Order.payment_method)).all()
    return {"totals": sorted(by_cur.values(), key=lambda d: d["currency"]), "orders_placed": counts[0], "cancelled_orders": counts[1],
            "unpaid_order_value": money(counts[2]),
            "by_payment_method": [{"method": m.value, "orders": n, "gross_sales": money(s)} for m, n, s in methods]}


def _bucket(gran: str, f: Filters):
    return func.date_trunc(gran, func.timezone(f.tz, Order.paid_at))


def _buckets(gran: str, f: Filters) -> list[date]:
    out, d = [], f.date_from
    if gran == "week":
        d -= timedelta(days=d.weekday())
    if gran == "month":
        d = d.replace(day=1)
    while d <= f.date_to:
        out.append(d)
        d = d + timedelta(days=1 if gran == "day" else 7) if gran != "month" else (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


def sales_trend(db: Session, f: Filters, gran: str) -> dict:
    if gran not in GRANULARITY:
        raise TransferError(422, "granularity must be day, week or month")
    b = _bucket(gran, f).label("b")
    rows = db.execute(select(b, Order.currency, func.sum(Order.grand_total), func.count(Order.id))
                      .where(*recognized(f)).group_by(b, Order.currency).order_by(b)).all()
    currencies = sorted({r[1] for r in rows})
    series = []
    for cur in currencies:
        got = {r[0].date(): (money(r[2]), r[3]) for r in rows if r[1] == cur}
        series.append({"currency": cur, "points": [{"bucket": d, "gross_sales": got.get(d, (ZERO, 0))[0], "paid_orders": got.get(d, (ZERO, 0))[1]}
                                                    for d in _buckets(gran, f)]})
    prev = sales_summary(db, f.previous())["totals"]
    cur_tot = {t["currency"]: t for t in sales_summary(db, f)["totals"]}
    comparison = []
    for p in prev:
        c = cur_tot.get(p["currency"])
        if c is None:
            continue
        change = None if p["gross_sales"] == 0 else ((c["gross_sales"] - p["gross_sales"]) / p["gross_sales"] * 100).quantize(Decimal("0.1"))
        comparison.append({"currency": p["currency"], "previous_gross_sales": p["gross_sales"], "previous_paid_orders": p["paid_orders"],
                           "change_pct": change})
    return {"granularity": gran, "series": series, "previous_period": {"date_from": f.previous().date_from, "date_to": f.previous().date_to},
            "comparison": comparison}


def sales_by_location(db: Session, f: Filters, by: str = "branch") -> list[dict]:
    """Branch (or region) comparison over the caller's scope. Locations without sales are listed with zeros."""
    key = Order.location_id if by == "branch" else Location.region_id
    sales = db.execute(select(key, Order.currency, func.sum(Order.grand_total), func.count(Order.id))
                       .join(Location, Location.id == Order.location_id).where(*recognized(f)).group_by(key, Order.currency)).all()
    rq = refunds_q(f).subquery()
    rkey = rq.c.location_id if by == "branch" else Location.region_id
    refunds = db.execute(select(rkey, rq.c.currency, func.sum(rq.c.amount_minor))
                         .join(Location, Location.id == rq.c.location_id).group_by(rkey, rq.c.currency)).all()
    cancelled = dict(db.execute(select(key, func.count(Order.id)).join(Location, Location.id == Order.location_id).where(
        Order.org_id == f.org_id, Order.created_at >= f.start, Order.created_at < f.end, Order.status == OrderStatus.CANCELLED,
        *loc_conditions(Order.location_id, f)).group_by(key)).all())
    if by == "branch":
        names = db.execute(select(Location.id, Location.code, Location.name, Location.region_id).where(
            Location.org_id == f.org_id, Location.type == LocationType.BRANCH, *loc_conditions(Location.id, f))).all()
        ents = {i: {"location_id": i, "code": c, "name": n, "region_id": r} for i, c, n, r in names}
    else:
        regs = db.execute(select(Region.id, Region.code, Region.name).where(Region.org_id == f.org_id)).all()
        ents = {i: {"region_id": i, "code": c, "name": n} for i, c, n in regs}
        present = {s[0] for s in sales} | set(cancelled)
        if f.scope is not None or f.region_id is not None or f.location_id is not None:
            ents = {i: e for i, e in ents.items() if i in present or i == f.region_id}
    out = {}
    for k, e in ents.items():
        out[k] = {**e, "currency": None, "gross_sales": ZERO, "paid_orders": 0, "refunds": ZERO, "cancelled_orders": cancelled.get(k, 0)}
    for k, cur, s, n in sales:
        if k in out:
            out[k].update(currency=cur, gross_sales=money(s), paid_orders=n)
    for k, cur, minor in refunds:
        if k in out:
            out[k]["refunds"] = money(Decimal(minor) / 100)
            out[k]["currency"] = out[k]["currency"] or cur
    for d in out.values():
        d["net_sales"] = d["gross_sales"] - d["refunds"]
        d["average_order_value"] = money(d["gross_sales"] / d["paid_orders"]) if d["paid_orders"] else None
    return sorted(out.values(), key=lambda d: (-d["gross_sales"], d["code"]))


def _item_rows(f: Filters):
    return (select(OrderItem, Order, Sku, Product).join(Order, Order.id == OrderItem.order_id).join(Sku, Sku.id == OrderItem.sku_id)
            .join(Product, Product.id == Sku.product_id).where(*recognized(f)))


def sales_by_category(db: Session, f: Filters) -> list[dict]:
    cat = func.coalesce(Category.name, literal("Uncategorized"))
    rows = db.execute(select(Product.category_id, cat, Order.currency, func.sum(OrderItem.line_total), func.sum(OrderItem.quantity),
                             func.count(distinct(Order.id)))
                      .select_from(OrderItem).join(Order, Order.id == OrderItem.order_id).join(Sku, Sku.id == OrderItem.sku_id)
                      .join(Product, Product.id == Sku.product_id).outerjoin(Category, Category.id == Product.category_id)
                      .where(*recognized(f)).group_by(Product.category_id, cat, Order.currency)
                      .order_by(func.sum(OrderItem.line_total).desc())).all()
    return [{"category_id": c, "category": n, "currency": cur, "item_sales": money(s), "units": int(u), "orders": o} for c, n, cur, s, u, o in rows]


def top_products(db: Session, f: Filters, sort: str = "revenue", limit: int = 20, offset: int = 0) -> dict:
    # one aggregation pass: totals per SKU / currency first, names joined to that small result, and the group count from a
    # window over the same pass (instead of a second, identical aggregation for the total)
    agg = (select(OrderItem.sku_id, Order.currency, func.sum(OrderItem.line_total).label("rev"), func.sum(OrderItem.quantity).label("units"),
                  func.count(distinct(Order.id)).label("orders"))
           .select_from(OrderItem).join(Order, Order.id == OrderItem.order_id).where(*recognized(f))
           .group_by(OrderItem.sku_id, Order.currency).subquery())
    order_col = agg.c.rev if sort == "revenue" else agg.c.units
    page = db.execute(select(agg.c.sku_id, Sku.code, Product.name, agg.c.currency, agg.c.rev, agg.c.units, agg.c.orders,
                             func.count().over().label("total"))
                      .join(Sku, Sku.id == agg.c.sku_id).join(Product, Product.id == Sku.product_id)
                      .order_by(order_col.desc(), Sku.code).limit(limit).offset(offset)).all()
    total = page[0].total if page else db.scalar(select(func.count()).select_from(agg))
    rows = [tuple(r[:7]) for r in page]
    rq = refunds_q(f).subquery()
    refunded = dict(db.execute(select(OrderItem.sku_id, func.count(distinct(rq.c.order_id))).join(rq, rq.c.order_id == OrderItem.order_id)
                               .where(OrderItem.sku_id.in_([r[0] for r in rows] or [-1])).group_by(OrderItem.sku_id)).all())
    items = [{"rank": offset + i + 1, "sku_id": sid, "sku_code": code, "product_name": name, "currency": cur, "item_sales": money(rev),
              "units": int(units), "orders": orders, "orders_with_refunds": refunded.get(sid, 0)}
             for i, (sid, code, name, cur, rev, units, orders) in enumerate(rows)]
    return {"total": total, "limit": limit, "offset": offset, "items": items}


def slow_moving(db: Session, f: Filters, max_units: int = 0, limit: int = 20, offset: int = 0) -> dict:
    """SKUs with stock on hand in scope that sold <= max_units in the period (actual history, not a forecast)."""
    sold = (select(OrderItem.sku_id, func.sum(OrderItem.quantity).label("units")).join(Order, Order.id == OrderItem.order_id)
            .where(*recognized(f)).group_by(OrderItem.sku_id).subquery())
    units = func.coalesce(sold.c.units, 0)
    base = (select(Sku.id, Sku.code, Product.name, func.sum(InventoryBalance.on_hand).label("on_hand"), units.label("units"))
            .join(Sku, Sku.id == InventoryBalance.sku_id).join(Product, Product.id == Sku.product_id).outerjoin(sold, sold.c.sku_id == Sku.id)
            .where(InventoryBalance.org_id == f.org_id, *loc_conditions(InventoryBalance.location_id, f))
            .group_by(Sku.id, Sku.code, Product.name, sold.c.units).having(func.sum(InventoryBalance.on_hand) > 0, units <= max_units))
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    rows = db.execute(base.order_by(func.sum(InventoryBalance.on_hand).desc(), Sku.code).limit(limit).offset(offset)).all()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [{"sku_id": i, "sku_code": c, "product_name": n, "on_hand": int(oh), "units_sold": int(u)} for i, c, n, oh, u in rows]}


def sku_movement(db: Session, f: Filters, sku_id: int) -> dict:
    rows = db.execute(select(InventoryMovement.type, func.count(InventoryMovement.id), func.sum(InventoryMovement.on_hand_delta),
                             func.sum(InventoryMovement.reserved_delta), func.sum(InventoryMovement.in_transit_delta))
                      .where(InventoryMovement.org_id == f.org_id, InventoryMovement.sku_id == sku_id, InventoryMovement.created_at >= f.start,
                             InventoryMovement.created_at < f.end, *loc_conditions(InventoryMovement.location_id, f))
                      .group_by(InventoryMovement.type)).all()
    b = _bucket("week", f).label("b")
    trend = db.execute(select(b, func.sum(OrderItem.quantity)).select_from(OrderItem).join(Order, Order.id == OrderItem.order_id)
                       .where(OrderItem.sku_id == sku_id, *recognized(f)).group_by(b).order_by(b)).all()
    return {"sku_id": sku_id, "movements": [{"type": t.value, "count": n, "on_hand_delta": int(oh or 0), "reserved_delta": int(rs or 0),
                                             "in_transit_delta": int(it or 0)} for t, n, oh, rs, it in rows],
            "weekly_units_sold": [{"week": d.date(), "units": int(u)} for d, u in trend],
            "note": "Actual completed sales per week. No forecast is produced."}


def stock_availability(db: Session, f: Filters) -> dict:
    avail = InventoryBalance.on_hand - InventoryBalance.reserved
    row = db.execute(select(func.count(InventoryBalance.id), func.count(InventoryBalance.id).filter(avail <= 0),
                            func.coalesce(func.sum(InventoryBalance.in_transit), 0))
                     .join(Location, Location.id == InventoryBalance.location_id)
                     .where(InventoryBalance.org_id == f.org_id, Location.type == LocationType.BRANCH,
                            *loc_conditions(InventoryBalance.location_id, f))).one()
    return {"sku_locations": row[0], "out_of_stock_now": row[1], "in_transit_units": int(row[2])}


def open_order_exceptions(db: Session, f: Filters) -> int:
    return db.scalar(select(func.count(OrderException.id)).join(Order, Order.id == OrderException.order_id).where(
        OrderException.org_id == f.org_id, OrderException.resolved_at.is_(None), *loc_conditions(Order.location_id, f)))


UNAVAILABLE = {
    "profit": "Profit needs cost of goods sold (purchase cost per SKU / batch) and operating expenses; neither is recorded.",
    "inventory_turnover": "Turnover needs COGS (or cost-valued stock) and periodic stock valuation history; not recorded.",
    "out_of_stock_frequency": "Needs historical stock-level observations (daily snapshots); only current balances exist.",
    "offline_sales": "No POS / offline channel exists yet; all recorded orders are online.",
}


def is_online(m: PaymentMethod) -> bool:
    return m == PaymentMethod.ONLINE


def case_method():
    return case((Order.payment_method == PaymentMethod.ONLINE, literal("razorpay")), else_=literal("cash"))


# --- financial ------------------------------------------------------------------------------------------------------

def financial_summary(db: Session, f: Filters, *, see_recon: bool, see_invoices: bool) -> dict:
    """Authoritative payment records only. Profit is unavailable (no COGS / expenses)."""
    from app.models import (
        AttemptStatus, Invoice, PaymentAttempt, PaymentTransaction, ReconciliationRecord, TxnStatus,
    )
    scope_orders = select(Order.id).where(Order.org_id == f.org_id, *loc_conditions(Order.location_id, f))
    captured = db.execute(select(PaymentTransaction.currency, func.count(PaymentTransaction.id), func.sum(PaymentTransaction.amount_minor))
                          .where(PaymentTransaction.org_id == f.org_id, PaymentTransaction.status == TxnStatus.CAPTURED,
                                 PaymentTransaction.captured_at >= f.start, PaymentTransaction.captured_at < f.end,
                                 PaymentTransaction.order_id.in_(scope_orders)).group_by(PaymentTransaction.currency)).all()
    failed = db.scalar(select(func.count(PaymentTransaction.id)).where(
        PaymentTransaction.org_id == f.org_id, PaymentTransaction.status == TxnStatus.FAILED, PaymentTransaction.created_at >= f.start,
        PaymentTransaction.created_at < f.end, PaymentTransaction.order_id.in_(scope_orders)))
    pending = db.execute(select(func.count(PaymentAttempt.id), func.coalesce(func.sum(PaymentAttempt.amount_minor), 0)).where(
        PaymentAttempt.org_id == f.org_id, PaymentAttempt.status.in_([AttemptStatus.CREATED, AttemptStatus.AUTHORIZED]),
        PaymentAttempt.order_id.in_(scope_orders))).one()
    refunds = db.execute(select(RefundRequest.status, RefundRequest.currency, func.count(RefundRequest.id), func.sum(RefundRequest.amount_minor))
                         .where(RefundRequest.org_id == f.org_id, RefundRequest.created_at >= f.start, RefundRequest.created_at < f.end,
                                RefundRequest.order_id.in_(scope_orders)).group_by(RefundRequest.status, RefundRequest.currency)).all()
    cash = db.execute(select(Order.currency, func.count(Order.id), func.sum(Order.grand_total)).where(
        Order.org_id == f.org_id, Order.payment_method != PaymentMethod.ONLINE, Order.payment_status == PaymentStatus.PAID,
        Order.paid_at >= f.start, Order.paid_at < f.end, *loc_conditions(Order.location_id, f)).group_by(Order.currency)).all()
    outstanding = db.execute(select(Order.payment_method, func.count(Order.id), func.coalesce(func.sum(Order.grand_total), 0)).where(
        Order.org_id == f.org_id, Order.status != OrderStatus.CANCELLED, Order.payment_status.in_(UNPAID),
        *loc_conditions(Order.location_id, f)).group_by(Order.payment_method)).all()
    out = {
        "captured": [{"currency": c, "count": n, "amount": money(Decimal(s) / 100)} for c, n, s in captured],
        "cash_recorded": [{"currency": c, "count": n, "amount": money(s)} for c, n, s in cash],
        "pending_online": {"count": pending[0], "amount": money(Decimal(pending[1]) / 100)},
        "failed_payments": failed,
        "refunds": [{"status": s.value, "currency": c, "count": n, "amount": money(Decimal(a) / 100)} for s, c, n, a in refunds],
        "outstanding": [{"method": m.value, "orders": n, "amount": money(a)} for m, n, a in outstanding],
        "reconciliation_open": None, "invoices": None,
        "profit": {"available": False, "reason": UNAVAILABLE["profit"]},
    }
    if see_recon:
        out["reconciliation_open"] = [{"kind": k.value, "count": n} for k, n in db.execute(
            select(ReconciliationRecord.kind, func.count(ReconciliationRecord.id)).where(
                ReconciliationRecord.org_id == f.org_id, ReconciliationRecord.resolved_at.is_(None),
                (ReconciliationRecord.order_id.is_(None) if f.scope is None else literal(False)) | ReconciliationRecord.order_id.in_(scope_orders))
            .group_by(ReconciliationRecord.kind)).all()]
    if see_invoices:
        out["invoices"] = [{"kind": k.value, "currency": c, "count": n, "amount": money(s)} for k, c, n, s in db.execute(
            select(Invoice.kind, Invoice.currency, func.count(Invoice.id), func.sum(Invoice.grand_total)).where(
                Invoice.org_id == f.org_id, Invoice.issued_at >= f.start, Invoice.issued_at < f.end, Invoice.order_id.in_(scope_orders))
            .group_by(Invoice.kind, Invoice.currency)).all()]
    return out


# --- warehouse & logistics -----------------------------------------------------------------------------------------------

def operations(db: Session, user: User, f: Filters) -> dict:
    from app.api.v1.capacity import _capacity_out
    from app.models import (
        DeliveryException, DeliveryProof, FleetAssignment, GoodsReceipt, GoodsReceiptLine, Shipment, ShipmentStatus,
        StockTransfer, Trip, TripStatus,
    )
    from app.services import tracking
    from app.services.transfers import visible_transfers_stmt
    whs = db.scalars(select(Location).where(Location.org_id == f.org_id, Location.type == LocationType.WAREHOUSE, Location.is_active,
                                            *loc_conditions(Location.id, f))).all()
    levels: dict[str, int] = {}
    for loc in whs:
        lv = _capacity_out(db, loc).level.value
        levels[lv] = levels.get(lv, 0) + 1
    tids = visible_transfers_stmt(db, user).where(*(
        [StockTransfer.source_location_id.in_(select(Location.id).where(Location.region_id == f.region_id))
         | StockTransfer.destination_location_id.in_(select(Location.id).where(Location.region_id == f.region_id))] if f.region_id else []),
        *([(StockTransfer.source_location_id == f.location_id) | (StockTransfer.destination_location_id == f.location_id)] if f.location_id else [])
    ).with_only_columns(StockTransfer.id)
    transfers = dict(db.execute(select(StockTransfer.status, func.count(StockTransfer.id)).where(
        StockTransfer.id.in_(tids), StockTransfer.created_at >= f.start, StockTransfer.created_at < f.end).group_by(StockTransfer.status)).all())
    receipts = db.execute(select(func.count(distinct(GoodsReceipt.id)), func.coalesce(func.sum(GoodsReceiptLine.received_quantity), 0),
                                 func.coalesce(func.sum(GoodsReceiptLine.damaged_quantity), 0), func.coalesce(func.sum(GoodsReceiptLine.missing_quantity), 0))
                          .join(GoodsReceiptLine, GoodsReceiptLine.receipt_id == GoodsReceipt.id).join(Shipment, Shipment.id == GoodsReceipt.shipment_id)
                          .where(Shipment.transfer_id.in_(tids), GoodsReceipt.received_at >= f.start, GoodsReceipt.received_at < f.end)).one()
    shipments = dict(db.execute(select(Shipment.status, func.count(Shipment.id)).where(Shipment.transfer_id.in_(tids)).group_by(Shipment.status)).all())
    assignments = dict(db.execute(select(FleetAssignment.status, func.count(FleetAssignment.id)).where(
        FleetAssignment.transfer_id.in_(tids), FleetAssignment.created_at >= f.start, FleetAssignment.created_at < f.end)
        .group_by(FleetAssignment.status)).all())
    trips = db.scalars(select(Trip).where(Trip.transfer_id.in_(tids), Trip.status.in_([TripStatus.IN_PROGRESS, TripStatus.READY, TripStatus.PLANNED,
                                                                                         TripStatus.ARRIVED, TripStatus.EXCEPTION]))).all()
    fresh: dict[str, int] = {}
    for t in trips:
        if t.status == TripStatus.IN_PROGRESS:
            k = tracking.freshness(t)
            fresh[k] = fresh.get(k, 0) + 1
    trip_ids = select(Trip.id).where(Trip.transfer_id.in_(tids))
    exc = db.execute(select(func.count(DeliveryException.id), func.count(DeliveryException.id).filter(DeliveryException.resolved_at.is_(None)))
                     .where(DeliveryException.trip_id.in_(trip_ids), DeliveryException.created_at >= f.start, DeliveryException.created_at < f.end)).one()
    proofs = db.scalar(select(func.count(DeliveryProof.id)).where(DeliveryProof.trip_id.in_(trip_ids), DeliveryProof.created_at >= f.start,
                                                                   DeliveryProof.created_at < f.end))
    return {
        "warehouses": len(whs), "capacity_levels": levels,
        "transfers_by_status": {k.value: v for k, v in transfers.items()},
        "in_transit_units": int(db.scalar(select(func.coalesce(func.sum(InventoryBalance.in_transit), 0)).where(
            InventoryBalance.org_id == f.org_id, *loc_conditions(InventoryBalance.location_id, f))) or 0),
        "receipts": {"count": receipts[0], "received_units": int(receipts[1]), "damaged_units": int(receipts[2]), "missing_units": int(receipts[3])},
        "shipments_by_status": {k.value: v for k, v in shipments.items()},
        "shipments_completed": shipments.get(ShipmentStatus.RECEIVED, 0),
        "assignments_by_status": {k.value: v for k, v in assignments.items()},
        "active_trips": sum(1 for t in trips if t.status != TripStatus.EXCEPTION),
        "trips_in_exception": sum(1 for t in trips if t.status == TripStatus.EXCEPTION),
        "gps_freshness": fresh, "delivery_exceptions": {"total": exc[0], "open": exc[1]}, "deliveries_proven": proofs,
        "not_reported": "Distance, fuel cost and ETA need a routing/telematics provider; they are not estimated.",
    }
