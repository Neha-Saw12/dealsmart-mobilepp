"""Reproducible local performance workload (not a pytest module): seeds an ISOLATED database at a realistic scale and
measures API endpoints in-process: latency (median / p95 over repeated calls, after a warm-up) and SQL statements per
request. Synthetic data only; refuses any database whose name does not contain "perf".

    createdb dealsmart_perf
    DATABASE_URL=postgresql+psycopg:///dealsmart_perf .venv/bin/alembic upgrade head
    DATABASE_URL=postgresql+psycopg:///dealsmart_perf .venv/bin/python -m tests.perf_workload seed
    DATABASE_URL=postgresql+psycopg:///dealsmart_perf .venv/bin/python -m tests.perf_workload measure [--runs 15] [--json out.json]

Scale (fixed, deterministic random seed): 3 regions, 6 godowns, 10 branches selling online, 60 categories,
2,000 products / 3,000 SKUs, stock for 800 SKUs at every branch, 600 customers, 20,000 orders (90 days, ~3 lines each).
"""
import argparse
import json
import os
import random
import statistics
import sys
import time
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import event, make_url

if "perf" not in (make_url(os.environ["DATABASE_URL"]).database or ""):
    sys.exit("refusing: DATABASE_URL must point at an isolated *perf* database")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, insert, select  # noqa: E402

from app.core.db import SessionLocal, engine  # noqa: E402
from app.core.permissions import Role  # noqa: E402
from app.core.security import create_access_token, create_customer_token, hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    BranchCommerceSettings, CapacityUnit, Category, Customer, CustomerStatus, Location, LocationType, Order, OrderItem,
    OrderStatusEvent, Organization, Product, ProductStatus, Region, Sku, User,
)
from app.models.common import utcnow  # noqa: E402
from app.services.inventory import MovementRequest, MovementType, apply_movement  # noqa: E402

API = "/api/v1"
R = random.Random(20261013)


