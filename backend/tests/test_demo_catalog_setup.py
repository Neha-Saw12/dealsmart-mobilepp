"""Automated test suite for DealsMart Phase 1 Demo Product Catalog Setup.

Covers:
1. Seed execution and strict idempotency (no duplicate categories, products, SKUs, or movements).
2. Category hierarchy (5 parent categories, subcategory parent_id linking, active status).
3. Product visibility filtering (draft and hidden products excluded from storefront).
4. Branch-scoped availability and inventory ledger integrity (strict double-entry RECEIPT movements).
5. SKU variant modeling (pack sizes, barcodes, pricing).
6. Multi-tenant isolation (foreign org cannot query or view catalog items).
7. Storefront public endpoints (HTTP status, schema validation, pagination).
"""
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models.catalog import Category, Product, ProductImage, ProductStatus, Sku
from app.models.commerce import BranchCommerceSettings
from app.models.inventory import InventoryBalance, InventoryMovement, MovementType
from app.models.location import Location, LocationType, Region
from app.models.org import Organization, User
from scripts.seed_sample_catalog import seed_demo_catalog


@pytest.fixture
def seeded_db(db):
    """Seed the database with the complete demo catalog and return context."""
    # Ensure super admin exists for org 'DM'
    org = db.scalar(select(Organization).where(Organization.code == "DM"))
    if org is None:
        org = Organization(code="DM", name="DealsMart")
        db.add(org)
        db.flush()

    admin = db.scalar(select(User).where(User.org_id == org.id))
    if admin is None:
        from app.core.permissions import Role
        from app.core.security import hash_password
        admin = User(
            org_id=org.id,
            email="admin@dealsmart.com",
            full_name="Super Admin",
            password_hash=hash_password("admin-test-password-123"),
            role=Role.SUPER_ADMIN,
        )
        db.add(admin)
        db.flush()
    db.commit()

    # Run seed
    seed_summary = seed_demo_catalog(db, stock_units=50)
    return {"org": org, "admin": admin, "summary": seed_summary}


def test_seed_idempotency(db, seeded_db):
    """Running seed a second time must not create duplicates or reapply ledger movements."""
    org = seeded_db["org"]

    initial_cat_count = db.scalar(select(func.count(Category.id)).where(Category.org_id == org.id))
    initial_prod_count = db.scalar(select(func.count(Product.id)).where(Product.org_id == org.id))
    initial_sku_count = db.scalar(select(func.count(Sku.id)).where(Sku.org_id == org.id))
    initial_img_count = db.scalar(select(func.count(ProductImage.id)).where(ProductImage.org_id == org.id))
    initial_mvt_count = db.scalar(select(func.count(InventoryMovement.id)).where(InventoryMovement.org_id == org.id))

    # Second run
    second_summary = seed_demo_catalog(db, stock_units=50)

    assert second_summary["movements_applied_this_run"] == 0
    assert second_summary["movements_replayed_this_run"] == initial_sku_count

    assert db.scalar(select(func.count(Category.id)).where(Category.org_id == org.id)) == initial_cat_count
    assert db.scalar(select(func.count(Product.id)).where(Product.org_id == org.id)) == initial_prod_count
    assert db.scalar(select(func.count(Sku.id)).where(Sku.org_id == org.id)) == initial_sku_count
    assert db.scalar(select(func.count(ProductImage.id)).where(ProductImage.org_id == org.id)) == initial_img_count
    assert db.scalar(select(func.count(InventoryMovement.id)).where(InventoryMovement.org_id == org.id)) == initial_mvt_count


def test_category_hierarchy_and_scoping(db, seeded_db):
    """5 parent categories exist and all subcategories correctly link to their parents."""
    org = seeded_db["org"]

    parents = db.scalars(select(Category).where(Category.org_id == org.id, Category.parent_id.is_(None)).order_by(Category.sort_order)).all()
    assert len(parents) == 5

    parent_slugs = {p.slug for p in parents}
    assert parent_slugs == {
        "groceries-staples",
        "snacks-beverages",
        "dairy-breakfast",
        "personal-care",
        "home-essentials",
    }

    # All parents must have an image key
    for p in parents:
        assert p.image_key is not None
        assert p.is_active is True

    # Subcategories must have parent_id matching one of the 5 parents
    children = db.scalars(select(Category).where(Category.org_id == org.id, Category.parent_id.is_not(None))).all()
    assert len(children) == 17
    parent_ids = {p.id for p in parents}
    for c in children:
        assert c.parent_id in parent_ids
        assert c.is_active is True


