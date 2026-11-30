"""Phase 3 tests: dynamic banners, recently viewed, recommendations, smart search."""
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models import CampaignBanner, Category, CustomerProductView, Location, LocationType, Product, Sku
from app.models.common import utcnow

from .test_commerce import API, H, customer, fill_cart, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401


def test_campaign_banners_lifecycle_targeting_and_expiry(client, shop, db):
    w = shop
    now = utcnow()

    # Create active universal banner
    b_active = CampaignBanner(
        org_id=w.org.id,
        title="Mega Fresh Sale",
        subtitle="Up to 40% off produce",
        tag="FRESH DEALS",
        cta_label="Shop Now",
        destination_type="category",
        destination_target=str(w.cat.id if hasattr(w, "cat") else 1),
        is_active=True,
        priority=10,
    )
    # Create expired banner
    b_expired = CampaignBanner(
        org_id=w.org.id,
        title="Expired Flash Sale",
        is_active=True,
        priority=100,
        start_at=now - timedelta(days=5),
        end_at=now - timedelta(days=1),
    )
    # Create future scheduled banner
    b_future = CampaignBanner(
        org_id=w.org.id,
        title="Next Week Preview",
        is_active=True,
        priority=50,
        start_at=now + timedelta(days=2),
        end_at=now + timedelta(days=5),
    )
    # Create inactive banner
    b_inactive = CampaignBanner(
        org_id=w.org.id,
        title="Draft Banner",
        is_active=False,
        priority=200,
    )
    # Create store-specific banner for HYD branch
    b_hyd = CampaignBanner(
        org_id=w.org.id,
        title="Hyderabad Special",
        is_active=True,
        priority=20,
        location_id=w.hyd_branch.id,
    )
    # Create other org banner
    b_other = CampaignBanner(
        org_id=w.other_org.id,
        title="Other Org Banner",
        is_active=True,
        priority=300,
    )

    db.add_all([b_active, b_expired, b_future, b_inactive, b_hyd, b_other])
    db.commit()

    # 1. Fetch banners without store specified -> only universal active valid banners
    res = client.get(f"{API}/shop/DM/banners").json()
    titles = [b["title"] for b in res]
    assert "Mega Fresh Sale" in titles
    assert "Expired Flash Sale" not in titles
    assert "Next Week Preview" not in titles
    assert "Draft Banner" not in titles
    assert "Hyderabad Special" not in titles
    assert "Other Org Banner" not in titles

    # 2. Fetch banners with HYD branch -> includes HYD targeted banner, ordered by priority (b_hyd priority 20 > b_active 10)
    res_hyd = client.get(f"{API}/shop/DM/banners", params={"location_id": w.hyd_branch.id}).json()
    hyd_titles = [b["title"] for b in res_hyd]
    assert hyd_titles == ["Hyderabad Special", "Mega Fresh Sale"]

    # 3. Fetch banners for OTHER org -> isolated
    res_other = client.get(f"{API}/shop/OTHER/banners").json()
    assert [b["title"] for b in res_other] == ["Other Org Banner"]


