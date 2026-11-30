"""Phase 5: price comparison and regional commerce endpoints (services.pricing, services.regional).

Staff:
  POST /pricing/sources, GET /pricing/sources, POST /pricing/sources/{id}/approve|suspend|feed|sync|match
  PUT /pricing/skus/{id}/pack, POST /pricing/skus/{id}/match, GET /pricing/matches, POST /pricing/matches/{id}/confirm|reject
  GET /pricing/skus/{id}/comparison, GET /pricing/skus/{id}/history
  PUT /regional/products/{id}/origin, POST /regional/collections, POST /regional/collections/{id}/items
  POST /regional/lanes, POST /regional/lanes/{id}/active, POST /regional/restrictions, GET /regional/lanes, GET /regional/restrictions
Shop (public, per organization):
  GET /shop/{org}/skus/{id}/compare, GET /shop/{org}/products/{id}/best-deal, GET /shop/{org}/skus/{id}/delivery-options
  GET /shop/{org}/regions, GET /shop/{org}/regional-products, GET /shop/{org}/regional-collections, GET /shop/{org}/products/{id}/origin
Customer:
  GET /customer/price-watches, PUT /customer/price-watches/{sku_id}, DELETE /customer/price-watches/{sku_id}
"""
from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.commerce import _org, current_customer, money_json
from app.api.v1.tracking import _tx
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm
from app.models import (
    Customer, ExternalProduct, MatchStatus, PriceSource, PriceWatch, ProductMatch, RegionalCollection, ShippingLane, ShippingRestriction,
    User,
)
from app.services import pricing as svc
from app.services import regional, regions

staff = APIRouter(tags=["pricing & regional"])
shop = APIRouter(prefix="/shop/{org_code}", tags=["shop"])
customer = APIRouter(prefix="/customer", tags=["customer"])
READ = Depends(require_permission(Perm.PRICING_READ))
MANAGE = Depends(require_permission(Perm.PRICING_MANAGE))
APPROVE = Depends(require_permission(Perm.PRICING_APPROVE))
CATALOG = Depends(require_permission(Perm.CATALOG_WRITE))
CONFIGURE = Depends(require_permission(Perm.COMMERCE_CONFIGURE))
PIN = Query(None, pattern=r"^\d{6}$")


class SourceIn(BaseModel):
    code: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=120)
    kind: Literal["provider_api", "licensed_feed"]
    adapter: str = Field(max_length=30)
    config: dict = Field(default_factory=dict)
    license_reference: str = Field(min_length=5, max_length=300)
    license_expires_at: datetime
    display_allowed: bool = False
    max_age_hours: int = Field(24, ge=1, le=720)
    prices_include_tax: bool | None = None


class NoteIn(BaseModel):
    note: str = Field(min_length=3, max_length=300)


class FeedIn(BaseModel):
    rows: list[dict] = Field(min_length=1, max_length=5000)


class PackIn(BaseModel):
    brand: str = Field(min_length=1, max_length=120)
    variant: str | None = Field(None, max_length=120)
    pack_count: int = Field(1, ge=1, le=1000)
    net_quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    unit: str = Field(max_length=10)


class OriginIn(BaseModel):
    region_code: str = Field(max_length=40)
    locality: str | None = Field(None, max_length=120)
    specialty: str | None = Field(None, max_length=200)
    is_regional_brand: bool = False
    gi_registration: str | None = Field(None, max_length=60, pattern=r"^[A-Za-z0-9 /-]+$")
    primary_language: str = "en"
    localized: dict[str, dict] = Field(default_factory=dict)


class CollectionIn(BaseModel):
    region_code: str = Field(max_length=40)
    slug: str = Field(min_length=2, max_length=80, pattern=r"^[a-z0-9-]+$")
    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(None, max_length=2000)
    product_ids: list[int] = Field(default_factory=list, max_length=500)


class ItemIn(BaseModel):
    product_id: int
    sort_order: int = 0


class LaneIn(BaseModel):
    origin_location_id: int
    destination_region_code: str = Field(max_length=40)
    base_fee: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    per_kg_fee: Decimal = Field(Decimal(0), ge=0, max_digits=12, decimal_places=2)
    max_weight_kg: Decimal | None = Field(None, gt=0)
    eta_min_days: int = Field(ge=0, le=60)
    eta_max_days: int = Field(ge=0, le=60)


