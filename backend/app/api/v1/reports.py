"""Phase 7C reporting endpoints (/reports/...). All aggregation lives in services.analytics; scope is enforced
server-side from the caller (organization + assigned regions/locations); filters can only narrow it."""
from datetime import date

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.commerce import _tx, money_json
from app.core.db import get_db
from app.core.deps import get_current_user, require_permission
from app.core.permissions import Perm, has_permission
from app.models import ReportExport, User
from app.schemas import (
    BranchDetailOut, CategorySalesOut, ExportIn, ExportLinkOut, ExportOut, LocationSalesOut, ProductPageOut, SalesSummaryOut,
    SalesTrendOut, SlowMovingPageOut, UnavailableMetricOut,
)
from app.services import analytics, exports
from app.services.transfers import TransferError

router = APIRouter(prefix="/reports", tags=["reports"])
DEFINITIONS = {
    "gross_sales": "Sum of order totals (incl. tax and delivery fee) of orders with verified payment that are not cancelled, by payment date",
    "refunds": "Provider-confirmed (or cash) refunds processed in the period on those orders",
    "net_sales": "Gross sales minus refunds",
    "average_order_value": "Gross sales / paid orders",
    "unpaid_order_value": "Totals of active orders placed in the period whose payment is not yet verified (excluded from sales)",
}


class F:
    """Common query filters (dates are local business days in `tz`)."""

    def __init__(self, date_from: date | None = None, date_to: date | None = None, tz: str | None = Query(None, max_length=64),
                 region_id: int | None = None, location_id: int | None = None, channel: str | None = None):
        self.args = (date_from, date_to, tz, region_id, location_id, channel)


def _resolve(db: Session, user: User, q: F) -> analytics.Filters:
    with _tx(db):
        f = analytics.resolve(db, user, *q.args)
    return f


def _period(f: analytics.Filters) -> dict:
    return {"date_from": f.date_from, "date_to": f.date_to, "timezone": f.tz}


def sales_user(user: User = Depends(require_permission(Perm.REPORTS_SALES))) -> User:
    return user


