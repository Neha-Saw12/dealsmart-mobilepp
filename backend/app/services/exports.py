"""Phase 7C report exports: async jobs (transactional outbox), streamed CSV / XLSX, PDF summary.

* Permission is checked when the job is created AND when it runs AND at download (a revoked role cannot download).
* Rows are streamed from PostgreSQL (`yield_per`) straight to a temp file: no full result set in memory.
* Every text cell is neutralized against spreadsheet formula injection (OWASP: prefix = + - @ TAB CR with ').
* Files live under settings.export_dir with random names, expire after EXPORT_TTL_HOURS and are only served through
  an authenticated request that also carries a short-lived HMAC link token.
"""
import csv
import hashlib
import hmac
import os
import secrets
import time
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.permissions import Perm, has_permission
from app.models import (
    ExportStatus, Location, Order, OrderItem, PaymentTransaction, Product, RefundRequest, ReportExport, Sku, User,
)
from app.models.common import utcnow
from app.services import analytics, audit, outbox
from app.services.transfers import TransferError

TOPIC_EXPORT = "report.export"
REPORTS: dict[str, tuple[Perm, tuple[str, ...]]] = {
    "sales_orders": (Perm.REPORTS_SALES, ("csv", "xlsx")),
    "sales_by_product": (Perm.REPORTS_SALES, ("csv", "xlsx")),
    "sales_by_branch": (Perm.REPORTS_SALES, ("csv", "xlsx")),
    "sales_summary": (Perm.REPORTS_SALES, ("pdf",)),
    "payments": (Perm.PAYMENTS_READ, ("csv", "xlsx")),
    "refunds": (Perm.PAYMENTS_READ, ("csv", "xlsx")),
}
DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(v):
    """Numbers stay numbers; text that a spreadsheet could execute is prefixed with an apostrophe."""
    if v is None:
        return ""
    if isinstance(v, (int, Decimal)) and not isinstance(v, bool):
        return v
    s = str(v)
    return "'" + s if s.startswith(DANGEROUS) else s


def export_dir() -> Path:
    d = Path(settings.export_dir)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


# --- jobs --------------------------------------------------------------------------------------------------------

def request_export(db: Session, user: User, report_type: str, fmt: str, params: dict) -> ReportExport:
    if report_type not in REPORTS:
        raise TransferError(422, "Unknown report")
    perm, formats = REPORTS[report_type]
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")
    if fmt not in formats:
        raise TransferError(422, f"{report_type} is available as {', '.join(formats)}")
    # validates dates / scope now (422/404 before queueing); scope is re-resolved from the user at run time
    analytics.resolve(db, user, _d(params.get("date_from")), _d(params.get("date_to")), params.get("tz"),
                      params.get("region_id"), params.get("location_id"))
    db.execute(select(User.id).where(User.id == user.id).with_for_update())   # serialize this user's requests
    active = db.scalar(select(func.count(ReportExport.id)).where(
        ReportExport.requested_by == user.id, ReportExport.status.in_([ExportStatus.QUEUED, ExportStatus.RUNNING])))
    if active >= settings.export_max_active_per_user:
        raise TransferError(429, "Too many exports in progress; wait for one to finish")
    job = ReportExport(org_id=user.org_id, requested_by=user.id, report_type=report_type, format=fmt, status=ExportStatus.QUEUED,
                       params={k: params.get(k) for k in ("date_from", "date_to", "tz", "region_id", "location_id")})
    db.add(job)
    db.flush()
    outbox.enqueue_unique(db, user.org_id, TOPIC_EXPORT, f"export:{job.id}", {"export_id": job.id})
    audit.record(db, user, user.org_id, "report.export_requested", "report_export", job.id, data={"type": report_type, "format": fmt, **job.params})
    return job


def _d(v) -> date | None:
    return date.fromisoformat(v) if isinstance(v, str) and v else v


def handle_export_event(db: Session, org_id: int, payload: dict) -> None:
    """Outbox handler. Claims the job once (row lock + status), so several workers never generate it twice."""
    job = db.scalar(select(ReportExport).where(ReportExport.id == payload["export_id"]).with_for_update(skip_locked=True))
    if job is None or job.status != ExportStatus.QUEUED:
        return
    user = db.get(User, job.requested_by)
    perm, _ = REPORTS[job.report_type]
    job.status, job.started_at = ExportStatus.RUNNING, utcnow()
    if user is None or not user.is_active or not has_permission(user.role, perm):
        job.status, job.error, job.finished_at = ExportStatus.FAILED, "Requester no longer has access", utcnow()
        return
    name = f"{secrets.token_hex(16)}.{job.format}"
    path = export_dir() / name
    try:
        p = job.params
        f = analytics.resolve(db, user, _d(p.get("date_from")), _d(p.get("date_to")), p.get("tz"), p.get("region_id"), p.get("location_id"))
        if job.format == "pdf":
            n = _write_pdf(db, f, path)
        else:
            header, rows = _rows(db, job.report_type, f)
            n = (_write_csv if job.format == "csv" else _write_xlsx)(path, header, rows)
    except Exception as e:  # noqa: BLE001 - recorded on the job; the worker transaction still commits the failure
        path.unlink(missing_ok=True)
        job.status, job.error, job.finished_at = ExportStatus.FAILED, str(getattr(e, "detail", e))[:500], utcnow()
        return
    os.chmod(path, 0o600)
    job.status, job.file_name, job.row_count, job.finished_at = ExportStatus.DONE, name, n, utcnow()
    job.expires_at = utcnow() + timedelta(hours=settings.export_ttl_hours)
    purge_expired(db)


