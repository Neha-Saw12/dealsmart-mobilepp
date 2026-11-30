"""Seeds the ISOLATED Flutter integration database (refuses any database not named *flutter_it*) with synthetic test
fixtures: one organization, a branch selling online, two products with stock, and a membership plan. Store settings and
the plan go through the real staff API (validation included) with a test-minted, MFA-verified super-admin token."""
import os
import sys
from decimal import Decimal

import httpx
from sqlalchemy import make_url

url = make_url(os.environ["DATABASE_URL"])
if "flutter_it" not in (url.database or ""):
    sys.exit(f"refusing to seed non-integration database {url.database!r}")

from app.core.db import SessionLocal  # noqa: E402
from app.core.permissions import Role  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402
from app.models import Category, Location, LocationType, Organization, Product, ProductStatus, Region, Sku, User  # noqa: E402
from app.services.inventory import MovementRequest, MovementType, apply_movement  # noqa: E402

API = os.environ["IT_API"]

with SessionLocal() as db:
    org = Organization(code="DM", name="DealsMart")
    db.add(org); db.flush()
    hyd = Region(org_id=org.id, code="HYD", name="Hyderabad", country="IN", state="Telangana")
    db.add(hyd); db.flush()
    branch = Location(org_id=org.id, region_id=hyd.id, type=LocationType.BRANCH, code="HYD-BR1", name="Banjara Hills", city="Hyderabad")
    db.add(branch); db.flush()
    sa = User(org_id=org.id, email="it.super@example.com", full_name="IT Super", password_hash=hash_password("it-password-123"), role=Role.SUPER_ADMIN)
    db.add(sa); db.flush()
    cat = Category(org_id=org.id, name="Staples", slug="staples"); db.add(cat); db.flush()
    rice = Product(org_id=org.id, category_id=cat.id, name="Sona Masoori Rice 5kg", status=ProductStatus.ACTIVE, tax_rate_pct=Decimal(5),
                   description="Integration-test fixture")
    oil = Product(org_id=org.id, category_id=cat.id, name="Groundnut Oil 1L", status=ProductStatus.ACTIVE, tax_rate_pct=Decimal(5))
    db.add_all([rice, oil]); db.flush()
    s1 = Sku(org_id=org.id, product_id=rice.id, code="RICE-5", price=Decimal("410"), weight_kg=Decimal(5))
    s2 = Sku(org_id=org.id, product_id=oil.id, code="OIL-1L", price=Decimal("215"), weight_kg=Decimal(1))
    db.add_all([s1, s2]); db.flush()
    for sku, key in ((s1, "it-seed-1"), (s2, "it-seed-2")):
        apply_movement(db, sa, MovementRequest(location_id=branch.id, sku_id=sku.id, type=MovementType.RECEIPT, on_hand_delta=50), key)
    db.commit()
    sa_id, org_id, branch_id = sa.id, org.id, branch.id

h = {"Authorization": f"Bearer {create_access_token(sa_id, org_id, 0, amr=('pwd', 'otp', 'mfa'))}"}
r = httpx.put(f"{API}/api/v1/orders/settings/{branch_id}", headers=h, json={
    "online_orders_enabled": True, "pickup_enabled": True, "delivery_enabled": True, "delivery_fee": "40",
    "serviceable_postal_codes": ["500034"], "prices_include_tax": False, "online_payments_enabled": True})
r.raise_for_status()
r = httpx.post(f"{API}/api/v1/subscriptions/plans", headers=h, json={
    "code": "GOLD-3", "name": "Gold 3 months", "duration_months": 3, "currency": "INR", "price": "299.00", "tax_rate_pct": "18",
    "prices_include_tax": True, "status": "active", "grace_days": 0, "refund_window_days": 7,
    "benefits": [{"kind": "free_delivery", "title": "Free delivery", "config": {"min_order_value": "100.00"}}]})
r.raise_for_status()
print("seeded", url.database, "branch", branch_id)
