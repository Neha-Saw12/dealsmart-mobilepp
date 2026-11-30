"""AI analytics & business intelligence: explainable statistics on top of the Phase 7C analytics layer.

Reuse, not duplication: every money figure comes from `services.analytics` definitions (recognized orders = verified
payment, not cancelled, by payment date; refunds = provider-confirmed / recorded refunds) and every query is limited by
`analytics.Filters` (organization + the caller's location scope; filters can only narrow it).

Methods (all deterministic, documented in the API responses):
  * Demand forecast  = simple exponential smoothing (SES) of daily recognized units (or item revenue). The smoothing
    factor is chosen from a small grid by minimum one-step-ahead squared error. The forecast is a flat daily level;
    the range is an approximate 80% interval from one-step residuals (level*h +/- 1.28*sigma*sqrt(h)), floored at 0.
    Accuracy is MEASURED by a hold-out backtest (last `forecast_backtest_days` days) as WAPE, next to a naive baseline
    (mean of the preceding 28 days). Series that are too short or too sparse get no forecast ("insufficient_data").
  * Stockout / replenishment = cover days of (available + in transit) against the expected daily demand; reorder
    quantity = demand x (lead time + review period) + safety stock (z x sigma x sqrt(lead time)) - stock position,
    capped by the configured max level when one exists. Lead time and service level are configuration, not measured.
  * Overstock / dead stock / aging = cover above `overstock_cover_days` or above the configured max level; no sale for
    `dead_stock_days`; days since the last inbound / outbound ledger movement (no batch ages are recorded).
  * Customer analytics are aggregates only (counts, rates); no customer identifiers or contact data are returned and
    groups smaller than `customer_min_group` are suppressed.
No figure is extrapolated where data is missing; the response says what is unavailable instead.
"""
import math
from functools import lru_cache
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import distinct, func, literal, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import (
    Category, FeedbackKind, InventoryBalance, InventoryMovement, Location, LocationType, MovementType, Order, OrderFeedback,
    OrderItem, OrderStatus, Product, ProductReview, RefundRequest, RefundStatus, ReturnItem, ReturnRequest, ReturnStatus,
    ReviewStatus, Sku, User,
)
from app.models.capacity import StockLevelSetting
from app.services import analytics
from app.services.analytics import Filters, loc_conditions, money, recognized
from app.services.transfers import TransferError

ALPHAS = (0.1, 0.2, 0.3, 0.5, 0.8)
Z80 = 1.2816
LEVELS = ("sku", "product", "category", "branch")
INBOUND = (MovementType.RECEIPT, MovementType.TRANSFER_IN, MovementType.RETURN_RESTOCK)
OUTBOUND = (MovementType.ORDER_FULFILLED, MovementType.TRANSFER_OUT)
LOSS = (MovementType.ADJUSTMENT, MovementType.TRANSFER_DAMAGED, MovementType.TRANSFER_MISSING)
DEAD_RETURN = (ReturnStatus.REJECTED, ReturnStatus.CANCELLED)


def pct_change(cur, prev) -> float | None:
    cur, prev = float(cur or 0), float(prev or 0)
    return None if prev == 0 else round((cur - prev) / prev * 100, 1)


# --- forecasting core (pure, unit-tested) ----------------------------------------------------------------------------

def ses(y: list[float], alpha: float) -> tuple[float, list[float]]:
    """Simple exponential smoothing: final level and one-step-ahead errors."""
    level, errs, keep = y[0], [], 1 - alpha
    add = errs.append
    for v in y[1:]:
        add(v - level)
        level = alpha * v + keep * level
    return level, errs


def _best_fit(y: list[float]) -> tuple[float, float, list[float]]:
    """(alpha, level, errors) of the alpha with the smallest squared one-step error (ties: the smaller alpha). The fit of
    the winner is kept, so a forecast does not smooth the same series again (same arithmetic, same result)."""
    best = None
    for a in ALPHAS:
        level, errs = ses(y, a)
        k = (sum([e * e for e in errs]), a)
        if best is None or k < best[0]:
            best = (k, level, errs)
    return best[0][1], best[1], best[2]


def best_alpha(y: list[float]) -> float:
    return _best_fit(y)[0]


def wape(actual: list[float], fc: float) -> float | None:
    tot = sum(actual)
    return None if tot <= 0 else round(sum(abs(a - fc) for a in actual) / tot, 3)