def test_staff_banner_crud(client, shop):
    w = shop
    # 1. Staff creates a banner
    created = client.post(
        f"{API}/banners",
        headers=w.h(w.super),
        json={
            "title": "Festival Discount",
            "subtitle": "Flat 20% off all groceries",
            "tag": "FESTIVAL SPECIAL",
            "cta_label": "Explore",
            "destination_type": "search",
            "destination_target": "Rice",
            "badge_text": "20% OFF",
            "priority": 15,
        },
    )
    assert created.status_code == 201
    banner_id = created.json()["id"]

    # 2. Staff lists banners
    listed = client.get(f"{API}/banners", headers=w.h(w.super)).json()
    assert any(b["id"] == banner_id for b in listed)

    # 3. Customer sees it in public shop banners
    shop_banners = client.get(f"{API}/shop/DM/banners").json()
    assert any(b["id"] == banner_id for b in shop_banners)

    # 4. Staff updates banner
    patched = client.patch(
        f"{API}/banners/{banner_id}",
        headers=w.h(w.super),
        json={"title": "Updated Festival Discount", "is_active": False},
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Updated Festival Discount"

    # Now hidden from customer because is_active=False
    assert not any(b["id"] == banner_id for b in client.get(f"{API}/shop/DM/banners").json())

    # 5. Staff deletes banner
    assert client.delete(f"{API}/banners/{banner_id}", headers=w.h(w.super)).status_code == 204
    assert not any(b["id"] == banner_id for b in client.get(f"{API}/banners", headers=w.h(w.super)).json())


def test_recently_viewed_history_and_privacy(client, shop, db):
    w = shop
    second = Product(org_id=w.org.id, category_id=1, name="Rice 5kg", status="active", is_visible=True, tax_rate_pct=Decimal(5))
    db.add(second)
    db.flush()
    sku2 = Sku(org_id=w.org.id, product_id=second.id, code="R1", price=Decimal("10.00"), is_active=True)
    db.add(sku2)
    db.commit()

    prods = client.get(f"{API}/shop/DM/products").json()
    assert len(prods) >= 2
    p1, p2 = prods[0]["id"], prods[1]["id"]

    # Customer 1 visits p1
    res = client.post(f"{API}/customer/recently-viewed/{p1}", headers=H(w.c1))
    assert res.status_code == 200

    # Customer 1 visits p1 again immediately (consecutive duplicate) -> deduplicated
    res2 = client.post(f"{API}/customer/recently-viewed/{p1}", headers=H(w.c1))
    assert res2.status_code == 200

    c1_id = client.get(f"{API}/customer/me", headers=H(w.c1)).json()["id"]
    views_count = db.scalar(
        select(func.count()).select_from(CustomerProductView).where(
            CustomerProductView.customer_id == c1_id,
            CustomerProductView.product_id == p1,
        )
    )
    assert views_count == 1  # Deduplicated consecutive visit!

    # Customer 1 visits p2
    client.post(f"{API}/customer/recently-viewed/{p2}", headers=H(w.c1))

    # Customer 1 recently viewed shows [p2, p1] in descending order of visit
    rv1 = client.get(f"{API}/customer/recently-viewed", headers=H(w.c1)).json()
    assert [p["id"] for p in rv1] == [p2, p1]

    # Customer 2's history is empty -> strictly isolated!
    rv2 = client.get(f"{API}/customer/recently-viewed", headers=H(w.c2)).json()
    assert rv2 == []

    # Cross-org isolation: customer cannot view product of another org
    other_prod = Product(org_id=w.other_org.id, category_id=w.cat.id if hasattr(w, "cat") else 1, name="Other Prod", status="active", tax_rate_pct=Decimal(0))
    db.add(other_prod)
    db.commit()
    assert client.post(f"{API}/customer/recently-viewed/{other_prod.id}", headers=H(w.c1)).status_code == 404

    # Customer 1 clears recently viewed
    del_res = client.delete(f"{API}/customer/recently-viewed", headers=H(w.c1))
    assert del_res.status_code == 204

    # After clearing, history is empty
    assert client.get(f"{API}/customer/recently-viewed", headers=H(w.c1)).json() == []


def test_recommendation_engine_affinity_and_fallback(client, shop, db):
    w = shop
    # Category 1 and Category 2
    cat2 = Category(org_id=w.org.id, name="Beverages", slug="beverages", sort_order=2)
    db.add(cat2)
    db.flush()

    # Product in cat 2
    bev_prod = Product(org_id=w.org.id, category_id=cat2.id, name="Organic Green Tea", status="active", is_visible=True, tax_rate_pct=Decimal(5))
    db.add(bev_prod)
    db.flush()
    bev_sku = Sku(org_id=w.org.id, product_id=bev_prod.id, code="TEA-01", price=Decimal("150.00"), is_active=True)
    db.add(bev_sku)

    # Inactive product (must NEVER be recommended)
    inactive_prod = Product(org_id=w.org.id, category_id=cat2.id, name="Expired Item", status="inactive", is_visible=False, tax_rate_pct=Decimal(0))
    db.add(inactive_prod)
    db.flush()
    db.add(Sku(org_id=w.org.id, product_id=inactive_prod.id, code="EXP-01", price=Decimal("50.00"), is_active=True))
    db.commit()

    # 1. Anonymous shopper gets fallback active recommendations
    anon_recs = client.get(f"{API}/shop/DM/recommendations").json()
    assert len(anon_recs) >= 1
    rec_ids = [p["id"] for p in anon_recs]
    assert inactive_prod.id not in rec_ids

    # 2. Customer 1 visits Organic Green Tea (Category 2)
    client.post(f"{API}/customer/recently-viewed/{bev_prod.id}", headers=H(w.c1))

    # 3. Customer 1 recommendations now prioritize Organic Green Tea / Category 2 affinity
    cust_recs = client.get(f"{API}/shop/DM/recommendations", headers=H(w.c1)).json()
    assert len(cust_recs) >= 1
    assert cust_recs[0]["id"] == bev_prod.id
    assert cust_recs[0]["category_id"] == cat2.id


def test_smart_search_suggestions_price_filters_and_typo_tolerance(client, shop, db):
    w = shop
    # Query suggestions for existing product "Atta"
    sug_res = client.get(f"{API}/shop/DM/search/suggestions?q=atta").json()
    assert "suggestions" in sug_res
    sug_names = [s["text"] for s in sug_res["suggestions"]]
    assert any("atta" in s.lower() for s in sug_names)

    # Typo tolerance / stem matching in suggestions ("attas" -> finds "atta")
    sug_typo = client.get(f"{API}/shop/DM/search/suggestions?q=attas").json()
    assert any("atta" in s["text"].lower() for s in sug_typo["suggestions"])

    # Typo tolerance in catalog search
    prod_search = client.get(f"{API}/shop/DM/products?q=attas").json()
    assert len(prod_search) >= 1
    assert any("atta" in p["name"].lower() for p in prod_search)

    # Add a high-priced product for price filter assertions
    prod2 = Product(org_id=w.org.id, category_id=1, name="Premium Basmati Rice", status="active", is_visible=True, tax_rate_pct=Decimal(5))
    db.add(prod2)
    db.flush()
    sku2 = Sku(org_id=w.org.id, product_id=prod2.id, code="RICE-01", price=Decimal("150.00"), is_active=True)
    db.add(sku2)
    db.commit()

    # Filter with min_price
    high_priced = client.get(f"{API}/shop/DM/products?min_price=100.00").json()
    assert len(high_priced) >= 1
    for p in high_priced:
        assert any(Decimal(s["price"]) >= Decimal("100.00") for s in p["skus"])

    # Filter with max_price
    low_priced = client.get(f"{API}/shop/DM/products?max_price=10.00").json()
    assert len(low_priced) >= 1
    for p in low_priced:
        assert any(Decimal(s["price"]) <= Decimal("10.00") for s in p["skus"])




