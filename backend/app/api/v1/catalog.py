from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm
from app.models import (
    CampaignBanner, Category, InventoryBalance, Location, LocationType, Product, ProductImage, ProductImport, ProductStatus, Sku,
    SkuPriceChange, StockTransfer, StockTransferItem, User,
)
from app.schemas import (
    BulkImageImportOut, BulkImagePreviewOut, BulkImageUploadIn, CampaignBannerIn, CampaignBannerOut, CampaignBannerPatch,
    CategoryCreate, CategoryOut, CategoryUpdate,
    ImageUploadIn, ImportConfirmIn, ImportOut, ImportUploadIn, PriceChangeIn, PriceChangeOut, ProductCreate,
    ProductImageOut, ProductImageUpdate, ProductOut, ProductUpdate, SkuCreate, SkuMeasurementsIn, SkuOut, SkuUpdate,
)
from app.services import audit, bulk_image_import, catalog, media, outbox, product_import
from app.services.transfers import TransferError
from app.services.capacity import CAPACITY_HOLDING_STATUSES

router = APIRouter(tags=["catalog"])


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


def category_out(c: Category) -> CategoryOut:
    return CategoryOut(id=c.id, name=c.name, slug=c.slug, parent_id=c.parent_id, is_active=c.is_active, sort_order=c.sort_order,
                       image_url=f"/api/v1/categories/{c.id}/image" if c.image_key else None)


def product_out(p: Product, primary: ProductImage | None) -> ProductOut:
    return ProductOut(id=p.id, category_id=p.category_id, name=p.name, description=p.description, tax_rate_pct=p.tax_rate_pct,
                      track_batches=p.track_batches, status=p.status, is_visible=p.is_visible,
                      primary_image_url=f"/api/v1/products/{p.id}/images/{primary.id}/thumb" if primary else None)


def _primaries(db: Session, ids: list[int]) -> dict[int, ProductImage]:
    if not ids:
        return {}
    return {i.product_id: i for i in db.scalars(select(ProductImage).where(ProductImage.product_id.in_(ids), ProductImage.is_primary))}


def image_out(i: ProductImage) -> ProductImageOut:
    return ProductImageOut(id=i.id, width=i.width, height=i.height, bytes=i.bytes, alt_text=i.alt_text, sort_order=i.sort_order,
                           is_primary=i.is_primary, created_at=i.created_at,
                           url=f"/api/v1/products/{i.product_id}/images/{i.id}/file", thumb_url=f"/api/v1/products/{i.product_id}/images/{i.id}/thumb")


def _get_owned(db: Session, model, obj_id: int, org_id: int, name: str):
    obj = db.get(model, obj_id)
    if obj is None or obj.org_id != org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{name} not found")
    return obj


def _flush_or_conflict(db: Session, detail: str) -> None:
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail)


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.CATALOG_READ))):
    return [category_out(c) for c in db.scalars(select(Category).where(Category.org_id == user.org_id)
                                                .order_by(Category.sort_order, Category.name))]


@router.post("/categories", response_model=CategoryOut, status_code=201)
def create_category(body: CategoryCreate, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    if body.parent_id is not None:
        _get_owned(db, Category, body.parent_id, user.org_id, "Parent category")
    cat = Category(org_id=user.org_id, **body.model_dump())
    db.add(cat)
    _flush_or_conflict(db, "Category slug already exists")
    audit.record(db, user, user.org_id, "category.create", "category", cat.id, data=body.model_dump())
    db.commit()
    return category_out(cat)


@router.get("/products", response_model=list[ProductOut])
def list_products(
    category_id: int | None = None, status_: ProductStatus | None = Query(None, alias="status"),
    q: str | None = Query(None, max_length=100), limit: int = Query(50, le=200), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.CATALOG_READ)),
):
    stmt = select(Product).where(Product.org_id == user.org_id)
    if category_id is not None:
        stmt = stmt.where(Product.category_id == category_id)
    if status_ is not None:
        stmt = stmt.where(Product.status == status_)
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q}%"))
    rows = db.scalars(stmt.order_by(Product.id).limit(limit).offset(offset)).all()
    prim = _primaries(db, [p.id for p in rows])
    return [product_out(p, prim.get(p.id)) for p in rows]


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db),
                user: User = Depends(require_permission(Perm.CATALOG_READ))):
    p = _get_owned(db, Product, product_id, user.org_id, "Product")
    return product_out(p, _primaries(db, [p.id]).get(p.id))