def forecast(y: list[float], horizon: int | None = None) -> dict:
    """Forecast for one daily series (oldest first). Never returns a forecast without enough data."""
    h = horizon or settings.forecast_horizon_days
    n, sales_days = len(y), sum(1 for v in y if v > 0)
    base = {"history_days": n, "sales_days": sales_days, "history_total": round(sum(y), 2),
            "avg_daily": round(sum(y) / n, 3) if n else 0.0, "horizon_days": h}
    half = min(14, n // 2)
    base["trend_pct"] = pct_change(sum(y[-half:]), sum(y[-2 * half:-half])) if half >= 7 else None
    if n < settings.forecast_min_history_days or sales_days < settings.forecast_min_sales_days:
        return {**base, "method": "insufficient_data", "alpha": None, "daily": None, "total": None, "low": None, "high": None,
                "sigma": None, "backtest": None, "confidence": "insufficient"}
    alpha, level, errs = _best_fit(y)
    sigma = math.sqrt(sum([e * e for e in errs]) / len(errs)) if errs else 0.0
    spread = Z80 * sigma * math.sqrt(h)
    bt = None
    b = settings.forecast_backtest_days
    if n - b >= settings.forecast_min_history_days:
        train, test = y[:-b], y[-b:]
        lvl = _best_fit(train)[1]
        naive = sum(train[-28:]) / len(train[-28:])
        bt = {"days": b, "wape": wape(test, lvl), "naive_wape": wape(test, naive), "actual_units": round(sum(test), 2)}
    err = bt["wape"] if bt else None
    if n >= 56 and sales_days >= 28 and err is not None and err <= 0.3:
        conf = "high"
    elif n >= 28 and sales_days >= 10 and (err is None or err <= 0.6):
        conf = "medium"
    else:
        conf = "low"
    return {**base, "method": "simple_exponential_smoothing", "alpha": alpha, "daily": round(level, 3), "total": round(level * h, 2),
            "low": round(max(0.0, level * h - spread), 2), "high": round(level * h + spread, 2), "sigma": round(sigma, 3),
            "backtest": bt, "confidence": conf}


# --- history extraction ----------------------------------------------------------------------------------------------

def history_filters(f: Filters) -> Filters:
    return analytics.resolve_dates(f, f.date_to - timedelta(days=settings.forecast_history_days - 1), f.date_to)


def _day(f: Filters):
    return func.date(func.timezone(f.tz, Order.paid_at))


def _key_cols(level: str):
    return {"sku": (OrderItem.sku_id,), "product": (Sku.product_id,), "category": (Product.category_id,), "branch": (Order.location_id,),
            "sku_branch": (Order.location_id, OrderItem.sku_id)}[level]


def daily_history(db: Session, f: Filters, level: str, measure: str = "units") -> tuple[dict, dict, Filters]:
    """{key: {date: value}} over the history window ending at f.date_to, plus each key's first-ever sale date in scope."""
    hf = history_filters(f)
    cols = _key_cols(level)
    val = func.sum(OrderItem.quantity) if measure == "units" else func.sum(OrderItem.line_total)
    base = (select(*cols, _day(hf).label("d"), val).select_from(OrderItem).join(Order, Order.id == OrderItem.order_id)
            .join(Sku, Sku.id == OrderItem.sku_id).join(Product, Product.id == Sku.product_id))
    rows = db.execute(base.where(*recognized(hf)).group_by(*cols, "d")).all()
    series: dict = defaultdict(dict)
    for r in rows:
        key = tuple(r[:len(cols)]) if len(cols) > 1 else r[0]
        series[key][r[len(cols)]] = float(r[len(cols) + 1] or 0)
    first_rows = db.execute(select(*cols, func.min(_day(hf))).select_from(OrderItem).join(Order, Order.id == OrderItem.order_id)
                            .join(Sku, Sku.id == OrderItem.sku_id).join(Product, Product.id == Sku.product_id)
                            .where(Order.org_id == f.org_id, Order.paid_at < hf.end, Order.payment_status.in_(analytics.RECOGNIZED),
                                   Order.status != OrderStatus.CANCELLED, *loc_conditions(Order.location_id, f)).group_by(*cols)).all()
    first = {(tuple(r[:len(cols)]) if len(cols) > 1 else r[0]): r[len(cols)] for r in first_rows}
    return series, first, hf


@lru_cache(maxsize=512)
def _days(start: date, end: date) -> tuple[date, ...]:
    return tuple(start + timedelta(days=i) for i in range((end - start).days + 1))


def dense(points: dict, start: date, end: date) -> list[float]:
    # thousands of series share the same window: build its dates once
    return [points.get(d, 0.0) for d in _days(start, end)]


def series_for(points: dict, first: date | None, hf: Filters) -> tuple[date, list[float]]:
    start = max(hf.date_from, first) if first else hf.date_from
    return start, dense(points, start, hf.date_to)


def _labels(db: Session, level: str, keys: list) -> dict:
    if not keys:
        return {}
    if level == "sku":
        return {i: (c, n) for i, c, n in db.execute(select(Sku.id, Sku.code, Product.name).join(Product, Product.id == Sku.product_id)
                                                     .where(Sku.id.in_(keys))).all()}
    if level == "product":
        return {i: (n, None) for i, n in db.execute(select(Product.id, Product.name).where(Product.id.in_(keys))).all()}
    if level == "category":
        named = {i: (n, None) for i, n in db.execute(select(Category.id, Category.name).where(Category.id.in_([k for k in keys if k]))).all()}
        return {k: named.get(k, ("Uncategorized", None)) for k in keys}
    return {i: (c, n) for i, c, n in db.execute(select(Location.id, Location.code, Location.name).where(Location.id.in_(keys))).all()}


def classify_movement(rows: list[dict]) -> None:
    """Fast / slow movers by sales velocity and ABC by value (Pareto 80 / 15 / 5) among items with sales; in place."""
    moving = sorted([r for r in rows if r["history_total"] > 0], key=lambda r: -r["velocity"])
    n = len(moving)
    for i, r in enumerate(moving):
        r["movement_class"] = "fast" if n >= 5 and i < max(1, round(n * 0.2)) else "slow" if n >= 5 and i >= n - max(1, round(n * 0.2)) else "medium"
    for r in rows:
        r.setdefault("movement_class", "no_sales")
    total = sum(r["value"] for r in moving) or 0
    run = 0.0
    for r in sorted(moving, key=lambda r: -r["value"]):
        run += r["value"]
        r["abc"] = "A" if total and run / total <= 0.8 + 1e-9 else "B" if total and run / total <= 0.95 + 1e-9 else "C"
    for r in rows:
        r.setdefault("abc", None)


def demand_forecast(db: Session, f: Filters, level: str = "sku", measure: str = "units") -> dict:
    if level not in LEVELS:
        raise TransferError(422, "level must be sku, product, category or branch")
    series, first, hf = daily_history(db, f, level, measure)
    value_series = series if measure == "revenue" else daily_history(db, f, level, "revenue")[0]
    labels = _labels(db, level, list(series))
    rows = []
    for key, pts in series.items():
        start, y = series_for(pts, first.get(key), hf)
        fc = forecast(y)
        lab = labels.get(key, (str(key), None))
        rows.append({"key": key, "label": lab[0], "sub_label": lab[1], "first_sale": first.get(key), "series_start": start, **fc,
                     "velocity": fc["history_total"] / max(1, fc["history_days"]),
                     "value": sum(value_series.get(key, {}).values())})
    classify_movement(rows)
    rows.sort(key=lambda r: (-(r["total"] or -1), -r["history_total"]))
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        counts[r["confidence"]] += 1
    return {"as_of": hf.date_to, "history_from": hf.date_from, "level": level, "measure": measure, "horizon_days": settings.forecast_horizon_days,
            "items": rows, "confidence_counts": dict(counts), "method": METHOD_NOTE}


METHOD_NOTE = {
    "model": "Simple exponential smoothing of daily recognized sales (smoothing factor chosen by lowest one-step error).",
    "range": "Approximate 80% range from one-step residuals; not a guarantee.",
    "backtest": "WAPE on the last days held out of fitting, beside a naive 28-day-average baseline (lower is better).",
    "insufficient": f"No forecast when history is shorter than {settings.forecast_min_history_days} days or has fewer than "
                    f"{settings.forecast_min_sales_days} days with sales.",
    "not_modelled": "Weekly seasonality, promotions, price changes and stockout-censored demand are not modelled.",
}


def forecast_detail(db: Session, f: Filters, level: str, key: int, measure: str = "units") -> dict:
    series, first, hf = daily_history(db, f, level, measure)
    pts = series.get(key)
    if pts is None:
        return {"key": key, "history": [], "forecast": None, "note": "No recognized sales for this item in the history window and scope."}
    start, y = series_for(pts, first.get(key), hf)
    fc = forecast(y)
    hist = [{"date": start + timedelta(days=i), "value": v} for i, v in enumerate(y)]
    future = [] if fc["daily"] is None else [{"date": hf.date_to + timedelta(days=i + 1), "value": fc["daily"]} for i in range(fc["horizon_days"])]
    lab = _labels(db, level, [key]).get(key, (str(key), None))
    return {"key": key, "label": lab[0], "sub_label": lab[1], "level": level, "measure": measure, "history": hist, "future": future, "forecast": fc,
            "method": METHOD_NOTE}


# --- inventory intelligence ------------------------------------------------------------------------------------------

def _scope_locations(db: Session, f: Filters) -> dict[int, Location]:
    return {loc.id: loc for loc in db.scalars(select(Location).where(Location.org_id == f.org_id, Location.is_active, *loc_conditions(Location.id, f)))}


def _last(db: Session, f: Filters, types, *, positive: bool | None = None) -> dict:
    cond = [InventoryMovement.org_id == f.org_id, InventoryMovement.type.in_(types), InventoryMovement.created_at < f.end,
            *loc_conditions(InventoryMovement.location_id, f)]
    if positive is not None:
        cond.append(InventoryMovement.on_hand_delta > 0 if positive else InventoryMovement.on_hand_delta < 0)
    return {(loc, s): t for loc, s, t in db.execute(select(InventoryMovement.location_id, InventoryMovement.sku_id, func.max(InventoryMovement.created_at))
                                                .where(*cond).group_by(InventoryMovement.location_id, InventoryMovement.sku_id)).all()}


def _days_since(t: datetime | None, now: datetime) -> int | None:
    return None if t is None else max(0, (now - t).days)


def inventory_rows(db: Session, f: Filters) -> tuple[list[dict], dict]:
    locs = _scope_locations(db, f)
    bal = db.execute(select(InventoryBalance, Sku.code, Product.name, Product.category_id).join(Sku, Sku.id == InventoryBalance.sku_id)
                     .join(Product, Product.id == Sku.product_id).where(InventoryBalance.org_id == f.org_id,
                                                                        InventoryBalance.location_id.in_(list(locs) or [-1]))).all()
    series, first, hf = daily_history(db, f, "sku_branch")
    levels = {(s.location_id, s.sku_id): s for s in db.scalars(select(StockLevelSetting).where(StockLevelSetting.org_id == f.org_id,
                                                                                               StockLevelSetting.location_id.in_(list(locs) or [-1])))}
    last_sale = {(loc, s): t for loc, s, t in db.execute(select(Order.location_id, OrderItem.sku_id, func.max(Order.paid_at)).join(Order, Order.id == OrderItem.order_id)
                                                     .where(Order.org_id == f.org_id, Order.paid_at < f.end, Order.payment_status.in_(analytics.RECOGNIZED),
                                                            Order.status != OrderStatus.CANCELLED, *loc_conditions(Order.location_id, f))
                                                     .group_by(Order.location_id, OrderItem.sku_id)).all()}
    last_in, last_out = _last(db, f, INBOUND, positive=True), _last(db, f, OUTBOUND, positive=False)
    lead, review, z = settings.replenish_lead_time_days, settings.replenish_review_days, settings.replenish_service_z
    now = f.end
    rows = []
    for b, code, name, cat in bal:
        loc = locs[b.location_id]
        key = (b.location_id, b.sku_id)
        available, position = b.on_hand - b.reserved, b.on_hand - b.reserved + b.in_transit
        branch = loc.type == LocationType.BRANCH
        fc, demand, basis = None, None, "not_a_sales_location"
        if branch:
            pts = series.get(key)
            if pts:
                fc = forecast(series_for(pts, first.get(key), hf)[1])
                demand, basis = (fc["daily"], "forecast") if fc["daily"] is not None else (fc["avg_daily"], "history_average_insufficient_data")
            else:
                demand, basis = 0.0, "no_sales_in_history"
        cover = None if not demand else round(position / demand, 1)
        lvl = levels.get(key)
        risk, reorder, excess = None, 0, 0
        if branch:
            if demand and available <= 0:
                risk = "out_of_stock"
            elif demand:
                risk = "high" if cover < lead else "medium" if cover < lead + review else "low"
            else:
                risk = "no_demand"
            if demand:
                safety = z * (fc["sigma"] or 0) * math.sqrt(lead) if fc and fc["sigma"] is not None else 0.0
                target = math.ceil(demand * (lead + review) + safety)
                if lvl and lvl.max_level is not None:
                    target = min(target, lvl.max_level)
                reorder = max(0, target - position)
                if risk == "low" and not (lvl and position < lvl.reorder_point):
                    reorder = 0
            elif lvl and position < lvl.reorder_point:
                reorder = (lvl.max_level or lvl.reorder_point) - position
        over_reason = None
        if lvl and lvl.max_level is not None and b.on_hand > lvl.max_level:
            excess, over_reason = b.on_hand - lvl.max_level, "above_configured_max_level"
        if branch and demand and cover is not None and cover > settings.overstock_cover_days:
            e = int(position - demand * settings.overstock_cover_days)
            if e > excess:
                excess, over_reason = e, f"cover_above_{settings.overstock_cover_days}_days"
        ls, li, lo = last_sale.get(key), last_in.get(key), last_out.get(key)
        idle_ref = ls if branch else lo
        dead = b.on_hand > 0 and (_days_since(idle_ref, now) is None or _days_since(idle_ref, now) >= settings.dead_stock_days) and \
            (_days_since(li, now) is None or _days_since(li, now) >= settings.dead_stock_days)
        rows.append({
            "location_id": loc.id, "location_code": loc.code, "location_type": loc.type.value, "sku_id": b.sku_id, "sku_code": code,
            "product_name": name, "category_id": cat, "on_hand": b.on_hand, "reserved": b.reserved, "available": available,
            "in_transit": b.in_transit, "daily_demand": round(demand, 3) if demand is not None else None, "demand_basis": basis,
            "forecast_confidence": fc["confidence"] if fc else None, "cover_days": cover, "stockout_risk": risk,
            "reorder_point": lvl.reorder_point if lvl else None, "max_level": lvl.max_level if lvl else None,
            "recommended_replenishment": int(reorder), "overstock_units": max(0, int(excess)), "overstock_reason": over_reason,
            "dead_stock": dead, "days_since_last_sale": _days_since(ls, now), "days_since_last_inbound": _days_since(li, now),
            "days_since_last_outbound": _days_since(lo, now),
        })
    assumptions = {"lead_time_days": lead, "review_days": review, "service_z": z, "overstock_cover_days": settings.overstock_cover_days,
                   "dead_stock_days": settings.dead_stock_days, "history_days": settings.forecast_history_days,
                   "aging_note": "Batch ages are not recorded; aging uses days since the last inbound / outbound ledger movement."}
    return rows, assumptions


def inventory_version(db: Session, org_id: int) -> tuple:
    """Changes whenever anything inventory_rows reads changes: balances (every change is a ledger movement), stock-level
    settings, locations, SKU / product labels, and orders / refunds (analytics.data_version, added by analytics.cached)."""
    return tuple(db.execute(select(
        select(func.max(InventoryMovement.id)).where(InventoryMovement.org_id == org_id).scalar_subquery(),
        select(func.concat(func.max(StockLevelSetting.updated_at), "/", func.count()))     # count: a deleted setting
        .where(StockLevelSetting.org_id == org_id).scalar_subquery(),
        select(func.max(Location.updated_at)).where(Location.org_id == org_id).scalar_subquery(),
        select(func.max(Sku.updated_at)).where(Sku.org_id == org_id).scalar_subquery(),
        select(func.max(Product.updated_at)).where(Product.org_id == org_id).scalar_subquery(),
    )).one())


def cached_inventory_rows(db: Session, user, f: Filters) -> tuple[list[dict], dict]:
    """inventory_rows through the per-user, per-scope report cache: paging, flags and search over the same data reuse one
    computation (rows are never mutated by callers)."""
    return analytics.cached("intel_inventory_rows", db, user, f, inventory_version(db, f.org_id), lambda: inventory_rows(db, f))


def inventory_summary(rows: list[dict]) -> dict:
    return {"sku_locations": len(rows), "out_of_stock": sum(r["stockout_risk"] == "out_of_stock" for r in rows),
            "high_risk": sum(r["stockout_risk"] == "high" for r in rows), "medium_risk": sum(r["stockout_risk"] == "medium" for r in rows),
            "overstocked": sum(r["overstock_units"] > 0 for r in rows), "dead_stock": sum(r["dead_stock"] for r in rows),
            "needs_replenishment": sum(r["recommended_replenishment"] > 0 for r in rows),
            "aging": _aging_buckets(rows)}


def _aging_buckets(rows: list[dict]) -> dict:
    out = {"0-30": 0, "31-60": 0, "61-90": 0, "90+": 0, "never_received": 0}
    for r in rows:
        if r["on_hand"] <= 0:
            continue
        d = r["days_since_last_inbound"]
        out["never_received" if d is None else "0-30" if d <= 30 else "31-60" if d <= 60 else "61-90" if d <= 90 else "90+"] += r["on_hand"]
    return out


def redistribution(rows: list[dict]) -> list[dict]:
    """Branch-to-branch suggestions within the caller's scope: surplus (stock beyond lead+review demand, available only)
    at one branch toward a branch at risk of stockout for the same SKU. Advice only; transfers are created by people."""
    lead, review = settings.replenish_lead_time_days, settings.replenish_review_days
    by_sku: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        if r["location_type"] == "branch":
            by_sku[r["sku_id"]].append(r)
    out = []
    for sku, rs in by_sku.items():
        donors = []
        for r in rs:
            keep = math.ceil((r["daily_demand"] or 0) * (lead + review))
            surplus = min(r["available"], r["available"] + r["in_transit"] - keep)
            if surplus > 0 and (r["overstock_units"] > 0 or not r["daily_demand"]) and r["available"] > 0:
                donors.append([r, surplus])
        needs = sorted([r for r in rs if r["stockout_risk"] in ("out_of_stock", "high") and r["recommended_replenishment"] > 0],
                       key=lambda r: (r["cover_days"] or 0))
        for need in needs:
            want = need["recommended_replenishment"]
            for d in sorted(donors, key=lambda d: -d[1]):
                if want <= 0 or d[1] <= 0 or d[0]["location_id"] == need["location_id"]:
                    continue
                q = min(want, d[1])
                d[1] -= q
                want -= q
                out.append({"sku_id": sku, "sku_code": need["sku_code"], "product_name": need["product_name"], "quantity": int(q),
                            "from_location_id": d[0]["location_id"], "from_code": d[0]["location_code"], "to_location_id": need["location_id"],
                            "to_code": need["location_code"], "from_cover_days": d[0]["cover_days"], "to_cover_days": need["cover_days"],
                            "to_daily_demand": need["daily_demand"], "from_available": d[0]["available"],
                            "reason": f"{need['location_code']} has {need['cover_days'] if need['cover_days'] is not None else 0} days of cover "
                                      f"(lead time {lead} days); {d[0]['location_code']} holds stock beyond {lead + review} days of its expected demand."})
    return sorted(out, key=lambda r: (r["to_cover_days"] or 0, -r["quantity"]))


def movement_analytics(db: Session, f: Filters) -> dict:
    cond = [InventoryMovement.org_id == f.org_id, InventoryMovement.created_at >= f.start, InventoryMovement.created_at < f.end,
            *loc_conditions(InventoryMovement.location_id, f)]
    by_type = db.execute(select(InventoryMovement.type, func.count(InventoryMovement.id),
                                func.coalesce(func.sum(InventoryMovement.on_hand_delta).filter(InventoryMovement.on_hand_delta > 0), 0),
                                func.coalesce(func.sum(InventoryMovement.on_hand_delta).filter(InventoryMovement.on_hand_delta < 0), 0))
                         .where(*cond).group_by(InventoryMovement.type)).all()
    wk = func.date(func.date_trunc("week", func.timezone(f.tz, InventoryMovement.created_at))).label("w")
    weekly = db.execute(select(wk, func.coalesce(func.sum(InventoryMovement.on_hand_delta).filter(InventoryMovement.on_hand_delta > 0), 0),
                               func.coalesce(func.sum(InventoryMovement.on_hand_delta).filter(InventoryMovement.on_hand_delta < 0), 0))
                        .where(*cond).group_by(wk).order_by(wk)).all()
    return {"by_type": [{"type": t.value, "movements": n, "units_in": int(i), "units_out": int(-o)} for t, n, i, o in by_type],
            "weekly": [{"week": w, "units_in": int(i), "units_out": int(-o)} for w, i, o in weekly],
            "unusual": unusual_movements(db, f)}


def unusual_movements(db: Session, f: Filters) -> list[dict]:
    """Loss-type movements (adjustments, transit damage / shortage) in the period that are large against the same
    SKU's own history (|delta| > mean + 3 sd of the previous 180 days, and at least 5 units). Flags for review only."""
    hist_start = f.start - timedelta(days=180)
    hist = db.execute(select(InventoryMovement.sku_id, InventoryMovement.type, func.avg(func.abs(InventoryMovement.on_hand_delta)),
                             func.coalesce(func.stddev_samp(func.abs(InventoryMovement.on_hand_delta)), 0), func.count())
                      .where(InventoryMovement.org_id == f.org_id, InventoryMovement.type.in_(LOSS), InventoryMovement.created_at >= hist_start,
                             InventoryMovement.created_at < f.start, *loc_conditions(InventoryMovement.location_id, f))
                      .group_by(InventoryMovement.sku_id, InventoryMovement.type)).all()
    stats = {(s, t): (float(a), float(sd), n) for s, t, a, sd, n in hist}
    cur = db.execute(select(InventoryMovement, Sku.code, Location.code).join(Sku, Sku.id == InventoryMovement.sku_id)
                     .join(Location, Location.id == InventoryMovement.location_id)
                     .where(InventoryMovement.org_id == f.org_id, InventoryMovement.type.in_(LOSS), InventoryMovement.created_at >= f.start,
                            InventoryMovement.created_at < f.end, InventoryMovement.on_hand_delta < 0,
                            *loc_conditions(InventoryMovement.location_id, f))).all()
    out = []
    for m, code, lcode in cur:
        size = abs(m.on_hand_delta)
        mean, sd, n = stats.get((m.sku_id, m.type), (0.0, 0.0, 0))
        limit = mean + 3 * sd if n >= 3 else 0
        if size >= 5 and (n < 3 or size > limit):
            out.append({"movement_id": m.id, "type": m.type.value, "sku_id": m.sku_id, "sku_code": code, "location_code": lcode, "units": size,
                        "created_at": m.created_at, "history_movements": n, "history_mean_units": round(mean, 1),
                        "basis": "no comparable history (fewer than 3 earlier movements)" if n < 3 else f"above mean + 3 sd ({limit:.1f} units)"})
    return sorted(out, key=lambda r: -r["units"])[:50]


# --- sales changes (declining products, revenue explanation) --------------------------------------------------------

def product_changes(db: Session, f: Filters, min_prev_units: int = 5, limit: int = 20) -> list[dict]:
    def units(ff: Filters) -> dict:
        return {s: (int(u), money(v)) for s, u, v in db.execute(select(OrderItem.sku_id, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total))
                                                                 .join(Order, Order.id == OrderItem.order_id).where(*recognized(ff))
                                                                 .group_by(OrderItem.sku_id)).all()}
    cur, prev = units(f), units(f.previous())
    names = _labels(db, "sku", list(set(cur) | set(prev)))
    out = []
    for sku, (pu, pv) in prev.items():
        cu, cv = cur.get(sku, (0, Decimal(0)))
        ch = pct_change(cu, pu)
        if pu >= min_prev_units and ch is not None and ch <= -30:
            out.append({"sku_id": sku, "sku_code": names.get(sku, ("?", ""))[0], "product_name": names.get(sku, ("", "?"))[1], "previous_units": pu,
                        "current_units": cu, "units_change_pct": ch, "previous_sales": pv, "current_sales": money(cv)})
    return sorted(out, key=lambda r: r["units_change_pct"])[:limit]