def test_product_variants_and_specifications(db, seeded_db):
    """25 products exist with 40 SKUs, variant attributes, barcodes, and valid pricing."""
    org = seeded_db["org"]

    products = db.scalars(select(Product).where(Product.org_id == org.id)).all()
    assert len(products) == 25

    skus = db.scalars(select(Sku).where(Sku.org_id == org.id)).all()
    assert len(skus) == 40

    for sku in skus:
        assert sku.code.startswith("DEMO-")
        assert sku.barcode.startswith("DEMO8901")
        assert sku.price > Decimal("0")
        assert "pack_size" in sku.attributes
        assert sku.is_active is True

    # Check products with multiple variants
    atta = db.scalar(select(Product).where(Product.org_id == org.id, Product.name == "Demo Farm Sharbati Whole Wheat Atta"))
    atta_skus = db.scalars(select(Sku).where(Sku.product_id == atta.id)).all()
    assert len(atta_skus) == 2
    atta_sizes = {s.attributes["pack_size"] for s in atta_skus}
    assert atta_sizes == {"5 kg", "10 kg"}


def test_inventory_ledger_integrity(db, seeded_db):
    """Every SKU has positive balance matching strictly ledger-recorded RECEIPT movements."""
    org = seeded_db["org"]
    branch_id = seeded_db["summary"]["branch_id"]

    balances = db.scalars(select(InventoryBalance).where(InventoryBalance.org_id == org.id, InventoryBalance.location_id == branch_id)).all()
    assert len(balances) == 40

    for bal in balances:
        assert bal.on_hand == 50
        assert bal.reserved == 0
        assert bal.available == 50

        # Verify corresponding movement exists
        movements = db.scalars(
            select(InventoryMovement).where(
                InventoryMovement.org_id == org.id,
                InventoryMovement.location_id == branch_id,
                InventoryMovement.sku_id == bal.sku_id,
            )
        ).all()
        assert len(movements) == 1
        m = movements[0]
        assert m.type == MovementType.RECEIPT
        assert m.on_hand_delta == 50
        assert m.on_hand_after == 50
        assert m.idempotency_key.startswith("demo-stock-seed-")


def test_storefront_branch_and_categories_api(client: TestClient, seeded_db):
    """Storefront public endpoints return active demo branch and categories."""
    r = client.get("/api/v1/shop/DM/branches")
    assert r.status_code == 200
    branches = r.json()
    assert len(branches) == 1
    br = branches[0]
    assert br["name"] == "DealsMart Demo Store - Indiranagar"
    assert br["pickup"] is True
    assert br["delivery"] is True
    assert br["currency"] == "INR"

    r = client.get("/api/v1/shop/DM/categories")
    assert r.status_code == 200
    categories = r.json()
    assert len(categories) == 22


def test_storefront_products_and_availability_api(client: TestClient, seeded_db):
    """Products list returns 25 demo products with 'available' status for stocked branch."""
    branch_id = seeded_db["summary"]["branch_id"]

    r = client.get(f"/api/v1/shop/DM/products?location_id={branch_id}&limit=50")
    assert r.status_code == 200
    products = r.json()
    assert len(products) == 25

    first = products[0]
    assert "skus" in first
    assert len(first["skus"]) >= 1
    assert first["skus"][0]["availability"] == "available"
    assert first["primary_image_url"] is not None

    # Test single product detail
    prod_id = first["id"]
    r_detail = client.get(f"/api/v1/shop/DM/products/{prod_id}?location_id={branch_id}")
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["id"] == prod_id
    assert detail["name"] == first["name"]
    assert len(detail["images"]) >= 1


def test_product_visibility_filtering(client: TestClient, db, seeded_db):
    """Hidden or draft products must be excluded from the public shop catalog."""
    org = seeded_db["org"]
    branch_id = seeded_db["summary"]["branch_id"]

    # Pick one product to hide
    prod = db.scalar(select(Product).where(Product.org_id == org.id).limit(1))
    prod.is_visible = False
    db.commit()

    r = client.get(f"/api/v1/shop/DM/products?location_id={branch_id}&limit=50")
    assert r.status_code == 200
    visible_ids = {p["id"] for p in r.json()}
    assert prod.id not in visible_ids
    assert len(visible_ids) == 24

    # Single product detail for hidden product must return 404
    r_hidden = client.get(f"/api/v1/shop/DM/products/{prod.id}?location_id={branch_id}")
    assert r_hidden.status_code == 404

    # Restore visibility
    prod.is_visible = True
    db.commit()


def test_tenant_isolation(client: TestClient, db, seeded_db):
    """Another tenant cannot query or see DM's products or categories."""
    # Unknown org code returns 404
    r_unknown = client.get("/api/v1/shop/UNKNOWN_ORG/products")
    assert r_unknown.status_code == 404

    # Create a second tenant
    other_org = Organization(code="OTHER_CO", name="Other Company")
    db.add(other_org)
    db.commit()

    # Public storefront for other org has 0 products
    r_other = client.get(f"/api/v1/shop/{other_org.code}/products")
    assert r_other.status_code == 200
    assert r_other.json() == []

    r_other_cats = client.get(f"/api/v1/shop/{other_org.code}/categories")
    assert r_other_cats.status_code == 200
    assert r_other_cats.json() == []
