"""Phase 7B invoices and credit notes.

* Seller identity comes from the configured BillingProfile; nothing (GSTIN, legal name, tax rates) is invented.
* Lines, tax and totals are copied from the order's checkout snapshot (the same Decimal pricing the customer paid).
* Numbers are gap-free per org / series / Indian financial year, allocated under a row lock (concurrency-safe).
* Issued documents are immutable (append-only trigger); corrections are credit notes against the invoice.
"""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.permissions import Perm, has_permission
from app.models import (
    BillingProfile, Customer, Invoice, InvoiceItem, InvoiceKind, InvoiceSequence, Order, OrderStatus, PaymentStatus,
    RefundRequest, RefundStatus, User,
)
from app.models.common import utcnow
from app.services import audit
from app.services.payments import from_minor, to_minor
from app.services.transfers import TransferError

IST = ZoneInfo("Asia/Kolkata")
INVOICEABLE = (PaymentStatus.PAID, PaymentStatus.PARTIALLY_REFUNDED, PaymentStatus.REFUND_PENDING)


def fiscal_year(ts: datetime) -> str:
    d = ts.astimezone(IST)
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def next_number(db: Session, org_id: int, series: str, prefix: str, ts: datetime) -> str:
    fy = fiscal_year(ts)
    db.execute(pg_insert(InvoiceSequence).values(org_id=org_id, series=series, fiscal_year=fy, last_number=0)
               .on_conflict_do_nothing(constraint="uq_invoice_sequence"))
    seq = db.scalar(select(InvoiceSequence).where(InvoiceSequence.org_id == org_id, InvoiceSequence.series == series,
                                                  InvoiceSequence.fiscal_year == fy).with_for_update()
                    .execution_options(populate_existing=True))
    seq.last_number += 1
    return f"{prefix}/{fy}/{seq.last_number:06d}"


def _profile(db: Session, org_id: int) -> BillingProfile:
    p = db.scalar(select(BillingProfile).where(BillingProfile.org_id == org_id))
    if p is None:
        raise TransferError(422, "Configure the business identity (legal name, address) for invoices first")
    return p


def _seller(p: BillingProfile) -> dict:
    return {"legal_name": p.legal_name, "address": p.address, "state": p.state, "gstin": p.gstin}


def _breakdown(items: list[InvoiceItem], incl: bool) -> list[dict]:
    out: dict[str, dict] = {}
    for i in items:
        if i.tax_rate_pct is None:
            continue
        b = out.setdefault(str(Decimal(i.tax_rate_pct)), {"rate_pct": str(Decimal(i.tax_rate_pct)), "taxable": Decimal(0), "tax": Decimal(0)})
        b["taxable"] += Decimal(i.line_subtotal) - (Decimal(i.line_tax) if incl else 0)
        b["tax"] += Decimal(i.line_tax)
    return [{**b, "taxable": str(b["taxable"]), "tax": str(b["tax"])} for b in out.values()]