@router.post("/products", response_model=ProductOut, status_code=201)
def create_product(body: ProductCreate, db: Session = Depends(get_db),
                   user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    _get_owned(db, Category, body.category_id, user.org_id, "Category")
    product = Product(org_id=user.org_id, **body.model_dump(exclude={"skus"}))
    db.add(product)
    db.flush()
    skus = [Sku(org_id=user.org_id, product_id=product.id, **s.model_dump()) for s in body.skus]
    db.add_all(skus)
    _flush_or_conflict(db, "SKU code or barcode already exists")
    for sku in skus:
        catalog.record_initial_price(db, user, sku)
    audit.record(db, user, user.org_id, "product.create", "product", product.id,
                 data={"name": body.name, "sku_codes": [s.code for s in body.skus]})
    db.commit()
    return product_out(product, None)


@router.get("/skus", response_model=list[SkuOut])
def list_skus(
    product_id: int | None = None, barcode: str | None = None, code: str | None = None,
    limit: int = Query(50, le=200), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.CATALOG_READ)),
):
    stmt = select(Sku).where(Sku.org_id == user.org_id)
    if product_id is not None:
        stmt = stmt.where(Sku.product_id == product_id)
    if barcode is not None:
        stmt = stmt.where(Sku.barcode == barcode)
    if code is not None:
        stmt = stmt.where(Sku.code == code)
    return db.scalars(stmt.order_by(Sku.id).limit(limit).offset(offset)).all()


