"""Phase 7C: sales analytics, financial / operations reports and exports. Real PostgreSQL + Razorpay stub."""
import csv
import io
import threading
import zipfile
from datetime import datetime, UTC
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.permissions import Role
from app.models import InventoryBalance, Order, Product, ReportExport, Sku
from app.services import analytics, outbox

from .fake_razorpay import FakeRazorpay
from .test_commerce import H, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_payments import API, drain, online_order, pay_shop, paid_order, rzp, send_webhook, start  # noqa: F401
from .test_transfers import bal, env  # noqa: F401

R = f"{API}/reports"


@pytest.fixture(autouse=True)
def clear_report_cache(tmp_path, monkeypatch):
    analytics._cache.clear()
    monkeypatch.setattr(settings, "export_dir", str(tmp_path / "exports"))
    yield


def cash_order(client, w, c, sku, qty, key):
    fill_cart(client, w, c, [(sku, qty)])
    o = place(client, c, key).json()
    adv = lambda **b: client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.br_admin), json=b)  # noqa: E731
    for to in ("confirmed", "picking"):
        assert adv(to=to).status_code == 200
    assert adv(to="packed", picks=[{"sku_id": sku, "quantity": qty}]).status_code == 200
    assert adv(to="ready_for_dispatch").status_code == 200
    r = client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.br_admin), json={"amount": o["grand_total"], "reference": f"CB-{key}"})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def sales(pay_shop, client, db):
    """o1 online paid 2 x s1 (2.10); o2 online unpaid (1.05, excluded); o3 cash paid 1 x s2."""
    w = pay_shop
    w.o1 = paid_order(client, w, w.c1, "order-key-0001")
    w.o2 = online_order(client, w, w.c2, "order-key-0002", qty=1)
    w.c3 = customer(client, "kavya@example.com")
    w.o3 = cash_order(client, w, w.c3, w.s2, 1, "order-key-0003")
    w.o3_total = Decimal(w.o3["grand_total"])
    return w


def summary(client, w, user=None, **q):
    r = client.get(f"{R}/sales/summary", headers=w.h(user or w.super), params=q)
    assert r.status_code == 200, r.text
    return r.json()


def inr(s):
    return next((t for t in s["totals"] if t["currency"] == "INR"), None)


# 1-5: definitions --------------------------------------------------------------------------------------------------------

def test_gross_net_refunds_pending_and_duplicates(client, sales, db):
    w = sales
    t = inr(summary(client, w))
    gross = Decimal("2.10") + w.o3_total
    assert Decimal(t["gross_sales"]) == gross and t["paid_orders"] == 2                      # 1 gross; 4 pending o2 excluded
    assert Decimal(t["average_order_value"]) == (gross / 2).quantize(Decimal("0.01"))
    assert Decimal(summary(client, w)["unpaid_order_value"]) == Decimal("1.05")
    assert client.post(f"{API}/payments/orders/{w.o1['id']}/refunds", headers=w.h(w.fin, "rf-key-0001"),
                       json={"amount": "1.00", "reason": "Damaged"}).json()["status"] == "processed"
    analytics._cache.clear()
    t = inr(summary(client, w))
    assert Decimal(t["refunds"]) == Decimal("1.00") and Decimal(t["net_sales"]) == gross - Decimal("1.00")   # 2, 3
    assert Decimal(t["gross_sales"]) == gross                                                # refund does not rewrite gross
    # 5: a duplicate capture (second payment on the same provider order) and repeated webhooks never add sales
    att = db.scalar(select(Order).where(Order.id == w.o1["id"]))
    from app.models import PaymentAttempt
    prov = db.scalar(select(PaymentAttempt.provider_order_id).where(PaymentAttempt.order_id == att.id))
    dup = w.rzp.pay(prov)
    for i in range(2):
        send_webhook(client, *FakeRazorpay.webhook("payment.captured", payment=dup, event_id=f"evt_dup_{i}"))
    drain()
    analytics._cache.clear()
    assert Decimal(inr(summary(client, w))["gross_sales"]) == gross
    fin = client.get(f"{R}/finance/summary", headers=w.h(w.fin)).json()
    assert fin["captured"][0]["count"] == 2 and Decimal(fin["captured"][0]["amount"]) == Decimal("4.20")   # money view shows both
    assert fin["profit"]["available"] is False and "cost of goods" in fin["profit"]["reason"]
    assert any(o["method"] == "online" for o in fin["outstanding"])                            # o2 still owed