def issue_invoice(db: Session, user: User, order_id: int) -> Invoice:
    from app.services.commerce import get_order
    if not has_permission(user.role, Perm.INVOICES_ISSUE):
        raise TransferError(403, "Insufficient permissions")
    o = get_order(db, user, order_id, lock=True)
    existing = db.scalar(select(Invoice).where(Invoice.order_id == o.id, Invoice.kind == InvoiceKind.INVOICE))
    if existing is not None:
        return existing        # one invoice per order; never re-issued or edited
    if o.status == OrderStatus.CANCELLED or o.payment_status not in INVOICEABLE:
        raise TransferError(409, "Invoices are issued for paid, active orders")
    p = _profile(db, o.org_id)
    c = db.get(Customer, o.customer_id)
    now = utcnow()
    items = [InvoiceItem(sku_code=i.sku_code, description=i.product_name, quantity=i.quantity, unit_price=i.unit_price,
                         tax_rate_pct=i.tax_rate_pct, line_subtotal=i.line_subtotal, line_tax=i.line_tax, line_total=i.line_total)
             for i in o.items]
    if o.delivery_fee:
        items.append(InvoiceItem(sku_code="DELIVERY", description="Delivery charge", quantity=1, unit_price=o.delivery_fee,
                                 tax_rate_pct=None, line_subtotal=o.delivery_fee, line_tax=Decimal(0), line_total=o.delivery_fee))
    inv = Invoice(org_id=o.org_id, order_id=o.id, customer_id=o.customer_id, location_id=o.location_id, kind=InvoiceKind.INVOICE,
                  number=next_number(db, o.org_id, "INV", p.invoice_prefix, now), issued_at=now, issued_by=user.id,
                  seller=_seller(p), buyer={"name": c.full_name, "email": c.email, "phone": c.phone, "address": o.delivery_address,
                                            "order_reference": o.reference},
                  prices_include_tax=o.prices_include_tax, currency=o.currency, subtotal=o.subtotal, tax_total=o.tax_total,
                  delivery_fee=o.delivery_fee, grand_total=o.grand_total, tax_breakdown=_breakdown(items, o.prices_include_tax),
                  payment_reference=o.payment_reference, items=items)
    db.add(inv)
    db.flush()
    audit.record(db, user, o.org_id, "invoice.issued", "invoice", inv.id, location_id=o.location_id,
                 data={"number": inv.number, "order": o.reference, "grand_total": str(inv.grand_total)})
    return inv


def issue_credit_note(db: Session, user: User, invoice_id: int, refund_id: int) -> Invoice:
    """Credit note for a provider-confirmed refund against an issued invoice."""
    if not has_permission(user.role, Perm.INVOICES_ISSUE):
        raise TransferError(403, "Insufficient permissions")
    inv = get_invoice(db, user, invoice_id)
    if inv.kind != InvoiceKind.INVOICE:
        raise TransferError(409, "Credit notes are issued against invoices")
    from app.services.commerce import get_order
    get_order(db, user, inv.order_id, lock=True)   # serialize with other documents of this order
    existing = db.scalar(select(Invoice).where(Invoice.refund_request_id == refund_id))
    if existing is not None:
        return existing
    r = db.scalar(select(RefundRequest).where(RefundRequest.id == refund_id, RefundRequest.order_id == inv.order_id))
    if r is None or r.status != RefundStatus.PROCESSED:
        raise TransferError(409, "Credit notes need a refund the provider has confirmed")
    p = _profile(db, inv.org_id)
    amount = from_minor(r.amount_minor)
    if r.amount_minor == to_minor(Decimal(inv.grand_total)):
        items = [InvoiceItem(**{k: getattr(i, k) for k in ("sku_code", "description", "quantity", "unit_price", "tax_rate_pct",
                                                          "line_subtotal", "line_tax", "line_total")}) for i in inv.items]
        sub, tax, fee, note = inv.subtotal, inv.tax_total, inv.delivery_fee, f"Full refund against {inv.number}"
        breakdown = inv.tax_breakdown
    else:
        items = [InvoiceItem(sku_code="REFUND", description=f"Partial refund against {inv.number}", quantity=1, unit_price=amount,
                             tax_rate_pct=None, line_subtotal=amount, line_tax=Decimal(0), line_total=amount)]
        sub, tax, fee, breakdown = amount, Decimal(0), Decimal(0), []
        note = "Partial refund: tax is not apportioned automatically; finance must confirm the tax adjustment"
    now = utcnow()
    cn = Invoice(org_id=inv.org_id, order_id=inv.order_id, customer_id=inv.customer_id, location_id=inv.location_id,
                 kind=InvoiceKind.CREDIT_NOTE, number=next_number(db, inv.org_id, "CN", p.credit_note_prefix, now),
                 original_invoice_id=inv.id, refund_request_id=r.id, issued_at=now, issued_by=user.id, seller=_seller(p),
                 buyer=inv.buyer, prices_include_tax=inv.prices_include_tax, currency=inv.currency, subtotal=sub, tax_total=tax,
                 delivery_fee=fee, grand_total=amount, tax_breakdown=breakdown, payment_reference=r.provider_refund_id, note=note,
                 items=items)
    db.add(cn)
    db.flush()
    audit.record(db, user, inv.org_id, "invoice.credit_note", "invoice", cn.id, location_id=inv.location_id,
                 data={"number": cn.number, "invoice": inv.number, "amount": str(amount)})
    return cn