def purge_expired(db: Session) -> int:
    n = 0
    for job in db.scalars(select(ReportExport).where(ReportExport.status == ExportStatus.DONE, ReportExport.expires_at < utcnow())):
        (export_dir() / job.file_name).unlink(missing_ok=True)
        job.status, n = ExportStatus.EXPIRED, n + 1
    return n


# --- row sources (streamed) ------------------------------------------------------------------------------------------

def _stream(db: Session, stmt):
    return db.execute(stmt.execution_options(yield_per=1000))


def _rows(db: Session, kind: str, f: analytics.Filters):
    tzname = f.tz
    if kind == "sales_orders":
        stmt = (select(Order.reference, func.timezone(tzname, Order.paid_at), Location.code, Order.fulfillment_type, Order.payment_method,
                       Order.payment_status, Order.status, Order.subtotal, Order.tax_total, Order.delivery_fee, Order.grand_total, Order.currency)
                .join(Location, Location.id == Order.location_id).where(*analytics.recognized(f)).order_by(Order.paid_at, Order.id))
        header = ["Order", f"Paid at ({tzname})", "Branch", "Fulfilment", "Payment method", "Payment status", "Order status", "Subtotal",
                  "Tax", "Delivery fee", "Total", "Currency"]
        return header, ([r[0], r[1].isoformat(sep=" ", timespec="seconds"), r[2], r[3].value, r[4].value, r[5].value, r[6].value, *r[7:]]
                        for r in _stream(db, stmt))
    if kind == "sales_by_product":
        stmt = (select(Sku.code, Product.name, Order.currency, func.sum(OrderItem.quantity), func.count(func.distinct(Order.id)),
                       func.sum(OrderItem.line_total))
                .select_from(OrderItem).join(Order, Order.id == OrderItem.order_id).join(Sku, Sku.id == OrderItem.sku_id)
                .join(Product, Product.id == Sku.product_id).where(*analytics.recognized(f))
                .group_by(Sku.code, Product.name, Order.currency).order_by(func.sum(OrderItem.line_total).desc()))
        return ["SKU", "Product", "Currency", "Units", "Orders", "Item sales"], (list(r) for r in _stream(db, stmt))
    if kind == "sales_by_branch":
        rows = analytics.sales_by_location(db, f, "branch")
        return (["Branch", "Name", "Currency", "Gross sales", "Paid orders", "Average order value", "Refunds", "Net sales", "Cancelled orders"],
                ([r["code"], r["name"], r["currency"] or "", r["gross_sales"], r["paid_orders"], r["average_order_value"], r["refunds"],
                  r["net_sales"], r["cancelled_orders"]] for r in rows))
    scope_orders = select(Order.id).where(Order.org_id == f.org_id, *analytics.loc_conditions(Order.location_id, f))
    if kind == "payments":
        stmt = (select(PaymentTransaction.provider_payment_id, Order.reference, PaymentTransaction.provider, PaymentTransaction.status,
                       PaymentTransaction.method, PaymentTransaction.amount_minor, PaymentTransaction.currency,
                       func.timezone(tzname, func.coalesce(PaymentTransaction.captured_at, PaymentTransaction.created_at)))
                .join(Order, Order.id == PaymentTransaction.order_id)
                .where(PaymentTransaction.org_id == f.org_id, PaymentTransaction.order_id.in_(scope_orders),
                       PaymentTransaction.created_at >= f.start, PaymentTransaction.created_at < f.end).order_by(PaymentTransaction.id))
        return (["Transaction", "Order", "Provider", "Status", "Method", "Amount", "Currency", f"Date ({tzname})"],
                ([r[0], r[1], r[2], r[3].value, r[4] or "", analytics.money(Decimal(r[5]) / 100), r[6], r[7].isoformat(sep=" ", timespec="seconds")]
                 for r in _stream(db, stmt)))
    if kind == "refunds":
        stmt = (select(RefundRequest.id, Order.reference, RefundRequest.status, RefundRequest.amount_minor, RefundRequest.currency,
                       RefundRequest.reason, RefundRequest.provider_refund_id, func.timezone(tzname, RefundRequest.created_at),
                       func.timezone(tzname, RefundRequest.processed_at))
                .join(Order, Order.id == RefundRequest.order_id)
                .where(RefundRequest.org_id == f.org_id, RefundRequest.order_id.in_(scope_orders),
                       RefundRequest.created_at >= f.start, RefundRequest.created_at < f.end).order_by(RefundRequest.id))
        return (["Refund", "Order", "Status", "Amount", "Currency", "Reason", "Provider refund", f"Requested ({tzname})", f"Processed ({tzname})"],
                ([r[0], r[1], r[2].value, analytics.money(Decimal(r[3]) / 100), r[4], r[5], r[6] or "",
                  r[7].isoformat(sep=" ", timespec="seconds"), r[8].isoformat(sep=" ", timespec="seconds") if r[8] else ""] for r in _stream(db, stmt)))
    raise TransferError(422, "Unknown report")