class ActiveIn(BaseModel):
    is_active: bool


class RestrictionIn(BaseModel):
    product_id: int | None = None
    category_id: int | None = None
    destination_region_code: str | None = Field(None, max_length=40)
    reason: str = Field(min_length=3, max_length=300)


def _source_out(s: PriceSource) -> dict:
    return {"id": s.id, "code": s.code, "name": s.name, "kind": s.kind.value, "adapter": s.adapter, "status": s.status.value,
            "license_reference": s.license_reference, "license_expires_at": s.license_expires_at, "display_allowed": s.display_allowed,
            "max_age_hours": s.max_age_hours, "prices_include_tax": s.prices_include_tax, "approved_at": s.approved_at,
            "usable": svc.source_usable(s) is None, "unusable_reason": svc.source_usable(s), "last_sync_at": s.last_sync_at,
            "last_sync_result": s.last_sync_result}


def _match_out(m: ProductMatch, ext: ExternalProduct | None = None) -> dict:
    return {"id": m.id, "sku_id": m.sku_id, "external_product_id": m.external_product_id, "status": m.status.value, "method": m.method,
            "score": str(m.score), "pack_relation": m.pack_relation, "reasons": m.reasons, "decision_note": m.decision_note,
            **({"listing_title": ext.title, "listing_brand": ext.brand, "source_id": ext.source_id} if ext else {})}


# --- staff: sources, ingestion, matching ---------------------------------------------------------------------------------------

@staff.post("/pricing/sources", status_code=201)
def create_source(body: SourceIn, user: User = MANAGE, db: Session = Depends(get_db)):
    with _tx(db):
        s = svc.create_source(db, user, body.model_dump())
    return _source_out(s)


@staff.get("/pricing/sources")
def list_sources(user: User = READ, db: Session = Depends(get_db)):
    return [_source_out(s) for s in db.scalars(select(PriceSource).where(PriceSource.org_id == user.org_id).order_by(PriceSource.code))]


@staff.post("/pricing/sources/{source_id}/approve")
def approve_source(source_id: int, body: NoteIn, user: User = APPROVE, db: Session = Depends(get_db)):
    with _tx(db):
        s = svc.approve_source(db, user, source_id, body.note)
    return _source_out(s)


@staff.post("/pricing/sources/{source_id}/suspend")
def suspend_source(source_id: int, body: NoteIn, user: User = APPROVE, db: Session = Depends(get_db)):
    with _tx(db):
        s = svc.suspend_source(db, user, source_id, body.note)
    return _source_out(s)


@staff.post("/pricing/sources/{source_id}/feed")
def push_feed(source_id: int, body: FeedIn, user: User = MANAGE, db: Session = Depends(get_db)):
    with _tx(db):
        s = svc._source(db, user.org_id, source_id, lock=True)
        if s.kind.value != "licensed_feed":
            from app.services.transfers import TransferError
            raise TransferError(409, "This source is a provider API; use sync")
        out = svc.ingest(db, user.org_id, s, body.rows, user)
    return out


@staff.post("/pricing/sources/{source_id}/sync")
def sync_source(source_id: int, user: User = MANAGE, db: Session = Depends(get_db)):
    with _tx(db):
        out = svc.sync_source(db, user, user.org_id, source_id)
    return out


@staff.post("/pricing/sources/{source_id}/match")
def match_source(source_id: int, user: User = MANAGE, db: Session = Depends(get_db)):
    with _tx(db):
        svc._source(db, user.org_id, source_id)
        out = svc.suggest_matches(db, user, source_id=source_id)
    return out


@staff.put("/pricing/skus/{sku_id}/pack")
def set_pack(sku_id: int, body: PackIn, user: User = CATALOG, db: Session = Depends(get_db)):
    with _tx(db):
        p = svc.set_pack(db, user, sku_id, body.model_dump())
    return money_json({"sku_id": p.sku_id, "brand": p.brand, "variant": p.variant, "pack_count": p.pack_count,
                       "net_quantity": p.net_quantity, "unit": p.unit, "dimension": p.dimension, "base_quantity": p.base_quantity})


@staff.post("/pricing/skus/{sku_id}/match")
def match_sku(sku_id: int, user: User = MANAGE, db: Session = Depends(get_db)):
    with _tx(db):
        out = svc.suggest_matches(db, user, sku_id=sku_id)
    return out