def visible_invoices_stmt(db: Session, user: User):
    from app.services.commerce import visible_orders_stmt
    return select(Invoice).where(Invoice.org_id == user.org_id,
                                 Invoice.order_id.in_(visible_orders_stmt(db, user).with_only_columns(Order.id)))


def get_invoice(db: Session, user: User, invoice_id: int) -> Invoice:
    inv = db.scalar(visible_invoices_stmt(db, user).where(Invoice.id == invoice_id))
    if inv is None:
        raise TransferError(404, "Invoice not found")
    return inv


def customer_invoice(db: Session, c: Customer, invoice_id: int) -> Invoice:
    inv = db.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.customer_id == c.id, Invoice.org_id == c.org_id))
    if inv is None:
        raise TransferError(404, "Invoice not found")
    return inv


def render_pdf(inv: Invoice) -> bytes:
    from app.services.pdf import text_pdf
    title = "TAX INVOICE" if inv.kind == InvoiceKind.INVOICE else "CREDIT NOTE"
    s, b = inv.seller, inv.buyer
    lines = [(title, 16), (f"{inv.number}    Date: {inv.issued_at.astimezone(IST):%d %b %Y}", 10), ("", 10),
             (f"Seller: {s['legal_name']}", 10), (s["address"], 9), (f"State: {s['state']}" + (f"    GSTIN: {s['gstin']}" if s.get("gstin") else ""), 9),
             ("", 10), (f"Bill to: {b.get('name')}", 10), (f"Order: {b.get('order_reference')}", 9)]
    if b.get("address"):
        a = b["address"]
        lines.append((", ".join(str(a.get(k)) for k in ("line1", "line2", "city", "state", "postal_code") if a.get(k)), 9))
    lines += [("", 10), (f"{'Item':<34}{'Qty':>5}{'Price':>12}{'Tax%':>7}{'Tax':>11}{'Total':>13}", 9)]
    for i in inv.items:
        rate = f"{Decimal(i.tax_rate_pct):.2f}" if i.tax_rate_pct is not None else "-"
        lines.append((f"{(i.sku_code + ' ' + i.description)[:33]:<34}{i.quantity:>5}{Decimal(i.unit_price):>12.2f}{rate:>7}"
                      f"{Decimal(i.line_tax):>11.2f}{Decimal(i.line_total):>13.2f}", 9))
    lines += [("", 10), (f"Prices {'include' if inv.prices_include_tax else 'exclude'} tax", 9)]
    for t in inv.tax_breakdown:
        lines.append((f"Tax @ {t['rate_pct']}%: taxable {inv.currency} {t['taxable']}  tax {inv.currency} {t['tax']}", 9))
    lines += [(f"Subtotal: {inv.currency} {Decimal(inv.subtotal):.2f}", 10), (f"Tax: {inv.currency} {Decimal(inv.tax_total):.2f}", 10),
              (f"Delivery: {inv.currency} {Decimal(inv.delivery_fee):.2f}", 10), (f"Total: {inv.currency} {Decimal(inv.grand_total):.2f}", 12)]
    if inv.payment_reference:
        lines.append((f"Payment reference: {inv.payment_reference}", 9))
    if inv.note:
        lines.append((inv.note, 9))
    return text_pdf(lines, title=f"{title} {inv.number}")