def revenue_explanation(db: Session, f: Filters) -> list[dict]:
    """Splits the change in gross sales into order-count and average-order-value effects, plus the largest branch and
    category contributions. Arithmetic decomposition of recorded sales, not a causal claim."""
    out = []
    cur = {t["currency"]: t for t in analytics.sales_summary(db, f)["totals"]}
    prev = {t["currency"]: t for t in analytics.sales_summary(db, f.previous())["totals"]}
    for c in sorted(set(cur) | set(prev)):
        a, b = cur.get(c, {}), prev.get(c, {})
        n1, n0 = a.get("paid_orders", 0), b.get("paid_orders", 0)
        g1, g0 = a.get("gross_sales", Decimal(0)), b.get("gross_sales", Decimal(0))
        aov1 = g1 / n1 if n1 else Decimal(0)
        aov0 = g0 / n0 if n0 else Decimal(0)
        branches = {r["location_id"]: r for r in analytics.sales_by_location(db, f)}
        pb = {r["location_id"]: r for r in analytics.sales_by_location(db, f.previous())}
        bdelta = sorted([{"location_id": k, "code": r["code"], "change": money(r["gross_sales"] - pb.get(k, {}).get("gross_sales", Decimal(0)))}
                         for k, r in branches.items()], key=lambda r: r["change"])
        cats = {r["category_id"]: r for r in analytics.sales_by_category(db, f) if r["currency"] == c}
        pc = {r["category_id"]: r for r in analytics.sales_by_category(db, f.previous()) if r["currency"] == c}
        cdelta = sorted([{"category_id": k, "category": (cats.get(k) or pc.get(k))["category"],
                          "change": money(cats.get(k, {}).get("item_sales", Decimal(0)) - pc.get(k, {}).get("item_sales", Decimal(0)))}
                         for k in set(cats) | set(pc)], key=lambda r: r["change"])
        out.append({"currency": c, "gross_sales": money(g1), "previous_gross_sales": money(g0), "change": money(g1 - g0),
                    "change_pct": pct_change(g1, g0), "order_count_effect": money((n1 - n0) * aov0), "order_value_effect": money(n1 * (aov1 - aov0)),
                    "paid_orders": n1, "previous_paid_orders": n0, "average_order_value": money(aov1), "previous_average_order_value": money(aov0),
                    "largest_branch_decreases": [r for r in bdelta if r["change"] < 0][:3],
                    "largest_branch_increases": [r for r in reversed(bdelta) if r["change"] > 0][:3],
                    "largest_category_decreases": [r for r in cdelta if r["change"] < 0][:3],
                    "largest_category_increases": [r for r in reversed(cdelta) if r["change"] > 0][:3]})
    return out