def seed() -> None:
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(Organization)):
            sys.exit("database already seeded")
        org = Organization(code="DM", name="DealsMart Perf")
        db.add(org)
        db.flush()
        regions = [Region(org_id=org.id, code=c, name=n, country="IN") for c, n in (("HYD", "Hyderabad"), ("BLR", "Bengaluru"), ("CHN", "Chennai"))]
        db.add_all(regions)
        db.flush()
        whs = [Location(org_id=org.id, region_id=regions[i % 3].id, type=LocationType.WAREHOUSE, code=f"WH{i}", name=f"Godown {i}", city="City",
                        capacity_unit=CapacityUnit.KILOGRAMS, capacity_total=Decimal(500000)) for i in range(6)]
        brs = [Location(org_id=org.id, region_id=regions[i % 3].id, type=LocationType.BRANCH, code=f"BR{i}", name=f"Branch {i}", city="City")
               for i in range(10)]
        db.add_all(whs + brs)
        db.flush()
        admin = User(org_id=org.id, email="perf.admin@example.com", full_name="Perf Admin", password_hash=hash_password("perf-password-123"),
                     role=Role.SUPER_ADMIN)
        db.add(admin)
        db.flush()
        for b in brs:
            db.add(BranchCommerceSettings(org_id=org.id, location_id=b.id, online_orders_enabled=True, pickup_enabled=True, delivery_enabled=True,
                                          delivery_fee=Decimal(40), serviceable_postal_codes=["500001"], prices_include_tax=False,
                                          online_payments_enabled=False, updated_by=admin.id))
        roots = [Category(org_id=org.id, name=f"Department {i}", slug=f"dept-{i}", sort_order=i) for i in range(10)]
        db.add_all(roots)
        db.flush()
        subs = [Category(org_id=org.id, parent_id=roots[i % 10].id, name=f"Aisle {i}", slug=f"aisle-{i}", sort_order=i) for i in range(50)]
        db.add_all(subs)
        db.flush()
        products = [Product(org_id=org.id, category_id=R.choice(subs).id, name=f"Product {i:04d} {R.choice(['Rice', 'Atta', 'Oil', 'Dal', 'Tea', 'Soap'])}",
                            status=ProductStatus.ACTIVE, tax_rate_pct=Decimal(5)) for i in range(2000)]
        db.add_all(products)
        db.flush()
        skus = []
        for i, p in enumerate(products):
            for v in range(2 if i % 2 == 0 else 1):
                skus.append(Sku(org_id=org.id, product_id=p.id, code=f"SKU-{i:04d}-{v}", price=Decimal(R.randint(20, 900)),
                                weight_kg=Decimal(1)))
        db.add_all(skus)
        db.flush()
        stocked = R.sample(skus, 800)
        for b in brs:
            for s in stocked:
                apply_movement(db, admin, MovementRequest(location_id=b.id, sku_id=s.id, type=MovementType.RECEIPT, on_hand_delta=R.randint(5, 200)),
                               f"perf-{b.id}-{s.id}")
        db.commit()
        pw = hash_password("perf-customer-1")
        customers = [Customer(org_id=org.id, full_name=f"Shopper {i}", email=f"shopper{i}@example.com", password_hash=pw,
                              status=CustomerStatus.ACTIVE, email_verified=True) for i in range(600)]
        db.add_all(customers)
        db.flush()
        now = utcnow()
        statuses = ["DELIVERED"] * 6 + ["PLACED", "CONFIRMED", "PICKING", "CANCELLED"]
        order_rows, item_rows, event_rows = [], [], []
        next_id = (db.scalar(select(func.max(Order.id))) or 0) + 1
        for n in range(20000):
            oid = next_id + n
            created = now - timedelta(minutes=R.randint(0, 90 * 24 * 60))
            st = R.choice(statuses)
            lines = R.sample(stocked, R.randint(1, 5))
            sub = sum(s.price * q for s, q in ((s, R.randint(1, 3)) for s in lines))
            paid = st == "DELIVERED"
            order_rows.append(dict(id=oid, org_id=org.id, customer_id=R.choice(customers).id, reference=f"P{oid:07d}", channel="ONLINE",
                                   location_id=R.choice(brs).id, fulfillment_type=R.choice(["PICKUP", "DELIVERY"]), subtotal=sub, tax_total=sub / 20,
                                   discount_total=0, delivery_fee=0, grand_total=sub + sub / 20, currency="INR", prices_include_tax=False,
                                   payment_method=R.choice(["CASH_ON_DELIVERY", "PAY_AT_PICKUP"]), payment_status="PAID" if paid else "PENDING",
                                   paid_at=created + timedelta(hours=2) if paid else None, refund_required=False, status=st,
                                   reservation_state="fulfilled" if paid else "reserved", cancelled_by_customer=False,
                                   idempotency_key=f"perf-{oid}", version=0, created_at=created, updated_at=created))
            for s in lines:
                q = R.randint(1, 3)
                item_rows.append(dict(order_id=oid, sku_id=s.id, sku_code=s.code, product_name="Perf product", quantity=q, unit_price=s.price,
                                      tax_rate_pct=5, line_subtotal=s.price * q, line_tax=s.price * q / 20, line_discount=0,
                                      line_total=s.price * q * Decimal("1.05"), picked_quantity=q if paid else 0))
            event_rows.append(dict(org_id=org.id, order_id=oid, event="placed", to_status="placed", details={}, created_at=created))
        for chunk in range(0, len(order_rows), 2000):
            db.execute(insert(Order), order_rows[chunk:chunk + 2000])
        for chunk in range(0, len(item_rows), 5000):
            db.execute(insert(OrderItem), item_rows[chunk:chunk + 5000])
        for chunk in range(0, len(event_rows), 5000):
            db.execute(insert(OrderStatusEvent), event_rows[chunk:chunk + 5000])
        db.execute(select(func.setval("orders_id_seq", next_id + 20000)))
        db.commit()
    with engine.connect() as c:
        c.exec_driver_sql("ANALYZE")
    print("seeded: 2000 products, 3000 SKUs, 8000 stock rows, 600 customers, 20000 orders")


