"""Phase 5 regional products: origin metadata, localized text, state collections, shipping lanes and restrictions,
fulfillment-origin selection and regional discovery.

Promise rule: an option is `orderable_online` only when today's checkout can take it, which means a sellable branch whose
own local delivery area (serviceable postal codes) includes the customer's PIN and which has the stock. Cross-region
lanes produce a fee and ETA *quote* with `orderable_online: false`, because checkout and last-mile delivery do not yet
carry an order across regions. A region with neither is reported as unsupported and is never implied to be served.
"""
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.permissions import Perm, has_permission
from app.models import (
    BranchCommerceSettings, Category, Location, Product, ProductOrigin, RegionalCollection, RegionalCollectionItem, ShippingLane,
    ShippingRestriction, Sku, User,
)
from app.models.common import utcnow
from app.services import audit, commerce, regions
from app.services.pricing import location_region, money
from app.services.transfers import TransferError


def _require(user: User, perm: Perm) -> None:
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")


def _product(db: Session, org_id: int, product_id: int) -> Product:
    p = db.scalar(select(Product).where(Product.id == product_id, Product.org_id == org_id))
    if p is None:
        raise TransferError(404, "Product not found")
    return p


# --- origin metadata -----------------------------------------------------------------------------------------------------------

def set_origin(db: Session, user: User, product_id: int, body: dict) -> ProductOrigin:
    _require(user, Perm.CATALOG_WRITE)
    p = _product(db, user.org_id, product_id)
    code = regions.require(body["region_code"], "region_code")
    langs = body.get("localized") or {}
    for lang, text in langs.items():
        if lang not in regions.LANGUAGES:
            raise TransferError(422, f"Unsupported language code {lang!r}")
        if not isinstance(text, dict) or not text.get("name") or set(text) - {"name", "description"}:
            raise TransferError(422, f"localized.{lang} needs a name and an optional description")
        if len(text["name"]) > 300 or len(text.get("description") or "") > 5000:
            raise TransferError(422, f"localized.{lang} is too long")
    primary = body.get("primary_language") or "en"
    if primary not in regions.LANGUAGES:
        raise TransferError(422, f"Unsupported language code {primary!r}")
    o = db.scalar(select(ProductOrigin).where(ProductOrigin.product_id == p.id).with_for_update())
    if o is None:
        o = ProductOrigin(org_id=user.org_id, product_id=p.id, updated_by=user.id)
        db.add(o)
    o.region_code, o.locality, o.specialty = code, body.get("locality"), body.get("specialty")
    o.is_regional_brand, o.gi_registration = bool(body.get("is_regional_brand")), body.get("gi_registration")
    o.primary_language, o.localized, o.updated_by = primary, langs, user.id
    db.flush()
    audit.record(db, user, user.org_id, "product.origin_set", "product", p.id, None,
                 {"region_code": code, "languages": sorted(langs), "gi_registration": o.gi_registration})
    return o


def origin_view(o: ProductOrigin | None, lang: str | None = None) -> dict | None:
    if o is None:
        return None
    text = (o.localized or {}).get(lang or "") or None
    return {"region_code": o.region_code, "region_name": regions.name(o.region_code), "locality": o.locality,
            "specialty": o.specialty, "is_regional_brand": o.is_regional_brand, "gi_registration": o.gi_registration,
            "primary_language": o.primary_language, "languages": sorted((o.localized or {}).keys()),
            "localized": ({"language": lang, **text} if text else None)}


# --- collections (state-specific categories) ----------------------------------------------------------------------------------

def create_collection(db: Session, user: User, body: dict) -> RegionalCollection:
    _require(user, Perm.CATALOG_WRITE)
    c = RegionalCollection(org_id=user.org_id, region_code=regions.require(body["region_code"]), slug=body["slug"].strip().lower(),
                           name=body["name"].strip(), description=body.get("description"))
    db.add(c)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "A collection with this slug exists")
    for i, pid in enumerate(body.get("product_ids") or []):
        add_to_collection(db, user, c.id, pid, i)
    audit.record(db, user, user.org_id, "regional_collection.created", "regional_collection", c.id, None, {"slug": c.slug})
    return c