# 6-9: aggregation ---------------------------------------------------------------------------------------------------------

def test_branch_region_category_and_sku_rankings(client, sales, db):
    w = sales
    gross = Decimal("2.10") + w.o3_total
    branches = client.get(f"{R}/sales/branches", headers=w.h(w.super)).json()
    hyd = next(b for b in branches if b["code"] == "HYD-BR1")
    assert Decimal(hyd["gross_sales"]) == gross and hyd["paid_orders"] == 2                   # 6
    regions = client.get(f"{R}/sales/regions", headers=w.h(w.super)).json()
    assert Decimal(next(r for r in regions if r["code"] == "HYD")["gross_sales"]) == gross       # 7
    assert Decimal(next(r for r in regions if r["code"] == "BLR")["gross_sales"]) == 0
    cats = client.get(f"{R}/sales/categories", headers=w.h(w.super)).json()
    assert sum(Decimal(c["item_sales"]) for c in cats) == gross                                 # 8 (pickup: no delivery fee)
    top = client.get(f"{R}/products/top", headers=w.h(w.super), params={"sort": "units"}).json()
    assert [i["rank"] for i in top["items"]] == [1, 2] and top["items"][0]["sku_id"] == w.s1 and top["items"][0]["units"] == 2   # 9
    detail = client.get(f"{R}/sales/branches/{w.hyd_branch.id}", headers=w.h(w.br_admin)).json()
    assert detail["top_skus"][0]["sku_id"] in (w.s1, w.s2) and detail["stock"]["sku_locations"] >= 2


# 10-12: dates and empty data --------------------------------------------------------------------------------------------------

def test_date_range_timezone_boundaries_and_zero_data(client, sales, db):
    w = sales
    assert summary(client, w, date_from="2020-01-01", date_to="2020-01-31")["totals"] == []        # 10
    # 11: 2026-01-01 18:45 UTC is 2026-01-02 00:15 in Asia/Kolkata
    db.execute(update(Order).where(Order.id == w.o3["id"]).values(paid_at=datetime(2026, 1, 1, 18, 45, tzinfo=UTC)))
    db.commit()
    q = lambda d, tz: inr(summary(client, w, date_from=d, date_to=d, tz=tz))  # noqa: E731
    assert q("2026-01-02", "Asia/Kolkata")["paid_orders"] == 1
    assert q("2026-01-01", "Asia/Kolkata") is None
    assert q("2026-01-01", "UTC")["paid_orders"] == 1
    trend = client.get(f"{R}/sales/trend", headers=w.h(w.super), params={"date_from": "2026-01-01", "date_to": "2026-01-03",
                                                                         "granularity": "day"}).json()
    assert [p["paid_orders"] for p in trend["series"][0]["points"]] == [0, 1, 0]
    assert client.get(f"{R}/sales/summary", headers=w.h(w.super), params={"tz": "Mars/Base"}).status_code == 422
    assert client.get(f"{R}/sales/summary", headers=w.h(w.super), params={"date_from": "2020-01-01", "date_to": "2026-01-01"}).status_code == 422
    empty = summary(client, w, w.other_super)                                                     # 12 zero data
    assert empty["totals"] == [] and empty["orders_placed"] == 0
    assert client.get(f"{R}/sales/trend", headers=w.h(w.other_super)).json()["series"] == []


# 13-15: isolation and permissions -----------------------------------------------------------------------------------------------