# --- executive dashboard -------------------------------------------------------------------------------------------

def granularity(f: Filters) -> str:
    days = (f.date_to - f.date_from).days + 1
    return "day" if days <= 62 else "week" if days <= 200 else "month"


def _week(col, f: Filters):
    return func.date(func.date_trunc("week", func.timezone(f.tz, col)))


def executive(db: Session, user: User, f: Filters) -> dict:
    from app.core.permissions import Perm, has_permission
    cur, prev = analytics.sales_summary(db, f), analytics.sales_summary(db, f.previous())
    ptot = {t["currency"]: t for t in prev["totals"]}
    kpis = []
    for t in cur["totals"]:
        p = ptot.get(t["currency"], {})
        kpis.append({**t, "previous": {k: p.get(k) for k in ("gross_sales", "refunds", "net_sales", "paid_orders", "average_order_value")},
                     "change_pct": {k: pct_change(t[k], p.get(k)) for k in ("gross_sales", "refunds", "net_sales", "paid_orders", "average_order_value")}})
    placed = [Order.org_id == f.org_id, Order.created_at >= f.start, Order.created_at < f.end, *loc_conditions(Order.location_id, f)]
    pending_by_method = db.execute(select(Order.payment_method, func.count(Order.id), func.coalesce(func.sum(Order.grand_total), 0))
                                   .where(*placed, Order.status != OrderStatus.CANCELLED, Order.payment_status.in_(analytics.UNPAID))
                                   .group_by(Order.payment_method)).all()
    wk = _week(Order.created_at, f).label("w")
    cancel_trend = db.execute(select(wk, func.count(Order.id), func.count(Order.id).filter(Order.status == OrderStatus.CANCELLED))
                              .where(*placed).group_by(wk).order_by(wk)).all()
    rwk = _week(ReturnRequest.created_at, f).label("w")
    ret_scope = [ReturnRequest.org_id == f.org_id, ReturnRequest.created_at >= f.start, ReturnRequest.created_at < f.end,
                 *loc_conditions(ReturnRequest.location_id, f)]
    ret_trend = db.execute(select(rwk, func.count(ReturnRequest.id)).where(*ret_scope).group_by(rwk).order_by(rwk)).all()
    cats, pcats = analytics.sales_by_category(db, f), {(r["category_id"], r["currency"]): r for r in analytics.sales_by_category(db, f.previous())}
    for r in cats:
        r["change_pct"] = pct_change(r["item_sales"], pcats.get((r["category_id"], r["currency"]), {}).get("item_sales"))
    branches = analytics.sales_by_location(db, f)
    pbr = {r["location_id"]: r for r in analytics.sales_by_location(db, f.previous())}
    for r in branches:
        r["change_pct"] = pct_change(r["gross_sales"], pbr.get(r["location_id"], {}).get("gross_sales"))
    subs = None
    if has_permission(user.role, Perm.SUBSCRIPTIONS_READ):
        from app.api.v1.subscriptions import summary as sub_summary
        subs = sub_summary(days=min(366, (f.date_to - f.date_from).days + 1), db=db, user=user)
    return {
        "period": {"date_from": f.date_from, "date_to": f.date_to, "previous_from": f.previous().date_from, "previous_to": f.previous().date_to},
        "kpis": kpis, "orders_placed": cur["orders_placed"], "previous_orders_placed": prev["orders_placed"],
        "cancelled_orders": cur["cancelled_orders"], "cancellation_rate_pct": round(cur["cancelled_orders"] * 100 / cur["orders_placed"], 1) if cur["orders_placed"] else None,
        "unpaid_order_value": cur["unpaid_order_value"],
        "payment_methods": {"confirmed": cur["by_payment_method"],
                            "pending": [{"method": m.value, "orders": n, "amount": money(a)} for m, n, a in pending_by_method]},
        "trend": analytics.sales_trend(db, f, granularity(f)),
        "branches": branches, "categories": cats, "top_products": analytics.top_products(db, f, limit=10)["items"],
        "declining_products": product_changes(db, f, limit=10),
        "cancellation_trend": [{"week": w, "placed": n, "cancelled": c} for w, n, c in cancel_trend],
        "return_trend": [{"week": w, "returns": n} for w, n in ret_trend],
        "subscriptions": subs,
        "unavailable": {"margin": analytics.UNAVAILABLE["profit"]},
    }