def add_to_collection(db: Session, user: User, collection_id: int, product_id: int, sort_order: int = 0) -> None:
    _require(user, Perm.CATALOG_WRITE)
    c = db.scalar(select(RegionalCollection).where(RegionalCollection.id == collection_id, RegionalCollection.org_id == user.org_id))
    if c is None:
        raise TransferError(404, "Collection not found")
    _product(db, user.org_id, product_id)
    o = db.scalar(select(ProductOrigin).where(ProductOrigin.product_id == product_id))
    if o is None or o.region_code != c.region_code:
        raise TransferError(409, f"Only products recorded as originating from {regions.name(c.region_code)} can join this collection")
    if db.scalar(select(RegionalCollectionItem.id).where(RegionalCollectionItem.collection_id == c.id,
                                                        RegionalCollectionItem.product_id == product_id)) is None:
        db.add(RegionalCollectionItem(collection_id=c.id, product_id=product_id, sort_order=sort_order))
        db.flush()


# --- lanes and restrictions ------------------------------------------------------------------------------------------------------

def create_lane(db: Session, user: User, body: dict) -> ShippingLane:
    _require(user, Perm.COMMERCE_CONFIGURE)
    loc = db.scalar(select(Location).where(Location.id == body["origin_location_id"], Location.org_id == user.org_id, Location.is_active))
    if loc is None:
        raise TransferError(404, "Origin location not found")
    dest = regions.require(body["destination_region_code"], "destination_region_code")
    if body["eta_max_days"] < body["eta_min_days"]:
        raise TransferError(422, "eta_max_days must be at least eta_min_days")
    lane = ShippingLane(org_id=user.org_id, origin_location_id=loc.id, destination_region_code=dest, base_fee=money(body["base_fee"]),
                        per_kg_fee=money(body.get("per_kg_fee") or 0), max_weight_kg=body.get("max_weight_kg"),
                        eta_min_days=body["eta_min_days"], eta_max_days=body["eta_max_days"], created_by=user.id)
    db.add(lane)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "A lane from this origin to this region exists")
    audit.record(db, user, user.org_id, "shipping_lane.created", "shipping_lane", lane.id, loc.id,
                 {"destination": dest, "base_fee": str(lane.base_fee), "per_kg_fee": str(lane.per_kg_fee)})
    return lane


def set_lane_active(db: Session, user: User, lane_id: int, active: bool) -> ShippingLane:
    _require(user, Perm.COMMERCE_CONFIGURE)
    lane = db.scalar(select(ShippingLane).where(ShippingLane.id == lane_id, ShippingLane.org_id == user.org_id))
    if lane is None:
        raise TransferError(404, "Lane not found")
    lane.is_active = active
    audit.record(db, user, user.org_id, "shipping_lane.updated", "shipping_lane", lane.id, lane.origin_location_id, {"is_active": active})
    return lane


def create_restriction(db: Session, user: User, body: dict) -> ShippingRestriction:
    _require(user, Perm.COMMERCE_CONFIGURE)
    pid, cid = body.get("product_id"), body.get("category_id")
    if (pid is None) == (cid is None):
        raise TransferError(422, "Give exactly one of product_id or category_id")
    if pid is not None:
        _product(db, user.org_id, pid)
    elif db.scalar(select(Category.id).where(Category.id == cid, Category.org_id == user.org_id)) is None:
        raise TransferError(404, "Category not found")
    dest = regions.require(body["destination_region_code"]) if body.get("destination_region_code") else None
    r = ShippingRestriction(org_id=user.org_id, product_id=pid, category_id=cid, destination_region_code=dest, reason=body["reason"],
                            created_by=user.id)
    db.add(r)
    db.flush()
    audit.record(db, user, user.org_id, "shipping_restriction.created", "shipping_restriction", r.id, None,
                 {"product_id": pid, "category_id": cid, "destination": dest, "reason": r.reason})
    return r


def _category_chain(db: Session, org_id: int, category_id: int) -> set[int]:
    parents = dict(db.execute(select(Category.id, Category.parent_id).where(Category.org_id == org_id)).all())
    out, cur = set(), category_id
    while cur is not None and cur not in out:
        out.add(cur)
        cur = parents.get(cur)
    return out


