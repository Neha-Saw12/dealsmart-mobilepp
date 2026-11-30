"""Phase 7A endpoints.

/shop/{org_code}/...  public catalog (no quantities exposed)
/customer/...         customer token only (kind=customer); own data only
/orders/...           staff (orders:*), location-scoped
"""
from contextlib import contextmanager
from decimal import Decimal

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.api.v1.auth import client_ip
from app.core.config import settings
from app.core.ratelimit import limiter
from app.core.db import get_db
from app.core.deps import get_scoped_location, require_permission
from app.core.permissions import Perm
from app.core.security import burn_password_check, create_customer_token, decode_access_token, verify_password
from app.models import (
    BranchCommerceSettings, CampaignBanner, Category, Customer, CustomerAddress, CustomerProductView, CustomerStatus, LocationType, Order, OrderException,
    OrderExceptionKind, OrderItem, OrderStatus, OrderStatusEvent, Organization, PaymentStatus, Product, Sku, User,
)
from app.models.common import utcnow
from app.schemas import (
    AddressIn, AddressOut, CampaignBannerOut, CartItemIn, CartLocationIn, CartQtyIn, CheckoutIn, CommerceSettingsIn, CommerceSettingsOut,
    CustomerLoginIn, CustomerOut, CustomerRegisterIn, CustomerUpdate, OrderAdvanceIn, OrderEventOut, OrderExceptionIn,
    OrderExceptionOut, OrderOut, OrderSummaryOut, PaymentRecordIn, PicksIn, PlaceOrderIn, ReasonIn, ResolveIn,
    ShopBranchOut, ShopCategoryOut, ShopProductOut, TokenOut, SearchSuggestionItem, SearchSuggestionsOut,
)
from app.schemas.customer_care import AcceptedOut, RegisterConfirmIn
from app.services import audit, commerce, customer_account
from app.services.transfers import TransferError

shop = APIRouter(prefix="/shop/{org_code}", tags=["shop"])
customer = APIRouter(prefix="/customer", tags=["customer"])
orders = APIRouter(prefix="/orders", tags=["orders"])
bearer = HTTPBearer(auto_error=False)


def money_json(v):
    """Money stays exact: Decimals are returned as strings, never floats (untyped cart / quote payloads)."""
    from decimal import Decimal
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, dict):
        return {k: money_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [money_json(x) for x in v]
    return v


@contextmanager
def _tx(db: Session):
    try:
        yield
        db.commit()
    except TransferError as e:
        db.rollback()
        raise HTTPException(e.status_code, e.detail)
    except Exception:
        db.rollback()
        raise


# --- customer auth --------------------------------------------------------------------------------------

def _rate_limit(request: Request, email: str, scope: str = "customer_auth") -> None:
    """Sliding windows shared by every API worker (app/core/ratelimit.py): per client address + e-mail, per e-mail from
    any address (rotating addresses must not help) and per client address across e-mails (credential stuffing). The
    client address is the trusted-proxy-aware one: behind the TLS proxy the peer is always the proxy."""
    ip, em = client_ip(request), email.strip().lower()
    for key, n in ((f"{scope}|{ip}|{em}", settings.customer_auth_attempts_per_minute),
                   (f"{scope}|acct|{em}", settings.customer_auth_attempts_per_account_per_minute),
                   (f"{scope}|ip|{ip}", settings.customer_auth_attempts_per_ip_per_minute)):
        if not limiter.hit(key, n, 60):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts; try again in a minute")


def current_customer(creds: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)) -> Customer:
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    if creds is None:
        raise unauthorized
    try:
        payload = decode_access_token(creds.credentials)
    except jwt.PyJWTError:
        raise unauthorized
    if payload.get("kind") != "customer":       # staff tokens never act as customers either
        raise unauthorized
    c = db.get(Customer, int(payload["sub"]))
    if c is None or c.org_id != payload.get("org") or c.status != CustomerStatus.ACTIVE:
        raise unauthorized
    if payload.get("ver", 0) != (c.token_version or 0):      # password reset / change, or signed out everywhere
        raise unauthorized
    return c


def optional_customer(creds: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)) -> Customer | None:
    if creds is None:
        return None
    try:
        payload = decode_access_token(creds.credentials)
    except Exception:
        return None
    if payload.get("kind") != "customer":
        return None
    try:
        c = db.get(Customer, int(payload["sub"]))
    except Exception:
        return None
    if c is None or c.org_id != payload.get("org") or c.status != CustomerStatus.ACTIVE:
        return None
    if payload.get("ver", 0) != (c.token_version or 0):
        return None
    return c


REGISTER_ACCEPTED = ("Check your e-mail: we sent a code to finish creating your account. It expires in {m} minutes. "
                     "If this e-mail already has an account, the message explains how to sign in instead.")