# --- customer intelligence (aggregates only) ---------------------------------------------------------------------------

def _suppress(n: int) -> int | None:
    return n if n >= settings.customer_min_group else None


def customer_intelligence(db: Session, f: Filters) -> dict:
    scope = [Order.org_id == f.org_id, Order.payment_status.in_(analytics.RECOGNIZED), Order.status != OrderStatus.CANCELLED,
             Order.paid_at < f.end, *loc_conditions(Order.location_id, f)]
    rows = db.execute(select(Order.customer_id, Order.paid_at).where(*scope).order_by(Order.customer_id, Order.paid_at)).all()
    by_c: dict[int, list[datetime]] = defaultdict(list)
    for c, t in rows:
        by_c[c].append(t)
    in_period = {c: [t for t in ts if t >= f.start] for c, ts in by_c.items()}
    active = {c for c, ts in in_period.items() if ts}
    new = {c for c in active if by_c[c][0] >= f.start}
    freq = {"1": 0, "2": 0, "3-5": 0, "6+": 0}
    for c in active:
        n = len(in_period[c])
        freq["1" if n == 1 else "2" if n == 2 else "3-5" if n <= 5 else "6+"] += 1
    gaps = [(b - a).total_seconds() / 86400 for ts in by_c.values() for a, b in zip(ts, ts[1:], strict=False)]
    end = f.end
    seg = {"new": 0, "loyal": 0, "active": 0, "at_risk": 0, "lapsed": 0}
    for ts in by_c.values():
        since = (end - ts[-1]).days
        if (end - ts[0]).days <= 30:
            seg["new"] += 1
        elif since <= 30:
            seg["loyal" if len(ts) >= 4 else "active"] += 1
        elif since <= 90:
            seg["at_risk"] += 1
        else:
            seg["lapsed"] += 1
    cohorts = _cohorts(by_c, f)
    from app.models import CustomerSubscription, SubPaymentStatus, SubscriptionPayment
    subscribed = set(db.scalars(select(distinct(SubscriptionPayment.customer_id)).where(
        SubscriptionPayment.org_id == f.org_id, SubscriptionPayment.status == SubPaymentStatus.CAPTURED, SubscriptionPayment.captured_at < f.end)))
    new_members = set(db.scalars(select(distinct(CustomerSubscription.customer_id)).where(
        CustomerSubscription.org_id == f.org_id, CustomerSubscription.started_at >= f.start, CustomerSubscription.started_at < f.end)))
    return {
        "customers_with_orders_all_time": len(by_c), "active_customers": len(active), "new_customers": len(new),
        "returning_customers": len(active - new),
        "repeat_rate_pct": round(sum(1 for c in active if len(in_period[c]) >= 2) * 100 / len(active), 1) if active else None,
        "orders_per_active_customer": round(sum(len(in_period[c]) for c in active) / len(active), 2) if active else None,
        "avg_days_between_orders": round(sum(gaps) / len(gaps), 1) if gaps else None,
        "frequency_distribution": {k: _suppress(v) for k, v in freq.items()},
        "segments": {k: _suppress(v) for k, v in seg.items()},
        "segment_definitions": {"new": "first recognized order within the last 30 days", "loyal": "4+ orders and ordered in the last 30 days",
                                "active": "ordered in the last 30 days", "at_risk": "last order 31-90 days ago", "lapsed": "last order over 90 days ago"},
        "cohorts": cohorts,
        "subscriptions": {"active_buyers_who_are_members": _suppress(len(active & subscribed)),
                          "member_share_of_active_buyers_pct": round(len(active & subscribed) * 100 / len(active), 1) if active else None,
                          "new_memberships_in_period": len(new_members),
                          "buyers_who_became_members_pct": round(len(new_members & active) * 100 / len(active), 1) if active else None},
        "affinity": product_affinity(db, f),
        "feedback": feedback_trends(db, f),
        "privacy": f"Aggregates only; groups of fewer than {settings.customer_min_group} customers are shown as suppressed (null).",
    }