def _write_csv(path: Path, header, rows) -> int:
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([safe_cell(h) for h in header])
        for r in rows:
            n += 1
            if n > settings.export_max_rows:
                raise TransferError(422, f"Export exceeds {settings.export_max_rows} rows; narrow the date range")
            w.writerow([safe_cell(c) for c in r])
    return n


_ILLEGAL = dict.fromkeys(c for c in range(32) if c not in (9, 10, 13))


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _xml_row(idx: int, cells) -> str:
    out = [f'<row r="{idx}">']
    for j, v in enumerate(cells):
        ref = f"{_col(j)}{idx}"
        v = safe_cell(v)
        if isinstance(v, (int, Decimal)):
            out.append(f'<c r="{ref}"><v>{v}</v></c>')
        else:
            out.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(v).translate(_ILLEGAL))}</t></is></c>')
    out.append("</row>")
    return "".join(out)


def _write_xlsx(path: Path, header, rows) -> int:
    """Minimal Office Open XML workbook, rows streamed into the zip entry (no third-party dependency)."""
    n = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Report" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        with z.open("xl/worksheets/sheet1.xml", "w") as fh:
            fh.write(b'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>')
            fh.write(_xml_row(1, header).encode())
            for r in rows:
                n += 1
                if n > settings.export_max_rows:
                    raise TransferError(422, f"Export exceeds {settings.export_max_rows} rows; narrow the date range")
                fh.write(_xml_row(n + 1, r).encode())
            fh.write(b"</sheetData></worksheet>")
    return n


def _write_pdf(db: Session, f: analytics.Filters, path: Path) -> int:
    from app.services.pdf import text_pdf
    s = analytics.sales_summary(db, f)
    lines = [("DealsMart sales summary", 16), (f"{f.date_from} to {f.date_to} ({f.tz})", 10), ("", 10)]
    if not s["totals"]:
        lines.append(("No recognized sales in this period.", 10))
    for t in s["totals"]:
        c = t["currency"]
        lines += [(f"Gross sales: {c} {t['gross_sales']}", 11), (f"Refunds: {c} {t['refunds']}", 11), (f"Net sales: {c} {t['net_sales']}", 11),
                  (f"Paid orders: {t['paid_orders']}   Average order value: {c} {t['average_order_value'] or '-'}", 10),
                  (f"Tax collected: {c} {t['tax_collected']}   Delivery fees: {c} {t['delivery_fees']}", 10), ("", 10)]
    lines += [(f"Orders placed: {s['orders_placed']}   Cancelled: {s['cancelled_orders']}   Unpaid order value (excluded): {s['unpaid_order_value']}", 9),
              ("", 9), ("Definitions: gross = totals of orders with verified payment (cash recorded or provider-captured), not cancelled;", 8),
              ("refunds = provider-confirmed refunds processed in the period; net = gross - refunds. Profit is not available (no COGS).", 8)]
    path.write_bytes(text_pdf(lines, title="DealsMart sales summary"))
    return len(s["totals"])


# --- download links ------------------------------------------------------------------------------------------------

def link_token(job: ReportExport, user_id: int, exp: int | None = None) -> tuple[str, int]:
    exp = exp or int(time.time()) + settings.export_link_seconds
    sig = hmac.new(settings.jwt_secret.encode(), f"export:{job.id}:{user_id}:{exp}".encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}", exp


def check_download(db: Session, user: User, export_id: int, token: str) -> tuple[ReportExport, Path]:
    job = db.scalar(select(ReportExport).where(ReportExport.id == export_id, ReportExport.org_id == user.org_id,
                                               ReportExport.requested_by == user.id).with_for_update())
    if job is None:
        raise TransferError(404, "Export not found")
    if not has_permission(user.role, REPORTS[job.report_type][0]):
        raise TransferError(403, "Insufficient permissions")
    try:
        exp_s, sig = token.split(".")
        exp = int(exp_s)
    except ValueError:
        raise TransferError(403, "Invalid download link")
    if exp < time.time() or not hmac.compare_digest(sig, link_token(job, user.id, exp)[0].split(".")[1]):
        raise TransferError(403, "Download link expired; request a new one")
    if job.status != ExportStatus.DONE or job.expires_at is None or job.expires_at < utcnow():
        raise TransferError(410, "This export is not available (expired or not finished)")
    job.download_count += 1
    audit.record(db, user, user.org_id, "report.export_downloaded", "report_export", job.id)
    return job, export_dir() / job.file_name