@router.get("/sales/summary", response_model=SalesSummaryOut)
def sales_summary(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    data = analytics.cached("summary", db, user, f, (), lambda: analytics.sales_summary(db, f))
    return {**data, "period": _period(f), "definitions": DEFINITIONS}


@router.get("/sales/trend", response_model=SalesTrendOut)
def sales_trend(granularity: str = Query("day", pattern="^(day|week|month)$"), q: F = Depends(), db: Session = Depends(get_db),
                user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    return {**analytics.cached("trend", db, user, f, (granularity,), lambda: analytics.sales_trend(db, f, granularity)), "period": _period(f)}


@router.get("/sales/branches", response_model=list[LocationSalesOut])
def sales_by_branch(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    return analytics.cached("branches", db, user, f, (), lambda: analytics.sales_by_location(db, f, "branch"))


@router.get("/sales/regions", response_model=list[LocationSalesOut])
def sales_by_region(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    return analytics.cached("regions", db, user, f, (), lambda: analytics.sales_by_location(db, f, "region"))


@router.get("/sales/categories", response_model=list[CategorySalesOut])
def sales_by_category(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    return analytics.cached("categories", db, user, f, (), lambda: analytics.sales_by_category(db, f))


@router.get("/sales/branches/{location_id}", response_model=BranchDetailOut)
def branch_detail(location_id: int, q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    args = list(q.args)
    args[4] = location_id
    with _tx(db):
        f = analytics.resolve(db, user, *args)
    rows = analytics.sales_by_location(db, f, "branch")
    if not rows:
        raise TransferError(404, "Not a branch")
    return {"period": _period(f), "branch": rows[0], "top_categories": analytics.sales_by_category(db, f)[:5],
            "top_skus": analytics.top_products(db, f, limit=5)["items"], "stock": analytics.stock_availability(db, f),
            "open_order_exceptions": analytics.open_order_exceptions(db, f)}


@router.get("/products/top", response_model=ProductPageOut)
def top_products(sort: str = Query("revenue", pattern="^(revenue|units)$"), limit: int = Query(20, ge=1, le=200), offset: int = Query(0, ge=0),
                 q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    return analytics.top_products(db, f, sort, limit, offset)


@router.get("/products/slow-moving", response_model=SlowMovingPageOut)
def slow_moving(max_units: int = Query(0, ge=0, le=100000), limit: int = Query(20, ge=1, le=200), offset: int = Query(0, ge=0),
                q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    return analytics.slow_moving(db, f, max_units, limit, offset)


@router.get("/products/{sku_id}/movement")
def sku_movement(sku_id: int, q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(sales_user)):
    f = _resolve(db, user, q)
    return money_json(analytics.sku_movement(db, f, sku_id))


@router.get("/unavailable", response_model=list[UnavailableMetricOut])
def unavailable(user: User = Depends(sales_user)):
    """Metrics deliberately not computed, with the data each one depends on."""
    return [{"metric": k, "reason": v} for k, v in analytics.UNAVAILABLE.items()]


@router.get("/finance/summary")
def finance_summary(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_READ))):
    f = _resolve(db, user, q)
    return money_json({"period": _period(f), **analytics.financial_summary(
        db, f, see_recon=has_permission(user.role, Perm.RECONCILIATION_MANAGE), see_invoices=has_permission(user.role, Perm.INVOICES_READ))})


@router.get("/operations/summary")
def operations_summary(q: F = Depends(), db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REPORTS_OPERATIONS))):
    f = _resolve(db, user, q)
    return money_json({"period": _period(f), **analytics.operations(db, user, f)})   # live data: not cached


# --- exports ---------------------------------------------------------------------------------------------------------

def any_report_user(user: User = Depends(get_current_user)) -> User:
    if not any(has_permission(user.role, p) for p in (Perm.REPORTS_SALES, Perm.PAYMENTS_READ)):
        raise TransferError(403, "Insufficient permissions")
    return user


@router.post("/exports", response_model=ExportOut, status_code=202)
def request_export(body: ExportIn, db: Session = Depends(get_db), user: User = Depends(any_report_user)):
    with _tx(db):
        job = exports.request_export(db, user, body.report_type, body.format, body.model_dump(mode="json", exclude={"report_type", "format"}))
    return job


@router.get("/exports", response_model=list[ExportOut])
def list_exports(limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = Depends(any_report_user)):
    return db.scalars(select(ReportExport).where(ReportExport.org_id == user.org_id, ReportExport.requested_by == user.id)
                      .order_by(ReportExport.id.desc()).limit(limit).offset(offset)).all()


def _own(db: Session, user: User, export_id: int) -> ReportExport:
    job = db.scalar(select(ReportExport).where(ReportExport.id == export_id, ReportExport.org_id == user.org_id,
                                               ReportExport.requested_by == user.id))
    if job is None:
        raise TransferError(404, "Export not found")
    return job


@router.get("/exports/{export_id}", response_model=ExportOut)
def export_status(export_id: int, db: Session = Depends(get_db), user: User = Depends(any_report_user)):
    return _own(db, user, export_id)


@router.post("/exports/{export_id}/link", response_model=ExportLinkOut)
def export_link(export_id: int, db: Session = Depends(get_db), user: User = Depends(any_report_user)):
    job = _own(db, user, export_id)
    if not has_permission(user.role, exports.REPORTS[job.report_type][0]):
        raise TransferError(403, "Insufficient permissions")
    if job.status != "done":
        raise TransferError(409, "The export is not ready")
    token, exp = exports.link_token(job, user.id)
    return {"url": f"/api/v1/reports/exports/{job.id}/download?token={token}", "expires_at": exp}


MEDIA = {"csv": "text/csv; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "pdf": "application/pdf"}


@router.get("/exports/{export_id}/download")
def export_download(export_id: int, token: str = Query(..., max_length=200), db: Session = Depends(get_db),
                    user: User = Depends(any_report_user)):
    with _tx(db):
        job, path = exports.check_download(db, user, export_id, token)
    if not path.exists():
        raise TransferError(410, "This export file is no longer available")
    return FileResponse(path, media_type=MEDIA[job.format], filename=f"dealsmart-{job.report_type}-{job.id}.{job.format}",
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