@staff.get("/pricing/matches")
def list_matches(status: Literal["suggested", "confirmed", "rejected"] | None = None, sku_id: int | None = None,
                 user: User = READ, db: Session = Depends(get_db)):
    stmt = select(ProductMatch, ExternalProduct).join(ExternalProduct, ExternalProduct.id == ProductMatch.external_product_id).where(
        ProductMatch.org_id == user.org_id)
    if status:
        stmt = stmt.where(ProductMatch.status == MatchStatus(status))
    if sku_id is not None:
        stmt = stmt.where(ProductMatch.sku_id == sku_id)
    return [_match_out(m, e) for m, e in db.execute(stmt.order_by(ProductMatch.id).limit(500)).all()]


@staff.post("/pricing/matches/{match_id}/confirm")
def confirm_match(match_id: int, body: NoteIn, user: User = MANAGE, db: Session = Depends(get_db)):
    with _tx(db):
        m = svc.decide_match(db, user, match_id, True, body.note)
    return _match_out(m)


@staff.post("/pricing/matches/{match_id}/reject")
def reject_match(match_id: int, body: NoteIn, user: User = MANAGE, db: Session = Depends(get_db)):
    with _tx(db):
        m = svc.decide_match(db, user, match_id, False, body.note)
    return _match_out(m)


@staff.get("/pricing/skus/{sku_id}/comparison")
def staff_comparison(sku_id: int, location_id: int, postal_code: str | None = PIN, user: User = READ, db: Session = Depends(get_db)):
    from app.core.deps import get_scoped_location
    get_scoped_location(db, user, location_id)
    with _tx(db):
        out = svc.compare(db, user.org_id, sku_id, location_id, postal_code, audience="staff")
    return money_json(out)


@staff.get("/pricing/skus/{sku_id}/history")
def history(sku_id: int, days: int = Query(90, ge=1, le=730), user: User = READ, db: Session = Depends(get_db)):
    with _tx(db):
        out = svc.price_history(db, user, sku_id, days)
    return money_json(out)


# --- staff: regional ------------------------------------------------------------------------------------------------------------

@staff.put("/regional/products/{product_id}/origin")
def set_origin(product_id: int, body: OriginIn, user: User = CATALOG, db: Session = Depends(get_db)):
    with _tx(db):
        o = regional.set_origin(db, user, product_id, body.model_dump())
    return regional.origin_view(o)


@staff.post("/regional/collections", status_code=201)
def create_collection(body: CollectionIn, user: User = CATALOG, db: Session = Depends(get_db)):
    with _tx(db):
        c = regional.create_collection(db, user, body.model_dump())
    return {"id": c.id, "slug": c.slug, "name": c.name, "region_code": c.region_code}


@staff.post("/regional/collections/{collection_id}/items")
def add_item(collection_id: int, body: ItemIn, user: User = CATALOG, db: Session = Depends(get_db)):
    with _tx(db):
        regional.add_to_collection(db, user, collection_id, body.product_id, body.sort_order)
    return {"ok": True}


def _lane_out(lane: ShippingLane) -> dict:
    return money_json({"id": lane.id, "origin_location_id": lane.origin_location_id, "destination_region_code": lane.destination_region_code,
                       "base_fee": lane.base_fee, "per_kg_fee": lane.per_kg_fee, "max_weight_kg": lane.max_weight_kg,
                       "eta_days": [lane.eta_min_days, lane.eta_max_days], "is_active": lane.is_active})


@staff.post("/regional/lanes", status_code=201)
def create_lane(body: LaneIn, user: User = CONFIGURE, db: Session = Depends(get_db)):
    with _tx(db):
        lane = regional.create_lane(db, user, body.model_dump())
    return _lane_out(lane)


@staff.get("/regional/lanes")
def list_lanes(user: User = CONFIGURE, db: Session = Depends(get_db)):
    return [_lane_out(x) for x in db.scalars(select(ShippingLane).where(ShippingLane.org_id == user.org_id).order_by(ShippingLane.id))]


@staff.post("/regional/lanes/{lane_id}/active")
def lane_active(lane_id: int, body: ActiveIn, user: User = CONFIGURE, db: Session = Depends(get_db)):
    with _tx(db):
        lane = regional.set_lane_active(db, user, lane_id, body.is_active)
    return _lane_out(lane)