def test_org_region_branch_isolation_and_financial_permissions(client, sales, db):
    w = sales
    assert client.get(f"{R}/sales/summary", headers=w.h(w.other_super), params={"location_id": w.hyd_branch.id}).status_code == 404  # 13
    assert all(b["code"] != "HYD-BR1" for b in client.get(f"{R}/sales/branches", headers=w.h(w.other_super)).json())
    blr = w.user(Role.REGIONAL_ADMIN, regions=[w.blr])
    db.commit()
    assert summary(client, w, blr)["totals"] == []                                                # 14 out-of-scope sales invisible
    assert client.get(f"{R}/sales/summary", headers=w.h(blr), params={"location_id": w.hyd_branch.id}).status_code == 404
    assert client.get(f"{R}/sales/branches/{w.hyd_branch.id}", headers=w.h(blr)).status_code == 404
    assert all(b["code"] != "HYD-BR1" for b in client.get(f"{R}/sales/branches", headers=w.h(blr)).json())
    assert all(Decimal(r["gross_sales"]) == 0 for r in client.get(f"{R}/sales/regions", headers=w.h(blr)).json())
    assert inr(summary(client, w, w.br_admin))["paid_orders"] == 2
    for u in (w.hyd_wm, w.pm):                                                                     # 15
        assert client.get(f"{R}/sales/summary", headers=w.h(u)).status_code == 403
        assert client.get(f"{R}/finance/summary", headers=w.h(u)).status_code == 403
    assert client.get(f"{R}/operations/summary", headers=w.h(w.hyd_wm)).status_code == 200
    assert client.get(f"{R}/sales/summary", headers=H(w.c1)).status_code == 401                   # customer token
    fin_branch = client.get(f"{R}/finance/summary", headers=w.h(w.br_admin)).json()
    assert fin_branch["reconciliation_open"] is None and fin_branch["invoices"] is not None        # no reconciliation:manage


# 16: inventory consistency ------------------------------------------------------------------------------------------------

def test_inventory_reporting_matches_ledger_balances(client, sales, db):
    w = sales
    ops = client.get(f"{R}/operations/summary", headers=w.h(w.super)).json()
    total_in_transit = sum(b.in_transit for b in db.scalars(select(InventoryBalance)))
    assert ops["in_transit_units"] == total_in_transit
    assert "ETA" in ops["not_reported"]
    slow = client.get(f"{R}/products/slow-moving", headers=w.h(w.super), params={"max_units": 100}).json()
    for item in slow["items"]:
        assert item["on_hand"] == sum(b.on_hand for b in db.scalars(select(InventoryBalance).where(InventoryBalance.sku_id == item["sku_id"])))
    mv = client.get(f"{R}/products/{w.s1}/movement", headers=w.h(w.super)).json()
    assert {m["type"] for m in mv["movements"]} >= {"receipt", "reserve"} and "No forecast" in mv["note"]


# 17, 18, 20: exports ------------------------------------------------------------------------------------------------------------

def export(client, w, user, report_type, fmt="csv", **params):
    return client.post(f"{R}/exports", headers=w.h(user), json={"report_type": report_type, "format": fmt, **params})


def download(client, w, user, job_id):
    link = client.post(f"{R}/exports/{job_id}/link", headers=w.h(user))
    assert link.status_code == 200, link.text
    return client.get(link.json()["url"], headers=w.h(user))


def test_export_authorization_and_links(client, sales, db):
    w = sales
    assert export(client, w, w.hyd_wm, "sales_orders").status_code == 403                         # 17
    assert export(client, w, w.br_admin, "sales_summary", "csv").status_code == 422
    job = export(client, w, w.br_admin, "sales_orders")
    assert job.status_code == 202
    jid = job.json()["id"]
    drain()
    assert client.get(f"{R}/exports/{jid}", headers=w.h(w.br_admin)).json()["status"] == "done"
    assert client.get(f"{R}/exports/{jid}", headers=w.h(w.fin)).status_code == 404                # other user: not visible
    assert client.post(f"{R}/exports/{jid}/link", headers=w.h(w.other_super)).status_code == 404
    url = client.post(f"{R}/exports/{jid}/link", headers=w.h(w.br_admin)).json()["url"]
    assert client.get(url, headers=w.h(w.fin)).status_code == 404                                 # link is bound to the requester
    assert client.get(url).status_code == 401                                                     # and needs authentication
    assert client.get(url.split("token=")[0] + "token=1.deadbeef", headers=w.h(w.br_admin)).status_code == 403
    r = client.get(url, headers=w.h(w.br_admin))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0][0] == "Order" and len(rows) == 3                                                # 2 paid orders, no customer PII
    assert "@" not in r.text
    db.execute(update(type(w.br_admin)).where(type(w.br_admin).id == w.br_admin.id).values(role=Role.WAREHOUSE_MANAGER))
    db.commit()
    assert client.get(url, headers=w.h(w.br_admin)).status_code == 403                             # permission re-checked on download
    pdf = export(client, w, w.super, "sales_summary", "pdf")
    drain()
    assert download(client, w, w.super, pdf.json()["id"]).content.startswith(b"%PDF-1.4")