def restriction_for(db: Session, org_id: int, product: Product, origin_region: str | None, dest_region: str) -> str | None:
    """Reason this product may not travel from origin_region to dest_region (None = allowed)."""
    if origin_region == dest_region:
        return None
    cats = _category_chain(db, org_id, product.category_id)
    for r in db.scalars(select(ShippingRestriction).where(
            ShippingRestriction.org_id == org_id,
            or_(ShippingRestriction.product_id == product.id, ShippingRestriction.category_id.in_(cats)),
            or_(ShippingRestriction.destination_region_code.is_(None), ShippingRestriction.destination_region_code == dest_region))):
        return r.reason
    return None


# --- fulfillment-origin selection -------------------------------------------------------------------------------------------------

def delivery_options(db: Session, org_id: int, sku_id: int, postal_code: str, region_value: str | None, quantity: int = 1) -> dict:
    row = db.execute(commerce.sellable_skus_stmt(org_id).where(Sku.id == sku_id)).first()
    if row is None:
        raise TransferError(404, "Product not found")
    sku, product = row
    dest = regions.resolve(region_value) if region_value else None
    if region_value and dest is None:
        raise TransferError(422, f"Unknown region {region_value!r}")
    options, blocked = [], []
    # 1. local delivery from a branch whose own delivery area covers this PIN (the path checkout supports today)
    for loc, s in db.execute(commerce.sellable_branches(db, org_id).add_columns(BranchCommerceSettings)).all():
        if not (s.delivery_enabled and s.delivery_fee is not None and postal_code in (s.serviceable_postal_codes or [])):
            continue
        dest = dest or location_region(db, loc)
        avail = commerce.availability(db, loc.id, [sku.id]).get(sku.id, 0)
        options.append({"kind": "local_delivery", "origin_location_id": loc.id, "origin_name": loc.name,
                        "origin_region_code": location_region(db, loc), "fee": money(s.delivery_fee), "currency": s.currency,
                        "eta_days": None, "availability": commerce.stock_label(avail, quantity),
                        "orderable_online": avail >= quantity, "note": None if avail >= quantity else "Out of stock at this store"})
    # 2. cross-region lanes into the destination region (quotes only)
    if dest is not None:
        lanes = db.execute(select(ShippingLane, Location).join(Location, Location.id == ShippingLane.origin_location_id).where(
            ShippingLane.org_id == org_id, ShippingLane.is_active, ShippingLane.destination_region_code == dest, Location.is_active)).all()
        for lane, loc in lanes:
            origin_region = location_region(db, loc)
            why = restriction_for(db, org_id, product, origin_region, dest)
            if why:
                blocked.append({"origin_name": loc.name, "origin_region_code": origin_region, "reason": why})
                continue
            avail = commerce.availability(db, loc.id, [sku.id]).get(sku.id, 0)
            if avail < quantity:
                continue
            weight = Decimal(sku.weight_kg) * quantity if sku.weight_kg is not None else None
            if lane.max_weight_kg is not None and weight is not None and weight > lane.max_weight_kg:
                blocked.append({"origin_name": loc.name, "origin_region_code": origin_region, "reason": "exceeds the lane's weight limit"})
                continue
            fee, note = None, "Delivery from another region is not yet available at checkout"
            if lane.per_kg_fee == 0:
                fee = money(lane.base_fee)
            elif weight is not None:
                fee = money(lane.base_fee + lane.per_kg_fee * weight.to_integral_value(rounding=ROUND_CEILING))
            else:
                note = "Fee depends on weight, which is not recorded for this item; " + note[0].lower() + note[1:]
            options.append({"kind": "cross_region", "origin_location_id": loc.id, "origin_name": loc.name,
                            "origin_region_code": origin_region, "fee": fee, "currency": "INR",
                            "eta_days": [lane.eta_min_days, lane.eta_max_days], "availability": "available",
                            "orderable_online": False, "note": note})
    orderable = [o for o in options if o["orderable_online"]]
    if orderable:
        status, chosen = "deliverable", min(orderable, key=lambda o: (o["fee"], o["origin_location_id"]))
    elif any(o["kind"] == "cross_region" for o in options):
        status = "quote_only"
        chosen = min((o for o in options if o["kind"] == "cross_region"),
                     key=lambda o: (o["fee"] is None, o["fee"] or 0, o["eta_days"][1]))
    elif options:
        status, chosen = "out_of_stock", None
    else:
        status, chosen = ("restricted" if blocked else "not_available_in_your_area"), None
    return {"sku_id": sku.id, "product_id": product.id, "postal_code": postal_code, "destination_region_code": dest,
            "status": status, "selected_origin": chosen, "options": options, "restricted": blocked}