def _cohorts(by_c: dict, f: Filters) -> list[dict]:
    def month(d: datetime) -> date:
        return date(d.year, d.month, 1)

    def add(m: date, k: int) -> date:
        y, mo = divmod(m.month - 1 + k, 12)
        return date(m.year + y, mo + 1, 1)
    last = month(f.end - timedelta(seconds=1))
    groups: dict[date, list[set]] = {}
    for ts in by_c.values():
        m0 = month(ts[0])
        if m0 < add(last, -5):
            continue
        months = {month(t) for t in ts}
        groups.setdefault(m0, []).append(months)
    out = []
    for m0 in sorted(groups):
        members = groups[m0]
        row = {"cohort": m0, "customers": _suppress(len(members)), "retained_pct": {}}
        for k in (1, 2, 3):
            mk = add(m0, k)
            if mk > last or len(members) < settings.customer_min_group:
                row["retained_pct"][str(k)] = None
            else:
                row["retained_pct"][str(k)] = round(sum(1 for ms in members if mk in ms) * 100 / len(members), 1)
        out.append(row)
    return out


def product_affinity(db: Session, f: Filters) -> dict:
    orders = db.execute(select(Order.id, Sku.product_id).join(OrderItem, OrderItem.order_id == Order.id).join(Sku, Sku.id == OrderItem.sku_id)
                        .where(*recognized(f))).all()
    baskets: dict[int, set] = defaultdict(set)
    for o, p in orders:
        baskets[o].add(p)
    n = len(baskets)
    if n < settings.affinity_min_orders:
        return {"available": False, "orders": n, "reason": f"Needs at least {settings.affinity_min_orders} recognized orders in the period.", "pairs": []}
    single: dict[int, int] = defaultdict(int)
    pair: dict[tuple, int] = defaultdict(int)
    for items in baskets.values():
        s = sorted(items)
        for a in s:
            single[a] += 1
        for i, a in enumerate(s):
            for b in s[i + 1:]:
                pair[(a, b)] += 1
    names = _labels(db, "product", list(single))
    pairs = []
    for (a, b), k in pair.items():
        if k < settings.affinity_min_pair_orders:
            continue
        lift = (k / n) / ((single[a] / n) * (single[b] / n))
        pairs.append({"product_a": names[a][0], "product_b": names[b][0], "orders_together": k, "support_pct": round(k * 100 / n, 1),
                      "confidence_a_to_b_pct": round(k * 100 / single[a], 1), "lift": round(lift, 2)})
    pairs.sort(key=lambda p: (-p["lift"], -p["orders_together"]))
    return {"available": True, "orders": n, "pairs": pairs[:20],
            "reason": None if pairs else f"No product pair was bought together in {settings.affinity_min_pair_orders}+ orders."}