def test_csv_and_xlsx_formula_injection_protection(client, sales, db):
    w = sales
    evil = '=HYPERLINK("http://evil.example","x")'
    client.post(f"{API}/payments/orders/{w.o1['id']}/refunds", headers=w.h(w.fin, "rf-key-evil"), json={"amount": "0.10", "reason": evil})
    ids = [export(client, w, w.fin, "refunds", fmt).json()["id"] for fmt in ("csv", "xlsx")]
    drain()
    text = download(client, w, w.fin, ids[0]).text
    reason = list(csv.reader(io.StringIO(text)))[1][5]
    assert reason == "'" + evil                                                                    # 18 neutralized
    data = download(client, w, w.fin, ids[1]).content
    sheet = zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in sheet and "&apos;=HYPERLINK" not in sheet and "'=HYPERLINK" in sheet


def test_concurrent_export_requests_are_bounded_and_isolated(client, sales, db):
    w = sales
    barrier, codes = threading.Barrier(5), []

    def req():
        barrier.wait()
        codes.append(export(client, w, w.fin, "sales_by_product", "xlsx").status_code)

    ts = [threading.Thread(target=req) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [202, 202, 202, 429, 429]                                              # 20 per-user limit
    threads = [threading.Thread(target=lambda: outbox.run_until_idle(SessionLocal)) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with SessionLocal() as s:
        jobs = s.scalars(select(ReportExport)).all()
        assert [j.status.value for j in jobs] == ["done"] * 3 and len({j.file_name for j in jobs}) == 3
    assert export(client, w, w.fin, "sales_by_product", "xlsx").status_code == 202                 # slots free again


# 19: pagination --------------------------------------------------------------------------------------------------------------

def test_large_report_pagination(client, sales, db):
    w = sales
    prod = db.scalar(select(Product))
    skus = [Sku(org_id=w.org.id, product_id=prod.id, code=f"BULK-{i:04d}", price=Decimal("1.00"), is_active=True) for i in range(250)]
    db.add_all(skus)
    db.flush()
    db.add_all([InventoryBalance(org_id=w.org.id, location_id=w.hyd_branch.id, sku_id=s.id, on_hand=5, reserved=0, in_transit=0) for s in skus])
    db.commit()
    seen, offset = [], 0
    while True:
        page = client.get(f"{R}/products/slow-moving", headers=w.h(w.super), params={"limit": 100, "offset": offset}).json()
        seen += [i["sku_id"] for i in page["items"]]
        offset += 100
        if offset >= page["total"]:
            break
    assert page["total"] >= 250 and len(seen) == len(set(seen)) == page["total"]
    assert client.get(f"{R}/products/slow-moving", headers=w.h(w.super), params={"limit": 500}).status_code == 422


def test_report_cache_never_serves_stale_sales(client, pay_shop, db):
    """Regression: a summary cached just before a payment must not hide that payment (cache key carries a data version)."""
    w = pay_shop
    o = online_order(client, w)
    assert summary(client, w)["totals"] == []                       # cached: nothing paid yet
    a = start(client, w.c1, o).json()
    from .test_payments import verify
    assert verify(client, w.c1, o, w.rzp.pay(a["provider_order_id"])).json()["payment_status"] == "paid"
    assert inr(summary(client, w))["paid_orders"] == 1               # immediately visible, no 30 s staleness