@customer.post("/auth/register", response_model=AcceptedOut, status_code=202)
def register(body: CustomerRegisterIn, request: Request, db: Session = Depends(get_db)):
    """Same reply whether or not the e-mail has an account (no enumeration); the account is usable after /confirm."""
    _rate_limit(request, body.email, "customer_register")
    with _tx(db):
        customer_account.register(db, body.org_code, body.full_name, body.email, body.phone, body.password)
    return AcceptedOut(message=REGISTER_ACCEPTED.format(m=settings.customer_verify_code_minutes))


@customer.post("/auth/register/confirm", response_model=TokenOut)
def register_confirm(body: RegisterConfirmIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, body.email, "customer_register_confirm")
    c = customer_account.confirm_registration(db, body.org_code, body.email, body.code, body.password)
    db.commit()                                  # also persists a failed attempt (attempt counter / voided code)
    if c is None:
        raise HTTPException(400, customer_account.GENERIC)
    return TokenOut(access_token=create_customer_token(c.id, c.org_id, c.token_version or 0))


@customer.post("/auth/login", response_model=TokenOut)
def login(body: CustomerLoginIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, body.email)
    c = db.scalar(select(Customer).join(Organization, Organization.id == Customer.org_id).where(
        Organization.code == body.org_code, Customer.email == body.email.lower()))
    if c is None:
        burn_password_check(body.password)                      # same cost: no account enumeration by timing
    ok = c is not None and verify_password(body.password, c.password_hash)   # pending / suspended: same work, same reply
    if not ok or c.status != CustomerStatus.ACTIVE:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    return TokenOut(access_token=create_customer_token(c.id, c.org_id, c.token_version or 0))


@customer.get("/me", response_model=CustomerOut)
def me(c: Customer = Depends(current_customer)):
    return c