def measure(runs: int, out: str | None) -> list[dict]:
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == "perf.admin@example.com"))
        shopper = db.scalar(select(Customer).where(Customer.email == "shopper7@example.com"))
        branch = db.scalar(select(Location).where(Location.code == "BR3"))
        product = db.scalar(select(Product).order_by(Product.id).offset(500).limit(1))
        cat = db.scalar(select(Category).where(Category.parent_id.is_(None)).order_by(Category.id).limit(1))
        order = db.scalar(select(Order).where(Order.customer_id == shopper.id).order_by(Order.id.desc()).limit(1))
        staff = {"Authorization": f"Bearer {create_access_token(admin.id, admin.org_id, admin.token_version or 0, amr=('pwd', 'otp'))}"}
        cust = {"Authorization": f"Bearer {create_customer_token(shopper.id, shopper.org_id, shopper.token_version or 0)}"}
    b, d = branch.id, "date_from=" + (utcnow() - timedelta(days=30)).date().isoformat()
    cases = [
        ("shop: branches", f"{API}/shop/DM/branches", {}),
        ("shop: categories", f"{API}/shop/DM/categories", {}),
        ("shop: products (store, page 1)", f"{API}/shop/DM/products?location_id={b}&limit=20", {}),
        ("shop: products (category, in stock)", f"{API}/shop/DM/products?location_id={b}&category_id={cat.id}&in_stock=true&limit=20", {}),
        ("shop: product search", f"{API}/shop/DM/products?location_id={b}&q=rice&limit=20", {}),
        ("shop: product detail", f"{API}/shop/DM/products/{product.id}?location_id={b}", {}),
        ("customer: orders", f"{API}/customer/orders?limit=20", cust),
        ("customer: order detail", f"{API}/customer/orders/{order.id}", cust),
        ("customer: notifications", f"{API}/customer/notifications?limit=20", cust),
        ("staff: orders list", f"{API}/orders?limit=50", staff),
        ("staff: orders search", f"{API}/orders?q=Shopper%2012&limit=50", staff),
        ("staff: orders summary", f"{API}/orders/summary", staff),
        ("staff: products list", f"{API}/products?limit=50", staff),
        ("staff: inventory balances", f"{API}/inventory/balances?location_id={b}&limit=100", staff),
        ("staff: capacity overview", f"{API}/warehouses/capacity-overview", staff),
        ("reports: sales summary (30 d)", f"{API}/reports/sales/summary?{d}", staff),
        ("reports: sales trend (30 d)", f"{API}/reports/sales/trend?{d}&granularity=day", staff),
        ("reports: branches (30 d)", f"{API}/reports/sales/branches?{d}", staff),
        ("reports: categories (30 d)", f"{API}/reports/sales/categories?{d}", staff),
        ("reports: top products (30 d)", f"{API}/reports/products/top?{d}&limit=20", staff),
        ("reports: finance (30 d)", f"{API}/reports/finance/summary?{d}", staff),
        ("reports: operations (30 d)", f"{API}/reports/operations/summary?{d}", staff),
        ("intelligence: executive", f"{API}/intelligence/executive?{d}", staff),
        ("intelligence: inventory", f"{API}/intelligence/inventory?limit=50", staff),
    ]
    counter = {"n": 0}

    @event.listens_for(engine, "before_cursor_execute")
    def _count(*a, **k):
        counter["n"] += 1

    results = []
    with TestClient(app) as client:
        for name, url, headers in cases:
            r = client.get(url, headers=headers)            # warm-up (and correctness check)
            if r.status_code != 200:
                results.append({"endpoint": name, "status": r.status_code, "error": r.text[:200]})
                continue
            times, queries = [], []
            for _ in range(runs):
                counter["n"] = 0
                t0 = time.perf_counter()
                client.get(url, headers=headers)
                times.append((time.perf_counter() - t0) * 1000)
                queries.append(counter["n"])
            times.sort()
            results.append({"endpoint": name, "median_ms": round(statistics.median(times), 1),
                            "p95_ms": round(times[min(len(times) - 1, int(len(times) * 0.95))], 1), "sql": max(queries),
                            "bytes": len(r.content)})
    event.remove(engine, "before_cursor_execute", _count)
    w = max(len(r["endpoint"]) for r in results)
    for r in results:
        print(f"{r['endpoint']:<{w}}  " + (f"{r['median_ms']:>8} ms  p95 {r['p95_ms']:>8} ms  {r['sql']:>4} SQL  {r['bytes']:>8} B"
                                             if "median_ms" in r else f"HTTP {r['status']} {r['error']}"))
    if out:
        json.dump(results, open(out, "w"), indent=2)
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["seed", "measure"])
    ap.add_argument("--runs", type=int, default=15)
    ap.add_argument("--json")
    a = ap.parse_args()
    seed() if a.cmd == "seed" else measure(a.runs, a.json)
