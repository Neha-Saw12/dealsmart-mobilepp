"""Product management: categories (hierarchy, ordering, activation, image), product editing / visibility, image gallery,
SKU lifecycle and pricing (history + scheduled changes). Every change is org-scoped, row-locked and audited.

Historical integrity: order_items / invoices store price, tax and totals snapshots at checkout (Phase 7A/7B), so editing
a SKU's current price or a product's tax rate never changes any existing order, payment or invoice.
"""
import base64
import binascii
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import (
    Category, PriceChangeStatus, Product, ProductImage, ProductStatus, Sku, SkuPriceChange, User,
)
from app.models.common import utcnow
from app.services import audit, media
from app.services.transfers import TransferError

MAX_IMAGES = 12


def owned(db: Session, model, obj_id: int, org_id: int, name: str, lock: bool = False):
    stmt = select(model).where(model.id == obj_id, model.org_id == org_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    obj = db.scalar(stmt)
    if obj is None:
        raise TransferError(404, f"{name} not found")
    return obj


def _jsonable(d: dict) -> dict:
    return {k: (str(v) if isinstance(v, Decimal | datetime) else v.value if hasattr(v, "value") else v) for k, v in d.items()}


def hidden_category_ids(org_id: int):
    """Inactive categories and all their descendants (recursive CTE): their products are hidden from the shop."""
    base = select(Category.id).where(Category.org_id == org_id, Category.is_active.is_(False)).cte("hidden_cats", recursive=True)
    return base.union_all(select(Category.id).join(base, Category.parent_id == base.c.id))


# --- categories ---------------------------------------------------------------------------------------------------

def update_category(db: Session, user: User, category_id: int, changes: dict) -> Category:
    cat = owned(db, Category, category_id, user.org_id, "Category", lock=True)
    if "parent_id" in changes and changes["parent_id"] is not None:
        parent_id = changes["parent_id"]
        owned(db, Category, parent_id, user.org_id, "Parent category")
        # walk up from the new parent: reaching this category would create a cycle
        cur, seen = parent_id, set()
        while cur is not None:
            if cur == cat.id:
                raise TransferError(422, "A category cannot be moved under itself or one of its subcategories")
            if cur in seen:
                break
            seen.add(cur)
            cur = db.scalar(select(Category.parent_id).where(Category.id == cur))
    before = {k: getattr(cat, k) for k in changes}
    for k, v in changes.items():
        setattr(cat, k, v)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Category slug already exists")
    audit.record(db, user, user.org_id, "category.update", "category", cat.id, data={"before": _jsonable(before), "after": _jsonable(changes)})
    return cat


def delete_category(db: Session, user: User, category_id: int) -> None:
    """Safe policy: only empty categories (no products, no subcategories) can be deleted; otherwise deactivate."""
    cat = owned(db, Category, category_id, user.org_id, "Category", lock=True)
    if db.scalar(select(func.count(Product.id)).where(Product.category_id == cat.id)):
        raise TransferError(409, "Category has products; move them or deactivate the category instead")
    if db.scalar(select(func.count(Category.id)).where(Category.parent_id == cat.id)):
        raise TransferError(409, "Category has subcategories; move or delete them first")
    key = cat.image_key
    audit.record(db, user, user.org_id, "category.delete", "category", cat.id, data={"name": cat.name, "slug": cat.slug})
    db.delete(cat)
    db.flush()
    if key:
        _delete_keys(key)


def _decode(b64: str) -> bytes:
    try:
        return base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise TransferError(422, "Image data is not valid base64")


def _store(org_id: int, kind: str, img: media.ProcessedImage) -> tuple[str, str]:
    st = media.media_storage()
    main_key, thumb_key = media.new_key(org_id, kind), media.new_key(org_id, f"{kind}-thumb")
    st.put(main_key, img.main, "image/webp")
    st.put(thumb_key, img.thumb, "image/webp")
    return main_key, thumb_key


def _delete_keys(*keys: str) -> None:
    st = media.media_storage()
    for k in keys:
        try:
            st.delete(k)
        except media.MediaError:
            pass


def set_category_image(db: Session, user: User, category_id: int, b64: str) -> Category:
    cat = owned(db, Category, category_id, user.org_id, "Category", lock=True)
    try:
        img = media.process_image(_decode(b64))
    except media.MediaError as e:
        raise TransferError(422, str(e))
    key, thumb = _store(user.org_id, "c", img)
    _delete_keys(thumb)                       # categories use one rendition (the 1600px main is cached by CDN)
    old = cat.image_key
    cat.image_key = key
    audit.record(db, user, user.org_id, "category.image", "category", cat.id, data={"replaced": old is not None})
    db.flush()
    if old:
        _delete_keys(old)
    return cat


def clear_category_image(db: Session, user: User, category_id: int) -> Category:
    cat = owned(db, Category, category_id, user.org_id, "Category", lock=True)
    if cat.image_key:
        old, cat.image_key = cat.image_key, None
        audit.record(db, user, user.org_id, "category.image_removed", "category", cat.id, data={})
        db.flush()
        _delete_keys(old)
    return cat


# --- products --------------------------------------------------------------------------------------------------------

def update_product(db: Session, user: User, product_id: int, changes: dict) -> Product:
    p = owned(db, Product, product_id, user.org_id, "Product", lock=True)
    if "category_id" in changes:
        owned(db, Category, changes["category_id"], user.org_id, "Category")
    if changes.get("status") == ProductStatus.ACTIVE and not db.scalar(
            select(func.count(Sku.id)).where(Sku.product_id == p.id, Sku.is_active)):
        raise TransferError(422, "Add at least one active SKU before activating the product")
    before = {k: getattr(p, k) for k in changes}
    for k, v in changes.items():
        setattr(p, k, v)
    audit.record(db, user, user.org_id, "product.update", "product", p.id, data={"before": _jsonable(before), "after": _jsonable(changes)})
    return p


def add_image(db: Session, user: User, product_id: int, b64: str, alt: str | None) -> ProductImage:
    p = owned(db, Product, product_id, user.org_id, "Product", lock=True)
    count = db.scalar(select(func.count(ProductImage.id)).where(ProductImage.product_id == p.id))
    if count >= MAX_IMAGES:
        raise TransferError(409, f"A product can have at most {MAX_IMAGES} images")
    try:
        img = media.process_image(_decode(b64))
    except media.MediaError as e:
        raise TransferError(422, str(e))
    key, thumb = _store(user.org_id, "p", img)
    row = ProductImage(org_id=user.org_id, product_id=p.id, storage_key=key, thumb_key=thumb, width=img.width, height=img.height,
                       bytes=len(img.main), sha256=img.sha256, alt_text=alt, sort_order=count, is_primary=count == 0, created_by=user.id)
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        _delete_keys(key, thumb)
        raise
    audit.record(db, user, user.org_id, "product.image_added", "product", p.id, data={"image_id": row.id, "bytes": row.bytes})
    return row


def _image(db: Session, user: User, product_id: int, image_id: int) -> ProductImage:
    owned(db, Product, product_id, user.org_id, "Product", lock=True)
    img = db.scalar(select(ProductImage).where(ProductImage.id == image_id, ProductImage.product_id == product_id,
                                               ProductImage.org_id == user.org_id).with_for_update())
    if img is None:
        raise TransferError(404, "Image not found")
    return img


def update_image(db: Session, user: User, product_id: int, image_id: int, changes: dict) -> ProductImage:
    img = _image(db, user, product_id, image_id)
    if changes.get("is_primary"):
        for other in db.scalars(select(ProductImage).where(ProductImage.product_id == product_id, ProductImage.is_primary,
                                                           ProductImage.id != img.id)):
            other.is_primary = False
        db.flush()
        img.is_primary = True
    if "alt_text" in changes:
        img.alt_text = changes["alt_text"]
    if "sort_order" in changes:
        img.sort_order = changes["sort_order"]
    audit.record(db, user, user.org_id, "product.image_updated", "product", product_id, data={"image_id": img.id, **changes})
    db.flush()
    return img


def replace_image(db: Session, user: User, product_id: int, image_id: int, b64: str) -> ProductImage:
    img = _image(db, user, product_id, image_id)
    try:
        processed = media.process_image(_decode(b64))
    except media.MediaError as e:
        raise TransferError(422, str(e))
    key, thumb = _store(user.org_id, "p", processed)
    old = (img.storage_key, img.thumb_key)
    img.storage_key, img.thumb_key, img.width, img.height = key, thumb, processed.width, processed.height
    img.bytes, img.sha256 = len(processed.main), processed.sha256
    audit.record(db, user, user.org_id, "product.image_replaced", "product", product_id, data={"image_id": img.id})
    db.flush()
    _delete_keys(*old)
    return img


def delete_image(db: Session, user: User, product_id: int, image_id: int) -> None:
    img = _image(db, user, product_id, image_id)
    keys, was_primary = (img.storage_key, img.thumb_key), img.is_primary
    db.delete(img)
    db.flush()
    if was_primary:                          # promote the next image so the gallery always has a primary
        nxt = db.scalar(select(ProductImage).where(ProductImage.product_id == product_id).order_by(ProductImage.sort_order, ProductImage.id))
        if nxt is not None:
            nxt.is_primary = True
    audit.record(db, user, user.org_id, "product.image_deleted", "product", product_id, data={"image_id": image_id})
    db.flush()
    _delete_keys(*keys)


# --- SKUs and pricing -------------------------------------------------------------------------------------------------

def update_sku(db: Session, user: User, sku_id: int, changes: dict) -> Sku:
    sku = owned(db, Sku, sku_id, user.org_id, "SKU", lock=True)
    before = {k: getattr(sku, k) for k in changes}
    for k, v in changes.items():
        setattr(sku, k, v)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "Barcode already used by another SKU")
    audit.record(db, user, user.org_id, "sku.update", "sku", sku.id, data={"before": _jsonable(before), "after": _jsonable(changes)})
    return sku