def feedback_trends(db: Session, f: Filters) -> dict:
    m = func.date(func.date_trunc("month", func.timezone(f.tz, ProductReview.created_at))).label("m")
    reviews = db.execute(select(m, func.count(ProductReview.id), func.avg(ProductReview.rating),
                                func.count(ProductReview.id).filter(ProductReview.rating >= 4), func.count(ProductReview.id).filter(ProductReview.rating <= 2))
                         .where(ProductReview.org_id == f.org_id, ProductReview.status == ReviewStatus.PUBLISHED, ProductReview.created_at < f.end,
                                ProductReview.created_at >= f.end - timedelta(days=365)).group_by(m).order_by(m)).all()
    fm = func.date(func.date_trunc("month", func.timezone(f.tz, OrderFeedback.created_at))).label("m")
    fb = db.execute(select(fm, func.count(OrderFeedback.id), func.avg(OrderFeedback.rating)).join(Order, Order.id == OrderFeedback.order_id)
                    .where(OrderFeedback.org_id == f.org_id, OrderFeedback.kind == FeedbackKind.FEEDBACK, OrderFeedback.created_at < f.end,
                           OrderFeedback.created_at >= f.end - timedelta(days=365), *loc_conditions(Order.location_id, f)).group_by(fm).order_by(fm)).all()
    return {"reviews_monthly": [{"month": d, "reviews": n, "avg_rating": round(float(a), 2), "positive": p, "negative": ng} for d, n, a, p, ng in reviews],
            "order_feedback_monthly": [{"month": d, "responses": n, "avg_rating": round(float(a), 2) if a is not None else None} for d, n, a in fb],
            "sentiment_basis": "Rating-based: 4-5 stars positive, 3 neutral, 1-2 negative. Review text is not analysed."}


# --- returns & refund intelligence -------------------------------------------------------------------------------------

def returns_intelligence(db: Session, f: Filters) -> dict:
    rscope = [ReturnRequest.org_id == f.org_id, ReturnRequest.created_at >= f.start, ReturnRequest.created_at < f.end,
              ReturnRequest.status.not_in(DEAD_RETURN), *loc_conditions(ReturnRequest.location_id, f)]
    sold = {s: (int(u), c, n, cat) for s, c, n, cat, u in db.execute(
        select(OrderItem.sku_id, Sku.code, Product.name, Product.category_id, func.sum(OrderItem.quantity)).join(Order, Order.id == OrderItem.order_id)
        .join(Sku, Sku.id == OrderItem.sku_id).join(Product, Product.id == Sku.product_id).where(*recognized(f))
        .group_by(OrderItem.sku_id, Sku.code, Product.name, Product.category_id)).all()}
    returned = db.execute(select(ReturnItem.sku_id, ReturnItem.sku_code, ReturnItem.product_name, func.sum(ReturnItem.quantity), func.sum(ReturnItem.accepted_quantity))
                          .join(ReturnRequest, ReturnRequest.id == ReturnItem.return_id).where(*rscope)
                          .group_by(ReturnItem.sku_id, ReturnItem.sku_code, ReturnItem.product_name)).all()
    ratings = {pid: (float(a), n) for pid, a, n in db.execute(select(ProductReview.product_id, func.avg(ProductReview.rating), func.count())
                                                                .where(ProductReview.org_id == f.org_id, ProductReview.status == ReviewStatus.PUBLISHED)
                                                                .group_by(ProductReview.product_id)).all()}
    sku_product = dict(db.execute(select(Sku.id, Sku.product_id).where(Sku.id.in_([r[0] for r in returned] + list(sold) or [-1]))).all())
    products = []
    for sid, code, name, q, acc in returned:
        units = sold.get(sid, (0,))[0]
        rate = round(int(q) * 100 / units, 1) if units else None
        avg = ratings.get(sku_product.get(sid))
        products.append({"sku_id": sid, "sku_code": code, "product_name": name, "returned_units": int(q), "accepted_units": int(acc or 0),
                         "units_sold": units, "return_rate_pct": rate, "rate_reliable": units >= settings.return_rate_min_units,
                         "avg_rating": round(avg[0], 2) if avg else None, "reviews": avg[1] if avg else 0})
    products.sort(key=lambda r: (-(r["return_rate_pct"] or 0), -r["returned_units"]))
    quality = []
    for p in products:
        if p["rate_reliable"] and p["return_rate_pct"] is not None and p["return_rate_pct"] >= settings.return_rate_alert_pct:
            quality.append({**p, "signal": f"return rate {p['return_rate_pct']}% (threshold {settings.return_rate_alert_pct}%)"})
    names = _labels(db, "product", [pid for pid, (a, n) in ratings.items() if n >= 3 and a <= 2.5])
    for pid, (a, n) in ratings.items():
        if n >= 3 and a <= 2.5:
            quality.append({"product_id": pid, "product_name": names.get(pid, ("?",))[0], "avg_rating": round(a, 2), "reviews": n,
                            "signal": f"average rating {a:.1f} from {n} reviews"})
    reasons = dict(db.execute(select(ReturnRequest.reason, func.count()).where(*rscope).group_by(ReturnRequest.reason)).all())
    cat_returned = db.execute(select(Product.category_id, func.coalesce(Category.name, literal("Uncategorized")), func.sum(ReturnItem.quantity))
                              .select_from(ReturnItem).join(ReturnRequest, ReturnRequest.id == ReturnItem.return_id).join(Sku, Sku.id == ReturnItem.sku_id)
                              .join(Product, Product.id == Sku.product_id).outerjoin(Category, Category.id == Product.category_id).where(*rscope)
                              .group_by(Product.category_id, Category.name)).all()
    cat_sold: dict = defaultdict(int)
    for u, _code, _name, cat in sold.values():
        cat_sold[cat] += u
    categories = [{"category_id": c, "category": n, "returned_units": int(q), "units_sold": cat_sold.get(c, 0),
                   "return_rate_pct": round(int(q) * 100 / cat_sold[c], 1) if cat_sold.get(c) else None} for c, n, q in cat_returned]
    br_ret = db.execute(select(ReturnRequest.location_id, Location.code, func.count(distinct(ReturnRequest.id)), func.sum(ReturnItem.quantity))
                        .join(ReturnItem, ReturnItem.return_id == ReturnRequest.id).join(Location, Location.id == ReturnRequest.location_id)
                        .where(*rscope).group_by(ReturnRequest.location_id, Location.code)).all()
    br_sold = dict(db.execute(select(Order.location_id, func.sum(OrderItem.quantity)).join(Order, Order.id == OrderItem.order_id)
                              .where(*recognized(f)).group_by(Order.location_id)).all())
    branches = [{"location_id": loc, "code": c, "returns": n, "returned_units": int(q), "units_sold": int(br_sold.get(loc, 0) or 0),
                 "return_rate_pct": round(int(q) * 100 / int(br_sold[loc]), 1) if br_sold.get(loc) else None} for loc, c, n, q in br_ret]
    # refunds: confirmed = provider-processed refund requests + recorded cash return refunds; pending listed separately
    oscope = select(Order.id).where(Order.org_id == f.org_id, *loc_conditions(Order.location_id, f))
    confirmed_online = db.execute(select(RefundRequest.currency, func.count(), func.sum(RefundRequest.amount_minor),
                                         func.avg(func.extract("epoch", RefundRequest.processed_at - RefundRequest.created_at)))
                                  .where(RefundRequest.org_id == f.org_id, RefundRequest.status == RefundStatus.PROCESSED, RefundRequest.processed_at >= f.start,
                                         RefundRequest.processed_at < f.end, RefundRequest.order_id.in_(oscope)).group_by(RefundRequest.currency)).all()
    confirmed_cash = db.execute(select(ReturnRequest.currency, func.count(), func.sum(ReturnRequest.items_refund_minor + ReturnRequest.shipping_refund_minor))
                                .where(ReturnRequest.org_id == f.org_id, ReturnRequest.refund_method == "cash_offline", ReturnRequest.status == ReturnStatus.REFUNDED,
                                       ReturnRequest.refunded_at >= f.start, ReturnRequest.refunded_at < f.end, *loc_conditions(ReturnRequest.location_id, f))
                                .group_by(ReturnRequest.currency)).all()
    pending = db.execute(select(RefundRequest.status, RefundRequest.currency, func.count(), func.sum(RefundRequest.amount_minor))
                         .where(RefundRequest.org_id == f.org_id, RefundRequest.status.in_([RefundStatus.REQUESTED, RefundStatus.PENDING]),
                                RefundRequest.order_id.in_(oscope)).group_by(RefundRequest.status, RefundRequest.currency)).all()
    awaiting = db.execute(select(ReturnRequest.currency, func.count(), func.sum(ReturnRequest.items_refund_minor + ReturnRequest.shipping_refund_minor))
                          .where(ReturnRequest.org_id == f.org_id, ReturnRequest.status == ReturnStatus.INSPECTED, *loc_conditions(ReturnRequest.location_id, f))
                          .group_by(ReturnRequest.currency)).all()
    times = db.execute(select(func.count(), func.avg(func.extract("epoch", ReturnRequest.refunded_at - ReturnRequest.created_at)),
                              func.percentile_cont(0.5).within_group(func.extract("epoch", ReturnRequest.refunded_at - ReturnRequest.created_at)))
                       .where(ReturnRequest.org_id == f.org_id, ReturnRequest.status == ReturnStatus.REFUNDED, ReturnRequest.refunded_at >= f.start,
                              ReturnRequest.refunded_at < f.end, *loc_conditions(ReturnRequest.location_id, f))).one()
    cwk = _week(OrderFeedback.created_at, f).label("w")
    complaints = [OrderFeedback.org_id == f.org_id, OrderFeedback.kind == FeedbackKind.COMPLAINT, OrderFeedback.order_id.in_(oscope)]
    ctrend = db.execute(select(cwk, func.count()).where(*complaints, OrderFeedback.created_at >= f.start, OrderFeedback.created_at < f.end)
                        .group_by(cwk).order_by(cwk)).all()
    ccat = dict(db.execute(select(OrderFeedback.category, func.count()).where(*complaints, OrderFeedback.created_at >= f.start,
                                                                             OrderFeedback.created_at < f.end).group_by(OrderFeedback.category)).all())
    dist = dict(db.execute(select(ProductReview.rating, func.count()).where(ProductReview.org_id == f.org_id, ProductReview.status == ReviewStatus.PUBLISHED,
                                                                           ProductReview.created_at >= f.start, ProductReview.created_at < f.end)
                           .group_by(ProductReview.rating)).all())
    hours = lambda s: round(float(s) / 3600, 1) if s is not None else None  # noqa: E731
    return {
        "returns": sum(reasons.values()), "returned_units": sum(p["returned_units"] for p in products),
        "products": products[:100], "quality_signals": quality, "reasons": reasons, "categories": categories, "branches": branches,
        "refunds": {
            "confirmed": [{"source": "provider_refund", "currency": c, "count": n, "amount_minor": int(a or 0), "avg_hours_to_confirm": hours(t)}
                          for c, n, a, t in confirmed_online]
                         + [{"source": "cash_return_refund", "currency": c, "count": n, "amount_minor": int(a or 0), "avg_hours_to_confirm": None}
                            for c, n, a in confirmed_cash],
            "pending_provider": [{"status": s.value, "currency": c, "count": n, "amount_minor": int(a or 0)} for s, c, n, a in pending],
            "awaiting_refund_after_inspection": [{"currency": c, "count": n, "amount_minor": int(a or 0)} for c, n, a in awaiting],
            "return_to_refund_hours": {"refunded_returns": times[0], "average": hours(times[1]), "median": hours(times[2])},
            "definition": "Confirmed = provider-processed refunds (all order refunds) plus cash refunds recorded for returns. Pending and awaiting refunds are excluded.",
        },
        "complaints": {"weekly": [{"week": w, "complaints": n} for w, n in ctrend], "by_category": ccat},
        "reviews": {"distribution": {str(k): dist.get(k, 0) for k in range(1, 6)},
                    "count": sum(dist.values()), "avg_rating": round(sum(k * v for k, v in dist.items()) / sum(dist.values()), 2) if dist else None},
        "thresholds": {"return_rate_alert_pct": settings.return_rate_alert_pct, "min_units_for_rate": settings.return_rate_min_units},
    }