@customer.patch("/me", response_model=CustomerOut)
def update_me(body: CustomerUpdate, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(c, k, v)
    db.commit()
    return c


# --- addresses ------------------------------------------------------------------------------------------------

def _addresses(db: Session, c: Customer):
    return select(CustomerAddress).where(CustomerAddress.customer_id == c.id, CustomerAddress.is_deleted.is_(False))


@customer.get("/addresses", response_model=list[AddressOut])
def list_addresses(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    return db.scalars(_addresses(db, c).order_by(CustomerAddress.id)).all()


@customer.post("/addresses", response_model=AddressOut, status_code=201)
def add_address(body: AddressIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    if db.scalar(select(func.count()).select_from(_addresses(db, c).subquery())) >= 20:
        raise HTTPException(422, "At most 20 saved addresses")
    if body.is_default:
        for a in db.scalars(_addresses(db, c)):
            a.is_default = False
    a = CustomerAddress(customer_id=c.id, **body.model_dump())
    db.add(a)
    db.commit()
    return a


def _own_address(db: Session, c: Customer, address_id: int) -> CustomerAddress:
    a = db.scalar(_addresses(db, c).where(CustomerAddress.id == address_id))
    if a is None:
        raise HTTPException(404, "Address not found")
    return a


@customer.put("/addresses/{address_id}", response_model=AddressOut)
def update_address(address_id: int, body: AddressIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    a = _own_address(db, c, address_id)
    if body.is_default:
        for x in db.scalars(_addresses(db, c)):
            x.is_default = False
    for k, v in body.model_dump().items():
        setattr(a, k, v)
    db.commit()
    return a


@customer.delete("/addresses/{address_id}", status_code=204)
def delete_address(address_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    a = _own_address(db, c, address_id)
    a.is_deleted, a.is_default = True, False   # soft delete: order snapshots already hold their copy
    db.commit()
    return Response(status_code=204)


# --- recently viewed products (Phase 3 Discovery) -------------------------------------------------------------

@customer.post("/recently-viewed/{product_id}", status_code=200)
def record_product_view(product_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    prod = db.scalar(select(Product).where(
        Product.id == product_id, Product.org_id == c.org_id, Product.status == "active", Product.is_visible.is_(True),
    ))
    if prod is None:
        raise HTTPException(404, "Product not found")

    # Avoid duplicate consecutive entries
    latest = db.scalar(select(CustomerProductView).where(
        CustomerProductView.customer_id == c.id, CustomerProductView.org_id == c.org_id,
    ).order_by(CustomerProductView.id.desc()).limit(1))

    now = utcnow()
    if latest is not None and latest.product_id == product_id:
        latest.viewed_at = now
    else:
        db.add(CustomerProductView(org_id=c.org_id, customer_id=c.id, product_id=product_id, viewed_at=now))

    # Capped history per customer (max 50 views)
    count = db.scalar(select(func.count()).select_from(CustomerProductView).where(
        CustomerProductView.customer_id == c.id, CustomerProductView.org_id == c.org_id,
    )) or 0
    if count > 50:
        cutoff = db.scalar(select(CustomerProductView.id).where(
            CustomerProductView.customer_id == c.id, CustomerProductView.org_id == c.org_id,
        ).order_by(CustomerProductView.id.desc()).offset(50).limit(1))
        if cutoff:
            from sqlalchemy import delete
            db.execute(delete(CustomerProductView).where(
                CustomerProductView.customer_id == c.id, CustomerProductView.org_id == c.org_id, CustomerProductView.id <= cutoff,
            ))

    db.commit()
    return {"status": "ok"}


@customer.get("/recently-viewed", response_model=list[ShopProductOut])
def get_recently_viewed(location_id: int | None = None, limit: int = Query(15, le=50),
                        c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    view_sub = (select(CustomerProductView.product_id, func.max(CustomerProductView.viewed_at).label("last_viewed"))
                .where(CustomerProductView.customer_id == c.id, CustomerProductView.org_id == c.org_id)
                .group_by(CustomerProductView.product_id)
                .order_by(func.max(CustomerProductView.viewed_at).desc()).limit(limit)).subquery()

    prod_ids = list(db.scalars(select(view_sub.c.product_id).order_by(view_sub.c.last_viewed.desc())))
    if not prod_ids:
        return []

    rank = {pid: i for i, pid in enumerate(prod_ids)}
    rows = db.execute(commerce.sellable_skus_stmt(c.org_id).where(Product.id.in_(prod_ids)).order_by(Product.name, Sku.id)).all()
    with _tx(db):
        out = _products(db, c.org_id, location_id, rows)
    out.sort(key=lambda p: rank.get(p.id, 999))
    return out


@customer.delete("/recently-viewed", status_code=204)
def clear_recently_viewed(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    from sqlalchemy import delete
    db.execute(delete(CustomerProductView).where(CustomerProductView.customer_id == c.id, CustomerProductView.org_id == c.org_id))
    db.commit()
    return Response(status_code=204)


# --- public catalog -----------------------------------------------------------------------------------------------

def _org(db: Session, org_code: str) -> Organization:
    org = db.scalar(select(Organization).where(Organization.code == org_code))
    if org is None:
        raise HTTPException(404, "Store not found")
    return org


@shop.get("/branches", response_model=list[ShopBranchOut])
def shop_branches(org_code: str, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    # sellable_branches already joins each branch's settings: read both in the same query
    rows = db.execute(commerce.sellable_branches(db, org.id).add_columns(BranchCommerceSettings).order_by(commerce.Location.name)).all()
    return [ShopBranchOut(id=loc.id, name=loc.name, city=loc.city, pickup=s.pickup_enabled,
                          delivery=s.delivery_enabled and s.delivery_fee is not None, currency=s.currency) for loc, s in rows]


@shop.get("/banners", response_model=list[CampaignBannerOut])
def shop_banners(org_code: str, location_id: int | None = None, limit: int = Query(10, le=50), db: Session = Depends(get_db)):
    org = _org(db, org_code)
    now = utcnow()
    stmt = select(CampaignBanner).where(
        CampaignBanner.org_id == org.id,
        CampaignBanner.is_active.is_(True),
    )
    stmt = stmt.where(
        (CampaignBanner.start_at.is_(None)) | (CampaignBanner.start_at <= now)
    ).where(
        (CampaignBanner.end_at.is_(None)) | (CampaignBanner.end_at >= now)
    )
    if location_id is not None:
        from app.models import Location
        loc = db.get(Location, location_id)
        region_id = loc.region_id if loc else None
        stmt = stmt.where(
            (CampaignBanner.location_id == location_id) |
            ((CampaignBanner.location_id.is_(None)) & (CampaignBanner.region_id == region_id)) |
            ((CampaignBanner.location_id.is_(None)) & (CampaignBanner.region_id.is_(None)))
        )
    else:
        stmt = stmt.where(CampaignBanner.location_id.is_(None), CampaignBanner.region_id.is_(None))

    stmt = stmt.order_by(CampaignBanner.priority.desc(), CampaignBanner.id.desc()).limit(limit)
    return list(db.scalars(stmt))


@shop.get("/categories", response_model=list[ShopCategoryOut])
def shop_categories(org_code: str, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    from app.services.media import public_url
    hidden = commerce.hidden_categories_select(org.id)
    return [ShopCategoryOut(id=c.id, name=c.name, slug=c.slug, parent_id=c.parent_id, image_url=public_url(c.image_key), sort_order=c.sort_order)
            for c in db.scalars(select(Category).where(Category.org_id == org.id, Category.id.not_in(hidden))
                                .order_by(Category.sort_order, Category.name))]


def _products(db: Session, org_id: int, location_id: int | None, rows) -> list[ShopProductOut]:
    by_product: dict[int, tuple[Product, list[Sku]]] = {}
    for sku, prod in rows:
        by_product.setdefault(prod.id, (prod, []))[1].append(sku)
    avail = {}
    if location_id is not None:
        commerce.sellable_branch(db, org_id, location_id)
        avail = commerce.availability(db, location_id, [s.id for _, skus in by_product.values() for s in skus])
    from app.models import ProductImage
    from app.services.media import public_url
    images: dict[int, list] = {}
    for i in db.scalars(select(ProductImage).where(ProductImage.product_id.in_(list(by_product)))
                        .order_by(ProductImage.is_primary.desc(), ProductImage.sort_order, ProductImage.id)):
        images.setdefault(i.product_id, []).append({"url": public_url(i.storage_key), "thumb_url": public_url(i.thumb_key),
                                                    "alt_text": i.alt_text, "width": i.width, "height": i.height})
    from app.services.aftersales import ratings
    stars = ratings(db, list(by_product))
    return [ShopProductOut(id=p.id, name=p.name, description=p.description, category_id=p.category_id, tax_rate_pct=p.tax_rate_pct,
                           images=images.get(p.id, []), primary_image_url=(images.get(p.id) or [{}])[0].get("url"),
                           rating_avg=stars.get(p.id, (None, 0))[0], rating_count=stars.get(p.id, (None, 0))[1],
                           skus=[{"id": s.id, "code": s.code, "barcode": s.barcode, "attributes": s.attributes, "price": s.price,
                                  "availability": "unknown" if location_id is None else
                                  ("available" if avail.get(s.id, 0) > 0 else "out_of_stock")} for s in skus])
            for p, skus in by_product.values()]


@shop.get("/products", response_model=list[ShopProductOut])
def shop_products(org_code: str, location_id: int | None = None, category_id: int | None = None, q: str | None = None,
                  ids: str | None = None,
                  min_price: Decimal | None = None, max_price: Decimal | None = None,
                  in_stock: bool = False, limit: int = Query(24, le=100), offset: int = 0,
                  sort: str = Query("name", pattern="^(name|newest|price_low|price_high)$"), db: Session = Depends(get_db)):
    org = _org(db, org_code)
    pstmt = select(Product.id).where(Product.org_id == org.id, Product.id.in_(
        commerce.sellable_skus_stmt(org.id).with_only_columns(Sku.product_id)))
    if ids is not None:
        id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()]
        if not id_list:
            return []
        pstmt = pstmt.where(Product.id.in_(id_list))
    if category_id is not None:
        pstmt = pstmt.where(Product.category_id.in_(commerce.category_ids_with_children(db, org.id, category_id)))
    if q:
        clean_q = q.strip()
        tokens = clean_q.split()
        from sqlalchemy import and_, or_
        conditions = [Product.name.ilike(f"%{clean_q}%")]
        if len(tokens) > 1:
            token_conds = [Product.name.ilike(f"%{t}%") for t in tokens if len(t) >= 2]
            if token_conds:
                conditions.append(and_(*token_conds))
        if len(clean_q) >= 4 and clean_q.endswith(("s", "es")):
            stem = clean_q.rstrip("es") if clean_q.endswith("es") else clean_q.rstrip("s")
            if len(stem) >= 3:
                conditions.append(Product.name.ilike(f"%{stem}%"))
        pstmt = pstmt.where(or_(*conditions))
    # Phase 8A: customer app sorting (newest = catalog creation time; price = lowest sellable SKU price)
    min_price_sub = (select(func.min(Sku.price)).where(Sku.product_id == Product.id, Sku.is_active, Sku.price > 0)
                     .correlate(Product).scalar_subquery())
    if min_price is not None:
        pstmt = pstmt.where(min_price_sub >= min_price)
    if max_price is not None:
        pstmt = pstmt.where(min_price_sub <= max_price)
    order = {"name": (Product.name, Product.id), "newest": (Product.created_at.desc(), Product.id.desc()),
             "price_low": (min_price_sub.asc(), Product.name, Product.id), "price_high": (min_price_sub.desc(), Product.name, Product.id)}[sort]
    ids = list(db.scalars(pstmt.order_by(*order).limit(limit).offset(offset)))
    rank = {pid: i for i, pid in enumerate(ids)}
    with _tx(db):
        out = _products(db, org.id, location_id, db.execute(commerce.sellable_skus_stmt(org.id).where(Product.id.in_(ids))
                                                             .order_by(Product.name, Sku.id)).all())
    out.sort(key=lambda p: rank[p.id])
    if in_stock and location_id is not None:
        out = [p for p in out if any(s.availability == "available" for s in p.skus)]
    return out


@shop.get("/search/suggestions", response_model=SearchSuggestionsOut)
def search_suggestions(org_code: str, q: str = Query(..., min_length=1), limit: int = Query(8, le=20),
                       db: Session = Depends(get_db)):
    org = _org(db, org_code)
    clean_q = q.strip().lower()
    items: list[SearchSuggestionItem] = []
    seen_texts = set()

    # 1. Matching categories
    cats = db.execute(
        select(Category.id, Category.name)
        .where(Category.org_id == org.id, Category.name.ilike(f"%{clean_q}%"))
        .limit(3)
    ).all()
    for cid, cname in cats:
        if cname.lower() not in seen_texts:
            seen_texts.add(cname.lower())
            items.append(SearchSuggestionItem(id=cid, text=cname, type="category", category_id=cid))

    # 2. Matching products (sellable only)
    stmt = (
        select(Product.id, Product.name, Product.category_id)
        .where(
            Product.org_id == org.id,
            Product.status == "active",
            Product.is_visible.is_(True),
            Product.id.in_(commerce.sellable_skus_stmt(org.id).with_only_columns(Sku.product_id)),
        )
    )

    prods = db.execute(
        stmt.where(Product.name.ilike(f"%{clean_q}%"))
        .order_by(Product.name)
        .limit(limit)
    ).all()

    # If empty and word has 4+ chars, try typo/stem tolerance
    if not prods and len(clean_q) >= 4 and clean_q.endswith(("s", "es")):
        stem = clean_q.rstrip("es") if clean_q.endswith("es") else clean_q.rstrip("s")
        if len(stem) >= 3:
            prods = db.execute(
                stmt.where(Product.name.ilike(f"%{stem}%"))
                .order_by(Product.name)
                .limit(limit)
            ).all()

    for pid, pname, cid in prods:
        if pname.lower() not in seen_texts:
            seen_texts.add(pname.lower())
            items.append(SearchSuggestionItem(id=pid, text=pname, type="product", category_id=cid))
            if len(items) >= limit:
                break

    return SearchSuggestionsOut(query=q, suggestions=items)


@shop.get("/products/{product_id}", response_model=ShopProductOut)
def shop_product(org_code: str, product_id: int, location_id: int | None = None, db: Session = Depends(get_db)):
    org = _org(db, org_code)
    rows = db.execute(commerce.sellable_skus_stmt(org.id).where(Product.id == product_id)).all()
    if not rows:
        raise HTTPException(404, "Product not found")
    with _tx(db):
        out = _products(db, org.id, location_id, rows)[0]
    return out


@shop.get("/recommendations", response_model=list[ShopProductOut])
def shop_recommendations(org_code: str, location_id: int | None = None, limit: int = Query(12, le=30),
                         creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                         db: Session = Depends(get_db)):
    org = _org(db, org_code)
    cust = optional_customer(creds, db)

    category_affinity: dict[int, int] = {}
    viewed_ids = set()
    purchased_ids = set()

    if cust is not None and cust.org_id == org.id:
        # 1. Browsing history affinity
        views = db.execute(
            select(CustomerProductView.product_id, Product.category_id)
            .join(Product, Product.id == CustomerProductView.product_id)
            .where(
                CustomerProductView.customer_id == cust.id,
                CustomerProductView.org_id == org.id,
                Product.status == "active",
                Product.is_visible.is_(True),
            )
            .order_by(CustomerProductView.id.desc())
            .limit(30)
        ).all()
        for pid, cid in views:
            viewed_ids.add(pid)
            if cid:
                category_affinity[cid] = category_affinity.get(cid, 0) + 2

        # 2. Previous purchases affinity
        orders = db.execute(
            select(Sku.product_id, Product.category_id)
            .join(OrderItem, OrderItem.sku_id == Sku.id)
            .join(Order, Order.id == OrderItem.order_id)
            .join(Product, Product.id == Sku.product_id)
            .where(
                Order.customer_id == cust.id,
                Order.org_id == org.id,
                Product.status == "active",
                Product.is_visible.is_(True),
            )
            .order_by(Order.id.desc())
            .limit(30)
        ).all()
        for pid, cid in orders:
            purchased_ids.add(pid)
            if cid:
                category_affinity[cid] = category_affinity.get(cid, 0) + 4

    top_cat_ids = sorted(category_affinity.keys(), key=lambda k: category_affinity[k], reverse=True)[:5]

    # Query candidate sellable SKUs
    stmt = commerce.sellable_skus_stmt(org.id)
    rows = []
    if top_cat_ids:
        rows = list(db.execute(
            stmt.where(Product.category_id.in_(top_cat_ids))
            .order_by(Product.id.desc())
            .limit(40)
        ).all())

    # Fallback to active catalog products if needed
    if len(rows) < limit:
        fallback_rows = db.execute(stmt.order_by(Product.id.desc()).limit(40)).all()
        seen_skus = {s.id for s, _ in rows}
        for s, p in fallback_rows:
            if s.id not in seen_skus:
                rows.append((s, p))
                seen_skus.add(s.id)

    if not rows:
        return []

    with _tx(db):
        candidates = _products(db, org.id, location_id, rows)

    # Relevance scoring
    def calc_relevance(p: ShopProductOut) -> float:
        score = 0.0
        if p.category_id in category_affinity:
            score += category_affinity[p.category_id] * 10.0
        if p.id in viewed_ids:
            score += 3.0
        if p.id in purchased_ids:
            score -= 2.0  # Moderate penalty to favor related discovery
        has_stock = any(s.availability == "available" for s in p.skus)
        if has_stock:
            score += 50.0  # Stock preference
        return score

    candidates.sort(key=calc_relevance, reverse=True)

    available = [p for p in candidates if any(s.availability == "available" for s in p.skus)]
    if len(available) >= min(3, limit):
        candidates = available

    return candidates[:limit]


# --- cart and checkout ---------------------------------------------------------------------------------------------

@customer.get("/cart")
def view_cart(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = money_json(commerce.cart_view(db, commerce.get_cart(db, c)))
    return out


@customer.put("/cart/location")
def cart_location(body: CartLocationIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = money_json(commerce.cart_view(db, commerce.set_cart_location(db, c, body.location_id)))
    return out


@customer.post("/cart/items")
def add_cart_item(body: CartItemIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = money_json(commerce.cart_view(db, commerce.put_item(db, c, body.sku_id, body.quantity, add=True)))
    return out


@customer.patch("/cart/items/{sku_id}")
def update_cart_item(sku_id: int, body: CartQtyIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = money_json(commerce.cart_view(db, commerce.put_item(db, c, sku_id, body.quantity, add=False)))
    return out


@customer.delete("/cart/items/{sku_id}")
def remove_cart_item(sku_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = money_json(commerce.cart_view(db, commerce.remove_item(db, c, sku_id)))
    return out


@customer.delete("/cart")
def clear_cart(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = money_json(commerce.cart_view(db, commerce.clear_cart(db, c)))
    return out


@customer.post("/checkout/preview")
def checkout_preview(body: CheckoutIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = money_json(commerce.quote(db, c, body.fulfillment_type, body.address_id, body.payment_method, body.coupon_code))
    return out


@customer.get("/checkout/coupons")
def list_available_coupons():
    return [
        {"code": k, "title": v["title"], "description": v["description"], "min_order": str(v["min_order"])}
        for k, v in commerce.PROMO_RULES.items()
    ]


def orders_out(db: Session, orders: list[Order], viewer: User | Customer) -> list[OrderOut]:
    """Serializes a page of orders with a fixed number of queries (items, customers and open exceptions in bulk)."""
    if not orders:
        return []
    ids = [o.id for o in orders]
    items: dict[int, list[OrderItem]] = {i: [] for i in ids}
    for it in db.scalars(select(OrderItem).where(OrderItem.order_id.in_(ids)).order_by(OrderItem.id)):
        items[it.order_id].append(it)
    custs = {c.id: c for c in db.scalars(select(Customer).where(Customer.id.in_({o.customer_id for o in orders})))}
    open_ex = dict(db.execute(select(OrderException.order_id, func.count()).where(
        OrderException.order_id.in_(ids), OrderException.resolved_at.is_(None)).group_by(OrderException.order_id)).all())
    contact = isinstance(viewer, Customer) or commerce.can_see_contact(viewer)
    out = []
    for o in orders:
        cust = custs[o.customer_id]
        out.append(OrderOut(**{k: getattr(o, k) for k in (
            "id", "reference", "location_id", "fulfillment_type", "status", "payment_method", "payment_status", "payment_reference",
            "refund_required", "subtotal", "tax_total", "discount_total", "delivery_fee", "grand_total", "currency",
            "prices_include_tax", "reservation_state", "reservation_expires_at", "customer_id", "customer_note", "cancel_reason",
            "household_id", "subscription_id", "created_at", "updated_at", "version")}, channel=o.channel.value, items=items[o.id], open_exceptions=open_ex.get(o.id, 0),
            customer_name=cust.full_name, customer_email=cust.email if contact else None,
            customer_phone=cust.phone if contact else None, delivery_address=o.delivery_address if contact else None,
            membership_benefit=o.membership_benefit))
    return out


def order_out(db: Session, o: Order, viewer: User | Customer) -> OrderOut:
    db.flush()                                   # items added in this transaction are visible to the bulk read
    return orders_out(db, [o], viewer)[0]


@customer.post("/orders", response_model=OrderOut, status_code=201)
def place_order(body: PlaceOrderIn, response: Response, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
                c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        o, replay = commerce.place_order(db, c, body.model_dump(), key)
        out = order_out(db, o, c)
    if replay:
        response.status_code = 200
    return out


@customer.get("/orders", response_model=list[OrderOut])
def my_orders(limit: int = Query(20, le=100), offset: int = 0, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    rows = db.scalars(select(Order).where(Order.customer_id == c.id, Order.org_id == c.org_id)
                      .order_by(Order.id.desc()).limit(limit).offset(offset)).all()
    return orders_out(db, list(rows), c)


@customer.get("/orders/{order_id}", response_model=OrderOut)
def my_order(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = order_out(db, commerce.customer_order(db, c, order_id), c)
    return out


@customer.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_my_order(order_id: int, body: ReasonIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        out = order_out(db, commerce.cancel_by_customer(db, c, order_id, body.reason), c)
    return out


@customer.post("/orders/{order_id}/cancellation-request", response_model=OrderExceptionOut, status_code=201)
def request_cancellation(order_id: int, body: ReasonIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        o = commerce.customer_order(db, c, order_id, lock=True)
        e = commerce.raise_exception(db, o, OrderExceptionKind.CANCELLATION_REQUEST, body.reason, customer=c)
    return e


@customer.post("/orders/{order_id}/reorder")
def reorder_my_order(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """1-Tap Reorder: Adds available items from past order into active cart."""
    with _tx(db):
        out = money_json(commerce.reorder_order(db, c, order_id))
    return out



# --- staff order management ---------------------------------------------------------------------------------------------

@orders.get("/summary", response_model=OrderSummaryOut)
def order_summary(location_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    stmt = commerce.visible_orders_stmt(db, user)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(Order.location_id == location_id)
    sub = stmt.subquery()
    by = {s.value: n for s, n in db.execute(select(sub.c.status, func.count()).group_by(sub.c.status)).all()}
    S = OrderStatus
    g = lambda *ss: sum(by.get(s.value, 0) for s in ss)  # noqa: E731
    ex = db.scalar(select(func.count()).select_from(OrderException).where(
        OrderException.order_id.in_(select(sub.c.id)), OrderException.resolved_at.is_(None)))
    return OrderSummaryOut(total=sum(by.values()), by_status=by, pending_confirmation=g(S.PLACED),
                           awaiting_fulfillment=g(S.CONFIRMED), in_progress=g(S.PICKING, S.PACKED, S.READY_FOR_DISPATCH, S.DISPATCHED, S.OUT_FOR_DELIVERY),
                           completed=g(S.DELIVERED), cancelled=g(S.CANCELLED), exceptions_open=ex)


@orders.get("", response_model=list[OrderOut])
def list_orders(status_: OrderStatus | None = Query(None, alias="status"), location_id: int | None = None, q: str | None = None,
                payment_status: PaymentStatus | None = None, limit: int = Query(50, le=200), offset: int = 0,
                db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    stmt = commerce.visible_orders_stmt(db, user)
    if status_ is not None:
        stmt = stmt.where(Order.status == status_)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(Order.location_id == location_id)
    if payment_status:
        stmt = stmt.where(Order.payment_status == payment_status)
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.where(Order.reference.ilike(term) | Order.customer_id.in_(
            select(Customer.id).where(Customer.org_id == user.org_id, Customer.full_name.ilike(term))))
    return orders_out(db, list(db.scalars(stmt.order_by(Order.id.desc()).limit(limit).offset(offset))), user)


@orders.get("/picking-queue", response_model=list[OrderOut])
def picking_queue(location_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_FULFILL))):
    stmt = commerce.visible_orders_stmt(db, user).where(Order.status.in_((OrderStatus.CONFIRMED, OrderStatus.PICKING, OrderStatus.PACKED)))
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(Order.location_id == location_id)
    return orders_out(db, list(db.scalars(stmt.order_by(Order.id))), user)


@orders.get("/exceptions", response_model=list[OrderExceptionOut])
def open_exceptions(include_resolved: bool = False, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    stmt = select(OrderException).where(OrderException.order_id.in_(commerce.visible_orders_stmt(db, user).with_only_columns(Order.id)))
    if not include_resolved:
        stmt = stmt.where(OrderException.resolved_at.is_(None))
    return db.scalars(stmt.order_by(OrderException.id.desc()).limit(200)).all()


@orders.get("/{order_id}", response_model=OrderOut)
def order_detail(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    with _tx(db):
        out = order_out(db, commerce.get_order(db, user, order_id), user)
    return out


@orders.get("/{order_id}/events", response_model=list[OrderEventOut])
def order_events(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    with _tx(db):
        o = commerce.get_order(db, user, order_id)
        rows = db.scalars(select(OrderStatusEvent).where(OrderStatusEvent.order_id == o.id).order_by(OrderStatusEvent.id)).all()
    return rows


@orders.get("/{order_id}/exceptions", response_model=list[OrderExceptionOut])
def order_exceptions(order_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    with _tx(db):
        o = commerce.get_order(db, user, order_id)
        rows = db.scalars(select(OrderException).where(OrderException.order_id == o.id).order_by(OrderException.id)).all()
    return rows


@orders.post("/{order_id}/advance", response_model=OrderOut)
def advance(order_id: int, body: OrderAdvanceIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_FULFILL))):
    picks = {p.sku_id: p.quantity for p in body.picks} if body.picks else None
    with _tx(db):
        out = order_out(db, commerce.advance(db, user, order_id, body.to, picks), user)
    return out


@orders.post("/{order_id}/picks", response_model=OrderOut)
def record_picks(order_id: int, body: PicksIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_FULFILL))):
    with _tx(db):
        out = order_out(db, commerce.set_picked(db, user, order_id, {p.sku_id: p.quantity for p in body.picks}), user)
    return out


@orders.post("/{order_id}/cancel", response_model=OrderOut)
def staff_cancel(order_id: int, body: ReasonIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_CANCEL))):
    with _tx(db):
        out = order_out(db, commerce.cancel_by_staff(db, user, order_id, body.reason), user)
    return out


@orders.post("/{order_id}/exceptions", response_model=OrderExceptionOut, status_code=201)
def staff_exception(order_id: int, body: OrderExceptionIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_FULFILL))):
    with _tx(db):
        o = commerce.get_order(db, user, order_id, lock=True)
        e = commerce.raise_exception(db, o, body.kind, body.note, user=user)
    return e


@orders.post("/exceptions/{exception_id}/resolve", response_model=OrderExceptionOut)
def resolve(exception_id: int, body: ResolveIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_FULFILL))):
    with _tx(db):
        e = commerce.resolve_exception(db, user, exception_id, body.resolution)
    return e


@orders.post("/{order_id}/payment", response_model=OrderOut)
def record_payment(order_id: int, body: PaymentRecordIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.PAYMENTS_RECORD))):
    with _tx(db):
        out = order_out(db, commerce.record_payment(db, user, order_id, body.amount, body.reference), user)
    return out


# --- branch commerce settings ---------------------------------------------------------------------------------------------

def _settings_out(s: BranchCommerceSettings) -> CommerceSettingsOut:
    return CommerceSettingsOut(location_id=s.location_id, updated_at=s.updated_at, **{k: getattr(s, k) for k in CommerceSettingsIn.model_fields})


@orders.get("/settings/{location_id}", response_model=CommerceSettingsOut | None)
def get_settings(location_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ORDERS_READ))):
    get_scoped_location(db, user, location_id)
    s = commerce.settings_for(db, user, location_id)
    return _settings_out(s) if s else None


@orders.put("/settings/{location_id}", response_model=CommerceSettingsOut)
def put_settings(location_id: int, body: CommerceSettingsIn, db: Session = Depends(get_db),
                 user: User = Depends(require_permission(Perm.COMMERCE_CONFIGURE))):
    loc = get_scoped_location(db, user, location_id)
    if loc.type != LocationType.BRANCH:
        raise HTTPException(422, "Online orders are fulfilled by branches")
    if body.delivery_enabled and body.delivery_fee is None:
        raise HTTPException(422, "Set a delivery fee (0 is allowed) to enable delivery")
    values = {**body.model_dump(), "serviceable_postal_codes": sorted({p.strip().upper() for p in body.serviceable_postal_codes if p.strip()}),
              "currency": body.currency.upper(), "updated_by": user.id, "updated_at": utcnow()}
    db.execute(pg_insert(BranchCommerceSettings).values(org_id=user.org_id, location_id=loc.id, created_at=utcnow(), **values)
               .on_conflict_do_update(constraint="uq_commerce_settings_location", set_=values))
    audit.record(db, user, user.org_id, "commerce.settings", "location", loc.id, location_id=loc.id, data=body.model_dump(mode="json"))
    db.commit()
    return _settings_out(commerce.settings_for(db, user, location_id))