def change_price(db: Session, user: User, sku_id: int, price: Decimal, currency: str, reason: str | None,
                 effective_from: datetime | None = None, source: str = "manual") -> SkuPriceChange:
    if currency.upper() != settings.catalog_currency:
        raise TransferError(422, f"Prices are kept in {settings.catalog_currency}")
    if price < 0 or price.as_tuple().exponent < -2:
        raise TransferError(422, "Price must be a non-negative amount with at most 2 decimals")
    sku = owned(db, Sku, sku_id, user.org_id, "SKU", lock=True)
    now = utcnow()
    due = effective_from is None or effective_from <= now
    change = SkuPriceChange(org_id=user.org_id, sku_id=sku.id, old_price=sku.price if due else None, new_price=price,
                            currency=settings.catalog_currency, effective_from=effective_from or now,
                            status=PriceChangeStatus.APPLIED if due else PriceChangeStatus.PENDING, reason=reason, source=source,
                            created_by=user.id, applied_at=now if due else None)
    if due:
        sku.price = price
    db.add(change)
    db.flush()
    if due:
        from app.services.pricing import on_price_applied
        on_price_applied(db, sku, change.old_price, price, change.id)      # Phase 5: customers watching a price drop
    audit.record(db, user, user.org_id, "sku.price_change" if due else "sku.price_scheduled", "sku", sku.id,
                 data={"old": str(change.old_price) if change.old_price is not None else None, "new": str(price),
                       "effective_from": change.effective_from.isoformat(), "reason": reason, "source": source})
    return change