@staff.post("/regional/restrictions", status_code=201)
def create_restriction(body: RestrictionIn, user: User = CONFIGURE, db: Session = Depends(get_db)):
    with _tx(db):
        r = regional.create_restriction(db, user, body.model_dump())
    return {"id": r.id, "product_id": r.product_id, "category_id": r.category_id, "destination_region_code": r.destination_region_code,
            "reason": r.reason}


@staff.get("/regional/restrictions")
def list_restrictions(user: User = CONFIGURE, db: Session = Depends(get_db)):
    return [{"id": r.id, "product_id": r.product_id, "category_id": r.category_id, "destination_region_code": r.destination_region_code,
             "reason": r.reason} for r in db.scalars(select(ShippingRestriction).where(ShippingRestriction.org_id == user.org_id))]


# --- shop (public) -----------------------------------------------------------------------------------------------------------------

@shop.get("/skus/{sku_id}/compare")
def shop_compare(org_code: str, sku_id: int, location_id: int, postal_code: str | None = PIN, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    with _tx(db):
        out = svc.compare(db, org.id, sku_id, location_id, postal_code, audience="customer")
    return money_json(out)


@shop.get("/products/{product_id}/best-deal")
def shop_best_deal(org_code: str, product_id: int, location_id: int, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    with _tx(db):
        out = svc.best_deal(db, org.id, product_id, location_id)
    return money_json(out)


@shop.get("/skus/{sku_id}/delivery-options")
def shop_delivery_options(org_code: str, sku_id: int, postal_code: str = Query(pattern=r"^\d{6}$"), region: str | None = None,
                          quantity: int = Query(1, ge=1, le=100), db: Session = Depends(get_db)):
    org = _org(db, org_code)
    with _tx(db):
        out = regional.delivery_options(db, org.id, sku_id, postal_code, region, quantity)
    return money_json(out)


@shop.get("/regions")
def shop_regions(org_code: str, all: bool = False, db: Session = Depends(get_db)):
    """Regions with products originating there (all=true: the full reference list for pickers)."""
    org = _org(db, org_code)
    if all:
        return list(regions.REGIONS.values())
    return regional.region_summary(db, org.id)


@shop.get("/regional-products")
def shop_regional_products(org_code: str, region: str | None = None, collection: str | None = None, q: str | None = Query(None, max_length=100),
                           category_id: int | None = None, lang: str | None = None, location_id: int | None = None,
                           postal_code: str | None = PIN, limit: int = Query(24, ge=1, le=100), offset: int = Query(0, ge=0),
                           db: Session = Depends(get_db)):
    org = _org(db, org_code)
    with _tx(db):
        out = regional.regional_products(db, org.id, region_value=region, collection_slug=collection, q=q, category_id=category_id,
                                         lang=lang, location_id=location_id, postal_code=postal_code, limit=limit, offset=offset)
    return money_json(out)


@shop.get("/regional-collections")
def shop_collections(org_code: str, region: str | None = None, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    stmt = select(RegionalCollection).where(RegionalCollection.org_id == org.id, RegionalCollection.is_active)
    if region:
        code = regions.resolve(region)
        stmt = stmt.where(RegionalCollection.region_code == (code or "-"))
    return [{"slug": c.slug, "name": c.name, "description": c.description, "region_code": c.region_code,
             "region_name": regions.name(c.region_code)} for c in db.scalars(stmt.order_by(RegionalCollection.name))]


@shop.get("/products/{product_id}/origin")
def shop_origin(org_code: str, product_id: int, lang: str | None = None, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    with _tx(db):
        out = regional.product_origin(db, org.id, product_id, lang)
    return out


# --- customer: price-drop watches ---------------------------------------------------------------------------------------------------

@customer.get("/price-watches")
def list_watches(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    return money_json([{"sku_id": w.sku_id, "price_at_watch": w.price_at_watch, "created_at": w.created_at}
                       for w in db.scalars(select(PriceWatch).where(PriceWatch.customer_id == c.id).order_by(PriceWatch.id))])


@customer.put("/price-watches/{sku_id}")
def add_watch(sku_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        w = svc.watch(db, c, sku_id)
    return money_json({"sku_id": w.sku_id, "price_at_watch": w.price_at_watch})


@customer.delete("/price-watches/{sku_id}", status_code=204)
def remove_watch(sku_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        svc.unwatch(db, c, sku_id)