@router.post("/products/{product_id}/skus", response_model=SkuOut, status_code=201)
def create_sku(product_id: int, body: SkuCreate, db: Session = Depends(get_db),
               user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    _get_owned(db, Product, product_id, user.org_id, "Product")
    sku = Sku(org_id=user.org_id, product_id=product_id, **body.model_dump())
    db.add(sku)
    _flush_or_conflict(db, "SKU code or barcode already exists")
    catalog.record_initial_price(db, user, sku)
    audit.record(db, user, user.org_id, "sku.create", "sku", sku.id, data=body.model_dump(mode="json"))
    db.commit()
    return sku


@router.patch("/skus/{sku_id}/measurements", response_model=SkuOut)
def correct_sku_measurements(sku_id: int, body: SkuMeasurementsIn, db: Session = Depends(get_db),
                             user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    sku = db.scalar(select(Sku).where(Sku.id == sku_id, Sku.org_id == user.org_id).with_for_update())
    if sku is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "SKU not found")
    changes = body.model_dump(exclude_unset=True, exclude={"reason"})
    before = {k: getattr(sku, k) for k in changes}
    for k, v in changes.items():
        setattr(sku, k, v)
    audit.record(db, user, user.org_id, "sku.measurements_update", "sku", sku.id,
                 data={"reason": body.reason, "before": {k: None if v is None else str(v) for k, v in before.items()},
                       "after": {k: None if v is None else str(v) for k, v in changes.items()}})
    # every godown holding or expecting this SKU must be re-evaluated (Phase 4)
    holding = select(InventoryBalance.location_id).where(
        InventoryBalance.sku_id == sku.id, InventoryBalance.on_hand + InventoryBalance.in_transit > 0)
    inbound = select(StockTransfer.destination_location_id).join(StockTransferItem).where(
        StockTransferItem.sku_id == sku.id, StockTransfer.status.in_(CAPACITY_HOLDING_STATUSES))
    for loc_id in db.scalars(select(Location.id).where(
            Location.org_id == user.org_id, Location.type == LocationType.WAREHOUSE,
            Location.id.in_(holding.union(inbound)))):
        outbox.enqueue_capacity(db, user.org_id, loc_id, {"type": "sku.measurements_update", "sku_id": sku.id})
    db.commit()
    return sku


# --- product management (categories, products, images, SKUs, pricing, imports) -----------------------------------------

W = Depends(require_permission(Perm.CATALOG_WRITE))
R = Depends(require_permission(Perm.CATALOG_READ))


@router.patch("/categories/{category_id}", response_model=CategoryOut)
def update_category(category_id: int, body: CategoryUpdate, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        c = catalog.update_category(db, user, category_id, body.model_dump(exclude_unset=True))
    return category_out(c)


@router.delete("/categories/{category_id}", status_code=204)
def delete_category(category_id: int, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        catalog.delete_category(db, user, category_id)


@router.put("/categories/{category_id}/image", response_model=CategoryOut)
def set_category_image(category_id: int, body: ImageUploadIn, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        c = catalog.set_category_image(db, user, category_id, body.data_base64)
    return category_out(c)


@router.delete("/categories/{category_id}/image", response_model=CategoryOut)
def clear_category_image(category_id: int, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        c = catalog.clear_category_image(db, user, category_id)
    return category_out(c)


def _media_response(key: str) -> Response:
    try:
        data = media.media_storage().get(key)
    except media.MediaError:
        raise HTTPException(404, "Image not found")
    return Response(data, media_type="image/webp", headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@router.get("/categories/{category_id}/image")
def category_image(category_id: int, db: Session = Depends(get_db), user: User = R):
    c = _get_owned(db, Category, category_id, user.org_id, "Category")
    if not c.image_key:
        raise HTTPException(404, "No image")
    return _media_response(c.image_key)


@router.patch("/products/{product_id}", response_model=ProductOut)
def update_product(product_id: int, body: ProductUpdate, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        p = catalog.update_product(db, user, product_id, body.model_dump(exclude_unset=True))
        out = product_out(p, _primaries(db, [p.id]).get(p.id))
    return out


@router.get("/products/{product_id}/images", response_model=list[ProductImageOut])
def list_images(product_id: int, db: Session = Depends(get_db), user: User = R):
    _get_owned(db, Product, product_id, user.org_id, "Product")
    return [image_out(i) for i in db.scalars(select(ProductImage).where(ProductImage.product_id == product_id)
                                             .order_by(ProductImage.is_primary.desc(), ProductImage.sort_order, ProductImage.id))]


@router.post("/products/{product_id}/images", response_model=ProductImageOut, status_code=201)
def add_image(product_id: int, body: ImageUploadIn, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        out = image_out(catalog.add_image(db, user, product_id, body.data_base64, body.alt_text))
    return out


@router.patch("/products/{product_id}/images/{image_id}", response_model=ProductImageOut)
def update_image(product_id: int, image_id: int, body: ProductImageUpdate, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        out = image_out(catalog.update_image(db, user, product_id, image_id, body.model_dump(exclude_unset=True)))
    return out


@router.put("/products/{product_id}/images/{image_id}", response_model=ProductImageOut)
def replace_image(product_id: int, image_id: int, body: ImageUploadIn, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        out = image_out(catalog.replace_image(db, user, product_id, image_id, body.data_base64))
    return out


@router.delete("/products/{product_id}/images/{image_id}", status_code=204)
def delete_image(product_id: int, image_id: int, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        catalog.delete_image(db, user, product_id, image_id)


@router.get("/products/{product_id}/images/{image_id}/{rendition}")
def image_file(product_id: int, image_id: int, rendition: str, db: Session = Depends(get_db), user: User = R):
    """Staff view (any product status). Customers get public URLs only for visible products (/media)."""
    img = db.scalar(select(ProductImage).where(ProductImage.id == image_id, ProductImage.product_id == product_id,
                                               ProductImage.org_id == user.org_id))
    if img is None or rendition not in ("file", "thumb"):
        raise HTTPException(404, "Image not found")
    return _media_response(img.storage_key if rendition == "file" else img.thumb_key)


@router.post("/products/images/bulk-preview", response_model=BulkImagePreviewOut)
def bulk_images_preview(body: BulkImageUploadIn, db: Session = Depends(get_db), user: User = W):
    """Validate a ZIP archive of product images, resolve SKUs/products, and return matched/duplicate preview."""
    with _tx(db):
        return bulk_image_import.preview_bulk_images(db, user, body.file_name, body.data_base64)


@router.post("/products/images/bulk-upload", response_model=BulkImageImportOut)
def bulk_images_upload(body: BulkImageUploadIn, db: Session = Depends(get_db), user: User = W):
    """Confirm and ingest images from ZIP archive, generating WebP renditions and setting primaries."""
    with _tx(db):
        return bulk_image_import.apply_bulk_images(db, user, body.file_name, body.data_base64, replace_existing=body.replace_existing)

@router.patch("/skus/{sku_id}", response_model=SkuOut)
def update_sku(sku_id: int, body: SkuUpdate, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        sku = catalog.update_sku(db, user, sku_id, body.model_dump(exclude_unset=True))
    return sku


@router.post("/skus/{sku_id}/price", response_model=PriceChangeOut, status_code=201)
def change_price(sku_id: int, body: PriceChangeIn, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        ch = catalog.change_price(db, user, sku_id, body.price, body.currency, body.reason, body.effective_from)
    return ch


@router.get("/skus/{sku_id}/price-history", response_model=list[PriceChangeOut])
def price_history(sku_id: int, db: Session = Depends(get_db), user: User = R):
    _get_owned(db, Sku, sku_id, user.org_id, "SKU")
    return db.scalars(select(SkuPriceChange).where(SkuPriceChange.sku_id == sku_id).order_by(SkuPriceChange.id.desc()).limit(200)).all()


@router.post("/price-changes/{change_id}/cancel", response_model=PriceChangeOut)
def cancel_price_change(change_id: int, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        ch = catalog.cancel_price_change(db, user, change_id)
    return ch


def import_out(j: ProductImport, preview: bool = False) -> ImportOut:
    out = ImportOut.model_validate(j)
    return out.model_copy(update={"preview": j.rows[:200] if preview else []})


@router.post("/catalog/imports", response_model=ImportOut, status_code=201)
def upload_import(body: ImportUploadIn, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        out = import_out(product_import.create_import(db, user, body.file_name, body.data_base64), preview=True)
    return out


@router.get("/catalog/imports", response_model=list[ImportOut])
def list_imports(limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = R):
    return [import_out(j) for j in db.scalars(select(ProductImport).where(ProductImport.org_id == user.org_id)
                                              .order_by(ProductImport.id.desc()).limit(limit).offset(offset))]


@router.get("/catalog/imports/{import_id}", response_model=ImportOut)
def get_import(import_id: int, db: Session = Depends(get_db), user: User = R):
    return import_out(_get_owned(db, ProductImport, import_id, user.org_id, "Import"), preview=True)


@router.post("/catalog/imports/{import_id}/confirm", response_model=ImportOut)
def confirm_import(import_id: int, body: ImportConfirmIn, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        out = import_out(product_import.confirm(db, user, import_id, body.mode, body.allow_overwrite))
    return out


@router.post("/catalog/imports/{import_id}/cancel", response_model=ImportOut)
def cancel_import(import_id: int, db: Session = Depends(get_db), user: User = W):
    with _tx(db):
        out = import_out(product_import.cancel(db, user, import_id))
    return out


@router.get("/catalog/import-template")
def import_template(user: User = R):
    """Header row + column notes (no sample products are invented)."""
    return Response(",".join(product_import.COLUMNS) + "\n", media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="dealsmart-product-import-template.csv"'})


# --- public media (customers): only images of products / categories visible in the shop -------------------------------

@router.get("/media/{key:path}")
def public_media(key: str, db: Session = Depends(get_db)):
    from app.services.commerce import hidden_categories_select
    img = db.scalar(select(ProductImage).where((ProductImage.storage_key == key) | (ProductImage.thumb_key == key)))
    if img is not None:
        p = db.get(Product, img.product_id)
        visible = p.status == ProductStatus.ACTIVE and p.is_visible and p.category_id not in set(db.scalars(hidden_categories_select(p.org_id)))
    else:
        cat = db.scalar(select(Category).where(Category.image_key == key))
        visible = cat is not None and cat.id not in set(db.scalars(hidden_categories_select(cat.org_id)))
    if not visible:
        raise HTTPException(404, "Not found")
    data = media.media_storage().get(key)
    return Response(data, media_type="image/webp", headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})


# --- campaign banners -------------------------------------------------------------------------------------------------

@router.get("/banners", response_model=list[CampaignBannerOut])
def list_banners(db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.CATALOG_READ))):
    return list(db.scalars(select(CampaignBanner).where(CampaignBanner.org_id == user.org_id)
                           .order_by(CampaignBanner.priority.desc(), CampaignBanner.id.desc())))


@router.post("/banners", response_model=CampaignBannerOut, status_code=201)
def create_banner(body: CampaignBannerIn, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    banner = CampaignBanner(org_id=user.org_id, **body.model_dump())
    db.add(banner)
    db.commit()
    db.refresh(banner)
    audit.record(db, user, user.org_id, "campaign_banner.create", "campaign_banner", banner.id, data=body.model_dump())
    return banner


@router.patch("/banners/{banner_id}", response_model=CampaignBannerOut)
def update_banner(banner_id: int, body: CampaignBannerPatch, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    banner = _get_owned(db, CampaignBanner, banner_id, user.org_id, "Campaign banner")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(banner, k, v)
    db.commit()
    db.refresh(banner)
    audit.record(db, user, user.org_id, "campaign_banner.update", "campaign_banner", banner.id, data=body.model_dump(exclude_unset=True))
    return banner


@router.delete("/banners/{banner_id}", status_code=204)
def delete_banner(banner_id: int, db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.CATALOG_WRITE))):
    banner = _get_owned(db, CampaignBanner, banner_id, user.org_id, "Campaign banner")
    db.delete(banner)
    db.commit()
    audit.record(db, user, user.org_id, "campaign_banner.delete", "campaign_banner", banner_id)
    return Response(status_code=204)

