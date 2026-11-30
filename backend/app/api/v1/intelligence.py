"""AI analytics & BI endpoints (/intelligence/...). Aggregation lives in services.intelligence (on top of
services.analytics); the assistant in services.assistant. Scope = organization + the caller's assigned locations."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.commerce import _tx, money_json
from app.api.v1.reports import F, _resolve
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm, has_permission
from app.models import AiAnalysisLog, AiRecommendation, Location, LocationType, RecStatus, User
from app.services import analytics, assistant, intelligence
from app.services.transfers import TransferError

router = APIRouter(prefix="/intelligence", tags=["intelligence"])
READ = Depends(require_permission(Perm.ANALYTICS_READ))


def _inv_user(user: User = Depends(require_permission(Perm.ANALYTICS_READ))) -> User:
    if not has_permission(user.role, Perm.INVENTORY_READ):
        raise HTTPException(403, "Insufficient permissions")
    return user


def _call(db: Session, fn):
    with _tx(db):
        out = fn()
    return money_json(out)


@router.get("/executive")
def executive(q: F = Depends(), db: Session = Depends(get_db), user: User = READ):
    f = _resolve(db, user, q)
    return _call(db, lambda: analytics.cached("intel_exec", db, user, f, (), lambda: intelligence.executive(db, user, f)))


@router.get("/forecast")
def forecast(level: str = Query("sku", pattern="^(sku|product|category|branch)$"), measure: str = Query("units", pattern="^(units|revenue)$"),
             confidence: str | None = Query(None, pattern="^(high|medium|low|insufficient)$"),
             movement: str | None = Query(None, pattern="^(fast|medium|slow|no_sales)$"), q_text: str | None = Query(None, alias="q", max_length=100),
             limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), q: F = Depends(), db: Session = Depends(get_db), user: User = READ):
    f = _resolve(db, user, q)

    def run():
        out = intelligence.demand_forecast(db, f, level, measure)
        items = out["items"]
        if confidence:
            items = [i for i in items if i["confidence"] == confidence]
        if movement:
            items = [i for i in items if i["movement_class"] == movement]
        if q_text:
            items = [i for i in items if q_text.lower() in f"{i['label']} {i['sub_label'] or ''}".lower()]
        movement_counts: dict[str, int] = {}
        for i in out["items"]:
            movement_counts[i["movement_class"]] = movement_counts.get(i["movement_class"], 0) + 1
        return {**out, "total": len(items), "items": items[offset:offset + limit], "movement_counts": movement_counts, "limit": limit, "offset": offset}
    return _call(db, run)


@router.get("/forecast/{level}/{key}")
def forecast_detail(level: str, key: int, measure: str = Query("units", pattern="^(units|revenue)$"), q: F = Depends(),
                    db: Session = Depends(get_db), user: User = READ):
    if level not in intelligence.LEVELS:
        raise HTTPException(422, "level must be sku, product, category or branch")
    f = _resolve(db, user, q)
    return _call(db, lambda: intelligence.forecast_detail(db, f, level, key, measure))


@router.get("/inventory")
def inventory(flag: str | None = Query(None, pattern="^(stockout|overstock|dead|replenish)$"), location_type: str | None = Query(None, pattern="^(branch|warehouse)$"),
              q_text: str | None = Query(None, alias="q", max_length=100), limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
              q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(_inv_user)):
    f = _resolve(db, user, q)

    def run():
        rows, assumptions = intelligence.cached_inventory_rows(db, user, f)
        summary = intelligence.inventory_summary(rows)
        sel = rows
        if flag == "stockout":
            sel = sorted([r for r in rows if r["stockout_risk"] in ("out_of_stock", "high", "medium")], key=lambda r: (r["cover_days"] or 0))
        elif flag == "overstock":
            sel = sorted([r for r in rows if r["overstock_units"] > 0], key=lambda r: -r["overstock_units"])
        elif flag == "dead":
            sel = sorted([r for r in rows if r["dead_stock"]], key=lambda r: -r["on_hand"])
        elif flag == "replenish":
            sel = sorted([r for r in rows if r["recommended_replenishment"] > 0], key=lambda r: (r["cover_days"] or 0))
        else:
            sel = sorted(rows, key=lambda r: (r["location_code"], r["sku_code"]))
        if location_type:
            sel = [r for r in sel if r["location_type"] == location_type]
        if q_text:
            sel = [r for r in sel if q_text.lower() in f"{r['sku_code']} {r['product_name']}".lower()]
        capacity = None
        if has_permission(user.role, Perm.CAPACITY_READ):
            from app.services import alerts, capacity as cap
            capacity = []
            for loc in db.scalars(select(Location).where(Location.org_id == f.org_id, Location.is_active, Location.type == LocationType.WAREHOUSE,
                                                         *analytics.loc_conditions(Location.id, f)).order_by(Location.code)):
                capacity.append({"code": loc.code, "name": loc.name, **alerts.occupancy_dict(loc, cap.occupancy(db, loc))})
        return {"as_of": f.date_to, "summary": summary, "assumptions": assumptions, "total": len(sel), "items": sel[offset:offset + limit],
                "capacity": capacity, "limit": limit, "offset": offset}
    return _call(db, run)


@router.get("/inventory/redistribution")
def redistribution(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(_inv_user)):
    f = _resolve(db, user, q)

    def run():
        rows, assumptions = intelligence.cached_inventory_rows(db, user, f)
        return {"items": intelligence.redistribution(rows), "assumptions": assumptions,
                "note": "Suggestions only, limited to branches you can access. Create a transfer request to act on one."}
    return _call(db, run)


@router.get("/inventory/movements")
def movements(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(_inv_user)):
    f = _resolve(db, user, q)
    return _call(db, lambda: intelligence.movement_analytics(db, f))


@router.get("/customers")
def customers(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ANALYTICS_CUSTOMERS))):
    f = _resolve(db, user, q)
    return _call(db, lambda: intelligence.customer_intelligence(db, f))


@router.get("/returns")
def returns(q: F = Depends(), db: Session = Depends(get_db), user: User = READ):
    f = _resolve(db, user, q)
    return _call(db, lambda: intelligence.returns_intelligence(db, f))


@router.get("/subscriptions")
def subscriptions(q: F = Depends(), db: Session = Depends(get_db), user: User = READ):
    if not has_permission(user.role, Perm.SUBSCRIPTIONS_READ):
        raise HTTPException(403, "Insufficient permissions")
    f = _resolve(db, user, q)
    from app.api.v1.subscriptions import summary as sub_summary
    return _call(db, lambda: {**intelligence.subscription_trends(db, f),
                              "summary": sub_summary(days=min(366, (f.date_to - f.date_from).days + 1), db=db, user=user),
                              "scope_note": "Memberships are organization-wide (not tied to a branch)."})


# --- assistant ----------------------------------------------------------------------------------------------------------

AI = Depends(require_permission(Perm.AI_ASSISTANT))


class AnalyzeIn(BaseModel):
    focus: Literal["overview", "sales", "inventory", "returns", "customers"] = "overview"
    question: str | None = Field(None, max_length=500)


@router.get("/assistant/status")
def assistant_status(user: User = AI):
    return assistant.status()


@router.post("/assistant/analyze")
def analyze(body: AnalyzeIn, q: F = Depends(), db: Session = Depends(get_db), user: User = AI):
    f = _resolve(db, user, q)
    try:
        out = assistant.analyze(db, user, f, body.focus, body.question)
        db.commit()                       # the log is kept even when the question is refused
    except TransferError as e:
        db.rollback()
        raise HTTPException(e.status_code, e.detail)
    if out["status"] == "refused":
        raise HTTPException(422, {"message": out["message"], "log_id": out["log_id"]})
    return money_json(out)


@router.get("/assistant/logs")
def logs(limit: int = Query(50, ge=1, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = AI):
    """Own requests; auditors (audit:read) see the organization's log."""
    stmt = select(AiAnalysisLog).where(AiAnalysisLog.org_id == user.org_id)
    if not has_permission(user.role, Perm.AUDIT_READ):
        stmt = stmt.where(AiAnalysisLog.user_id == user.id)
    rows = db.scalars(stmt.order_by(AiAnalysisLog.id.desc()).limit(limit).offset(offset)).all()
    return [{"id": r.id, "user_id": r.user_id, "focus": r.focus, "question": r.question, "status": r.status, "provider": r.provider, "model": r.model,
             "prompt_version": r.prompt_version, "injection_flagged": r.injection_flagged, "latency_ms": r.latency_ms, "created_at": r.created_at,
             "evidence_items": len((r.evidence or {}).get("items", [])), "evidence": r.evidence, "response": r.response} for r in rows]