# --- discovery -----------------------------------------------------------------------------------------------------------------

def region_summary(db: Session, org_id: int) -> list[dict]:
    """Regions with at least one sellable product recorded as originating there (origin only; not a delivery claim)."""
    sellable = commerce.sellable_skus_stmt(org_id).with_only_columns(Sku.product_id)
    rows = db.execute(select(ProductOrigin.region_code, func.count(ProductOrigin.id)).where(
        ProductOrigin.org_id == org_id, ProductOrigin.product_id.in_(sellable)).group_by(ProductOrigin.region_code)).all()
    return sorted(({"region_code": code, "region_name": regions.name(code), "product_count": n} for code, n in rows),
                  key=lambda r: r["region_name"] or r["region_code"])


def regional_products(db: Session, org_id: int, *, region_value: str | None, collection_slug: str | None, q: str | None,
                      category_id: int | None, lang: str | None, location_id: int | None, postal_code: str | None,
                      limit: int, offset: int) -> list[dict]:
    sellable = commerce.sellable_skus_stmt(org_id).with_only_columns(Sku.product_id)
    stmt = select(Product, ProductOrigin).join(ProductOrigin, ProductOrigin.product_id == Product.id).where(
        Product.org_id == org_id, Product.id.in_(sellable))
    if region_value:
        stmt = stmt.where(ProductOrigin.region_code == regions.require(region_value))
    if collection_slug:
        c = db.scalar(select(RegionalCollection).where(RegionalCollection.org_id == org_id, RegionalCollection.slug == collection_slug,
                                                       RegionalCollection.is_active))
        if c is None:
            raise TransferError(404, "Collection not found")
        stmt = stmt.where(Product.id.in_(select(RegionalCollectionItem.product_id).where(RegionalCollectionItem.collection_id == c.id)))
    if category_id is not None:
        stmt = stmt.where(Product.category_id.in_(commerce.category_ids_with_children(db, org_id, category_id)))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Product.name.ilike(like), ProductOrigin.specialty.ilike(like), ProductOrigin.locality.ilike(like),
                              cast(cast(ProductOrigin.localized, JSONB), Text).ilike(like)))   # jsonb text keeps non-ASCII unescaped
    rows = db.execute(stmt.order_by(Product.name, Product.id).limit(limit).offset(offset)).all()
    if location_id is not None:
        commerce.sellable_branch(db, org_id, location_id)
    out = []
    for p, o in rows:
        skus = db.execute(commerce.sellable_skus_stmt(org_id).where(Product.id == p.id).order_by(Sku.id)).all()
        avail = commerce.availability(db, location_id, [s.id for s, _ in skus]) if location_id is not None else {}
        item = {"product_id": p.id, "name": p.name, "origin": origin_view(o, lang),
                "skus": [{"id": s.id, "code": s.code, "price": s.price,
                          "availability": "unknown" if location_id is None else commerce.stock_label(avail.get(s.id, 0))}
                         for s, _ in skus]}
        if postal_code and skus:
            d = delivery_options(db, org_id, skus[0][0].id, postal_code, None)
            item["delivery_to_you"] = {"status": d["status"], "orderable_online": d["status"] == "deliverable"}
        out.append(item)
    return out


def product_origin(db: Session, org_id: int, product_id: int, lang: str | None) -> dict:
    if db.execute(commerce.sellable_skus_stmt(org_id).where(Product.id == product_id)).first() is None:
        raise TransferError(404, "Product not found")
    o = db.scalar(select(ProductOrigin).where(ProductOrigin.product_id == product_id, ProductOrigin.org_id == org_id))
    return {"product_id": product_id, "origin": origin_view(o, lang), "recorded": o is not None, "as_of": utcnow()}