# --- subscription analytics ------------------------------------------------------------------------------------------

def subscription_trends(db: Session, f: Filters) -> dict:
    from app.models import CustomerSubscription, SubPaymentStatus, SubscriptionEvent, SubscriptionPayment, SubscriptionRefund
    m = lambda col: func.date(func.date_trunc("month", func.timezone(f.tz, col)))  # noqa: E731
    since = f.end - timedelta(days=365)
    pays = db.execute(select(m(SubscriptionPayment.captured_at).label("m"), SubscriptionPayment.kind, SubscriptionPayment.currency, func.count(),
                             func.sum(SubscriptionPayment.amount_minor))
                      .where(SubscriptionPayment.org_id == f.org_id, SubscriptionPayment.status == SubPaymentStatus.CAPTURED,
                             SubscriptionPayment.captured_at >= since, SubscriptionPayment.captured_at < f.end)
                      .group_by("m", SubscriptionPayment.kind, SubscriptionPayment.currency).order_by("m")).all()
    refunds = dict(db.execute(select(m(SubscriptionRefund.processed_at).label("m"), func.sum(SubscriptionRefund.amount_minor))
                              .where(SubscriptionRefund.org_id == f.org_id, SubscriptionRefund.status == "processed",
                                     SubscriptionRefund.processed_at >= since, SubscriptionRefund.processed_at < f.end).group_by("m")).all())
    ends = dict(db.execute(select(m(SubscriptionEvent.created_at).label("m"), func.count()).where(
        SubscriptionEvent.org_id == f.org_id, SubscriptionEvent.event.in_(["expired", "cancelled"]), SubscriptionEvent.created_at >= since,
        SubscriptionEvent.created_at < f.end).group_by("m")).all())
    months: dict = defaultdict(lambda: {"new": 0, "renewals": 0, "captured_minor": 0, "refunded_minor": 0, "ended": 0, "currency": None})
    for mo, kind, cur, n, a in pays:
        r = months[mo]
        r["new" if kind == "initial" else "renewals"] += n
        r["captured_minor"] += int(a or 0)
        r["currency"] = cur
    for mo, a in refunds.items():
        months[mo]["refunded_minor"] += int(a or 0)
    for mo, n in ends.items():
        months[mo]["ended"] += n
    plans = db.execute(select(CustomerSubscription.plan_name, CustomerSubscription.duration_months, func.count()).where(
        CustomerSubscription.org_id == f.org_id, CustomerSubscription.started_at >= f.start, CustomerSubscription.started_at < f.end)
        .group_by(CustomerSubscription.plan_name, CustomerSubscription.duration_months)).all()
    return {"monthly": [{"month": k, **v, "net_minor": v["captured_minor"] - v["refunded_minor"]} for k, v in sorted(months.items())],
            "new_by_plan": [{"plan_name": p, "duration_months": d, "started": n} for p, d, n in plans],
            "definitions": {"captured_minor": "Captured (provider-verified) membership payments", "refunded_minor": "Provider-confirmed membership refunds",
                            "ended": "Memberships that expired or were cancelled"}}