def cancel_price_change(db: Session, user: User, change_id: int) -> SkuPriceChange:
    ch = owned(db, SkuPriceChange, change_id, user.org_id, "Price change", lock=True)
    if ch.status != PriceChangeStatus.PENDING:
        raise TransferError(409, "Only scheduled (pending) price changes can be cancelled")
    ch.status = PriceChangeStatus.CANCELLED
    audit.record(db, user, user.org_id, "sku.price_cancelled", "sku", ch.sku_id, data={"change_id": ch.id})
    return ch


def apply_due_price_changes(db: Session, now: datetime | None = None) -> int:
    """Cron (scripts.apply_price_changes): applies scheduled prices whose effective date has passed."""
    now = now or utcnow()
    n = 0
    for ch in db.scalars(select(SkuPriceChange).where(SkuPriceChange.status == PriceChangeStatus.PENDING,
                                                      SkuPriceChange.effective_from <= now)
                         .order_by(SkuPriceChange.effective_from, SkuPriceChange.id).with_for_update(skip_locked=True)).all():
        sku = db.scalar(select(Sku).where(Sku.id == ch.sku_id).with_for_update())
        ch.old_price, ch.status, ch.applied_at = sku.price, PriceChangeStatus.APPLIED, now
        sku.price = ch.new_price
        from app.services.pricing import on_price_applied
        on_price_applied(db, sku, ch.old_price, ch.new_price, ch.id)
        audit.record(db, None, ch.org_id, "sku.price_change", "sku", sku.id,
                     data={"old": str(ch.old_price), "new": str(ch.new_price), "scheduled_change_id": ch.id, "source": "schedule"})
        n += 1
    return n


def record_initial_price(db: Session, user: User, sku: Sku, source: str = "manual") -> None:
    db.add(SkuPriceChange(org_id=sku.org_id, sku_id=sku.id, old_price=None, new_price=sku.price, currency=settings.catalog_currency,
                          effective_from=utcnow(), status=PriceChangeStatus.APPLIED, reason="Initial price", source=source,
                          created_by=user.id, applied_at=utcnow()))