# --- recommendations ----------------------------------------------------------------------------------------------------

RECS = Depends(require_permission(Perm.AI_RECOMMENDATIONS))


class DecisionIn(BaseModel):
    status: Literal["acknowledged", "dismissed"]
    note: str | None = Field(None, max_length=500)


def rec_out(r: AiRecommendation) -> dict:
    return {"id": r.id, "kind": r.kind, "severity": r.severity, "title": r.title, "detail": r.detail, "suggested_action": r.suggested_action,
            "evidence": r.evidence, "location_id": r.location_id, "related_location_id": r.related_location_id, "source": r.source,
            "status": r.status.value, "decision_note": r.decision_note, "decided_at": r.decided_at, "created_at": r.created_at, "updated_at": r.updated_at}


@router.get("/recommendations")
def recommendations(status: str = Query("open", pattern="^(open|acknowledged|dismissed|all)$"), kind: str | None = Query(None, max_length=40),
                    limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db), user: User = RECS):
    stmt = select(AiRecommendation).where(AiRecommendation.org_id == user.org_id)
    if status != "all":
        stmt = stmt.where(AiRecommendation.status == RecStatus(status))
    if kind:
        stmt = stmt.where(AiRecommendation.kind == kind)
    allowed = assistant._scope(db, user)
    rows = [r for r in db.scalars(stmt.order_by(AiRecommendation.id.desc()).limit(2000)) if assistant.visible(r, allowed)]
    order = {"high": 0, "medium": 1, "low": 2}
    rows.sort(key=lambda r: (order.get(r.severity, 3), -r.id))
    return money_json([rec_out(r) for r in rows[:limit]])


@router.post("/recommendations/generate")
def generate(q: F = Depends(), db: Session = Depends(get_db), user: User = RECS):
    f = _resolve(db, user, q)
    return _call(db, lambda: assistant.generate(db, user, f))


@router.post("/recommendations/{rec_id}/decision")
def decide(rec_id: int, body: DecisionIn, db: Session = Depends(get_db), user: User = RECS):
    return _call(db, lambda: rec_out(assistant.decide(db, user, rec_id, body.status, body.note)))
