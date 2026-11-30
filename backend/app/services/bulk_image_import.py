"""Bulk product image upload service: safe ZIP extraction -> product/SKU resolution -> preview -> apply.

Security & Safety:
  * Strict ZIP bombs guard: limits total file count, total uncompressed bytes, and compression ratios.
  * Path traversal protection: rejects entries with '..', leading slashes, backslashes, or null bytes.
  * Image validation: sniffs magic bytes (JPEG / PNG / WebP), enforces dimension/pixel limits via Pillow bomb guard.
  * Multi-tenant scoping: resolves products and SKUs strictly within the authenticated user's organization.
  * Retries & Duplicates: calculates SHA-256 to prevent duplicate images on products and within the archive.
  * Primary image logic: marks first imported image as primary only if the product currently has no primary image.
  * Non-destructive: preserves existing image galleries unless replace_existing is explicitly requested.
  * Catalog protection: never alters prices, inventory, SKUs, or product descriptions.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import logging
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.catalog import Product, ProductImage, Sku
from app.models.org import User
from app.schemas import (
    BulkImageImportOut,
    BulkImageImportResultItem,
    BulkImagePreviewItem,
    BulkImagePreviewOut,
)
from app.services import audit, catalog, media
from app.services.transfers import TransferError

logger = logging.getLogger("bulk_image_import")

MAX_FILES_IN_ZIP = 200
MAX_TOTAL_UNCOMPRESSED_BYTES = 50_000_000  # 50 MB
MAX_SINGLE_IMAGE_BYTES = 8_000_000         # 8 MB
MAX_COMPRESSION_RATIO = 50                 # 50x ratio threshold for bomb check on entries > 10KB
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
IGNORED_PATTERNS = re.compile(r"(^__MACOSX/|/\.DS_Store$|\.DS_Store$|^Thumbs\.db$|/Thumbs\.db$|/\._|^\._)")


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _decode_b64(data_b64: str) -> bytes:
    try:
        return base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        raise TransferError(422, "Archive data is not valid base64")


def _safe_extract_zip(raw_bytes: bytes) -> list[tuple[str, bytes]]:
    """Safely inspect and extract image entries from a ZIP archive with strict security checks."""
    if len(raw_bytes) > 35_000_000:
        raise TransferError(422, "ZIP archive exceeds upload limit of 35 MB")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except (zipfile.BadZipFile, zipfile.LargeZipFile):
        raise TransferError(422, "File is not a valid ZIP archive")

    infos = zf.infolist()
    if len(infos) > MAX_FILES_IN_ZIP:
        raise TransferError(422, f"ZIP archive contains too many entries (max {MAX_FILES_IN_ZIP})")

    total_uncompressed = sum(info.file_size for info in infos)
    if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
        raise TransferError(422, "Total uncompressed size of archive exceeds 50 MB limit")

    valid_entries: list[tuple[str, bytes]] = []

    for info in infos:
        # Skip directories and known OS metadata
        if info.is_dir() or IGNORED_PATTERNS.search(info.filename):
            continue

        filename = info.filename.replace("\\", "/")

        # Path traversal checks
        parts = filename.split("/")
        if ".." in parts or filename.startswith("/") or "\x00" in filename:
            raise TransferError(422, f"Path traversal detected in archive entry: {info.filename}")

        # Decompression bomb / suspicious compression check
        if info.file_size > 10_000 and info.compress_size > 0:
            if info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
                raise TransferError(422, f"Suspicious compression ratio on {info.filename} (decompression bomb protection)")

        # Only process file if extension is an image extension
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            continue

        if info.file_size > MAX_SINGLE_IMAGE_BYTES:
            raise TransferError(422, f"File {info.filename} exceeds maximum image size limit (8 MB)")

        content = zf.read(info.filename)
        valid_entries.append((filename, content))

    return valid_entries


def resolve_product(db: Session, org_id: int, filename: str) -> tuple[Product | None, Sku | None, str | None]:
    """Resolve a filename to a Product and optional Sku within the user's organization."""
    clean_name = Path(filename).name
    stem = Path(clean_name).stem.strip()
    if not stem:
        return None, None, None

    # 1. Exact match SKU code (case-insensitive)
    sku = db.scalar(select(Sku).where(Sku.org_id == org_id, func.lower(Sku.code) == stem.lower()))
    if sku is not None:
        prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == sku.product_id))
        return prod, sku, sku.code

    # 2. Exact match Barcode
    sku = db.scalar(select(Sku).where(Sku.org_id == org_id, func.lower(Sku.barcode) == stem.lower()))
    if sku is not None:
        prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == sku.product_id))
        return prod, sku, sku.barcode

    # 3. Direct Product ID: e.g. "12", "product_12", "p12", "prod-12"
    m_id = re.match(r"^(?:product|prod|p)[_-]?(\d+)$", stem, re.IGNORECASE)
    if m_id:
        prod_id = int(m_id.group(1))
        prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == prod_id))
        if prod is not None:
            return prod, None, f"ID #{prod.id}"
    elif stem.isdigit():
        prod_id = int(stem)
        prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == prod_id))
        if prod is not None:
            return prod, None, f"ID #{prod.id}"

    # 4. Suffix splitting: check all prefixes by splitting on delimiters from right to left
    # e.g. "DEMO-WHEAT-5KG_1", "ALM-500G_another_copy", "product_12_2"
    for delim in ("_", "-", "."):
        if delim in stem:
            parts = stem.split(delim)
            for i in range(len(parts) - 1, 0, -1):
                prefix = delim.join(parts[:i]).strip()
                if not prefix:
                    continue

                # Try prefix against SKU code
                sku = db.scalar(select(Sku).where(Sku.org_id == org_id, func.lower(Sku.code) == prefix.lower()))
                if sku is not None:
                    prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == sku.product_id))
                    return prod, sku, sku.code

                # Try prefix against Barcode
                sku = db.scalar(select(Sku).where(Sku.org_id == org_id, func.lower(Sku.barcode) == prefix.lower()))
                if sku is not None:
                    prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == sku.product_id))
                    return prod, sku, sku.barcode

                # Try prefix against Product ID
                m_pre = re.match(r"^(?:product|prod|p)[_-]?(\d+)$", prefix, re.IGNORECASE)
                if m_pre:
                    prod_id = int(m_pre.group(1))
                    prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == prod_id))
                    if prod is not None:
                        return prod, None, f"ID #{prod.id}"
                elif prefix.isdigit():
                    prod_id = int(prefix)
                    prod = db.scalar(select(Product).where(Product.org_id == org_id, Product.id == prod_id))
                    if prod is not None:
                        return prod, None, f"ID #{prod.id}"

    # 5. Product name slug matching
    stem_slug = _slugify(stem)
    all_prods = db.scalars(select(Product).where(Product.org_id == org_id)).all()
    for prod in all_prods:
        p_slug = _slugify(prod.name)
        if stem_slug == p_slug:
            return prod, None, prod.name
        # Match with trailing suffix, e.g. "demo-product-name-1" or "demo-product-name_1"
        for delim in ("-", "_"):
            if delim in stem_slug:
                pre_slug = stem_slug[:stem_slug.rfind(delim)]
                if pre_slug == p_slug:
                    return prod, None, prod.name

    return None, None, None


def _validate_image_bytes(content: bytes) -> tuple[int, int, str]:
    """Validate image magic bytes and dimensions using Pillow bomb guard. Returns (width, height, sniffed_format)."""
    fmt = media._sniff(content)
    Image.MAX_IMAGE_PIXELS = settings.max_image_pixels

    try:
        with Image.open(io.BytesIO(content), formats=[fmt]) as probe:
            if probe.format != fmt:
                raise TransferError(422, "File content does not match allowed format")
            w, h = probe.width, probe.height
            if w * h > settings.max_image_pixels:
                raise TransferError(422, f"Image dimensions too large ({w}x{h})")
            probe.verify()
        return w, h, fmt
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise TransferError(422, f"Invalid or corrupt image content: {e}")


def preview_bulk_images(db: Session, user: User, file_name: str, data_base64: str) -> BulkImagePreviewOut:
    """Validate archive, resolve products, detect duplicates, and generate preview report."""
    raw_zip = _decode_b64(data_base64)
    entries = _safe_extract_zip(raw_zip)

    items: list[BulkImagePreviewItem] = []
    seen_hashes_by_prod: dict[int, set[str]] = defaultdict(set)
    matched_counts_by_prod: dict[int, int] = defaultdict(int)

    # Pre-fetch existing primary images and hashes for products in this org
    existing_primaries = set(
        db.scalars(
            select(ProductImage.product_id).where(
                ProductImage.org_id == user.org_id, ProductImage.is_primary
            )
        ).all()
    )

    for filename, content in entries:
        clean_name = Path(filename).name
        file_bytes = len(content)

        # Check format, dimensions and get exact processed WebP hash
        try:
            processed = media.process_image(content)
            width, height = processed.width, processed.height
            sha256 = processed.sha256
        except Exception as e:
            items.append(
                BulkImagePreviewItem(
                    filename=clean_name,
                    status="invalid",
                    file_bytes=file_bytes,
                    message=str(e),
                )
            )
            continue

        # Resolve to Product / SKU
        prod, sku, identifier = resolve_product(db, user.org_id, filename)
        if prod is None:
            items.append(
                BulkImagePreviewItem(
                    filename=clean_name,
                    status="unmatched",
                    file_bytes=file_bytes,
                    width=width,
                    height=height,
                    message="No matching SKU code, barcode, or product ID found in organization",
                )
            )
            continue

        # Check duplicate within this archive or existing on product in DB
        db_dup = db.scalar(
            select(ProductImage.id).where(
                ProductImage.product_id == prod.id, ProductImage.sha256 == sha256
            )
        )
        if db_dup is not None or sha256 in seen_hashes_by_prod[prod.id]:
            items.append(
                BulkImagePreviewItem(
                    filename=clean_name,
                    status="duplicate",
                    product_id=prod.id,
                    product_name=prod.name,
                    sku_code=sku.code if sku else identifier,
                    file_bytes=file_bytes,
                    width=width,
                    height=height,
                    message="Image already exists on this product",
                )
            )
            continue

        seen_hashes_by_prod[prod.id].add(sha256)

        # Primary status check: First image is primary only if product currently has no primary image
        has_existing_primary = prod.id in existing_primaries
        will_be_primary = (not has_existing_primary) and (matched_counts_by_prod[prod.id] == 0)
        matched_counts_by_prod[prod.id] += 1

        items.append(
            BulkImagePreviewItem(
                filename=clean_name,
                status="matched",
                product_id=prod.id,
                product_name=prod.name,
                sku_code=sku.code if sku else identifier,
                file_bytes=file_bytes,
                width=width,
                height=height,
                will_be_primary=will_be_primary,
                message="Ready for import",
            )
        )

    matched_count = sum(1 for i in items if i.status == "matched")
    unmatched_count = sum(1 for i in items if i.status == "unmatched")
    dup_count = sum(1 for i in items if i.status == "duplicate")
    invalid_count = sum(1 for i in items if i.status == "invalid")

    return BulkImagePreviewOut(
        file_name=file_name,
        total_files=len(items),
        matched_files=matched_count,
        unmatched_files=unmatched_count,
        duplicate_files=dup_count,
        invalid_files=invalid_count,
        items=items,
    )


def apply_bulk_images(
    db: Session,
    user: User,
    file_name: str,
    data_base64: str,
    replace_existing: bool = False,
) -> BulkImageImportOut:
    """Execute validated bulk image import, re-encode to WebP, update primary flags, and persist."""
    raw_zip = _decode_b64(data_base64)
    entries = _safe_extract_zip(raw_zip)

    # First pass: parse, validate, and group valid matched images by product
    grouped: dict[int, list[tuple[str, media.ProcessedImage, Product, Sku | None]]] = defaultdict(list)
    results: list[BulkImageImportResultItem] = []
    seen_hashes: dict[int, set[str]] = defaultdict(set)

    for filename, content in entries:
        clean_name = Path(filename).name

        try:
            processed = media.process_image(content)
            sha256 = processed.sha256
        except Exception as e:
            results.append(
                BulkImageImportResultItem(
                    filename=clean_name,
                    status="failed",
                    message=f"Validation failed: {e}",
                )
            )
            continue

        prod, sku, _ = resolve_product(db, user.org_id, filename)
        if prod is None:
            results.append(
                BulkImageImportResultItem(
                    filename=clean_name,
                    status="skipped",
                    message="No matching product found in organization",
                )
            )
            continue

        # Duplicate check against DB and archive
        if not replace_existing:
            db_dup = db.scalar(
                select(ProductImage.id).where(
                    ProductImage.product_id == prod.id, ProductImage.sha256 == sha256
                )
            )
            if db_dup is not None or sha256 in seen_hashes[prod.id]:
                results.append(
                    BulkImageImportResultItem(
                        filename=clean_name,
                        product_id=prod.id,
                        product_name=prod.name,
                        status="skipped",
                        message="Duplicate image already attached to product",
                    )
                )
                continue

        seen_hashes[prod.id].add(sha256)
        grouped[prod.id].append((clean_name, processed, prod, sku))

    # Apply per product
    imported_count = 0
    skipped_count = 0
    failed_count = 0
    updated_product_ids: set[int] = set()

    for prod_id, items_for_prod in grouped.items():
        prod = items_for_prod[0][2]

        if replace_existing:
            # Delete existing images from DB and media storage
            existing = db.scalars(
                select(ProductImage).where(
                    ProductImage.org_id == user.org_id, ProductImage.product_id == prod.id
                )
            ).all()
            for old_img in existing:
                catalog._delete_keys(old_img.storage_key, old_img.thumb_key)
                db.delete(old_img)
            db.flush()
            current_count = 0
            has_primary = False
        else:
            current_count = db.scalar(
                select(func.count(ProductImage.id)).where(ProductImage.product_id == prod.id)
            ) or 0
            has_primary = db.scalar(
                select(ProductImage.id).where(
                    ProductImage.product_id == prod.id, ProductImage.is_primary
                )
            ) is not None

        for clean_name, processed, _, sku in items_for_prod:
            if current_count >= catalog.MAX_IMAGES:
                results.append(
                    BulkImageImportResultItem(
                        filename=clean_name,
                        product_id=prod.id,
                        product_name=prod.name,
                        status="skipped",
                        message=f"Product exceeds maximum image limit of {catalog.MAX_IMAGES}",
                    )
                )
                skipped_count += 1
                continue

            key, thumb = catalog._store(user.org_id, "products", processed)
            is_primary = (not has_primary) and (current_count == 0)
            if is_primary:
                has_primary = True

            img_record = ProductImage(
                org_id=user.org_id,
                product_id=prod.id,
                storage_key=key,
                thumb_key=thumb,
                width=processed.width,
                height=processed.height,
                bytes=len(processed.main),
                sha256=processed.sha256,
                alt_text=f"Product image for {prod.name}" + (f" ({sku.code})" if sku else ""),
                sort_order=current_count,
                is_primary=is_primary,
                created_by=user.id,
            )
            db.add(img_record)
            db.flush()

            current_count += 1
            imported_count += 1
            updated_product_ids.add(prod.id)

            results.append(
                BulkImageImportResultItem(
                    filename=clean_name,
                    product_id=prod.id,
                    product_name=prod.name,
                    image_id=img_record.id,
                    is_primary=is_primary,
                    status="imported",
                    message="Successfully imported",
                )
            )

    skipped_count += sum(1 for r in results if r.status == "skipped")
    failed_count += sum(1 for r in results if r.status == "failed")

    audit.record(
        db,
        user,
        user.org_id,
        "product.images_bulk_import",
        "product_images",
        0,
        data={
            "file_name": file_name,
            "imported": imported_count,
            "products_updated": len(updated_product_ids),
            "replace_existing": replace_existing,
        },
    )

    return BulkImageImportOut(
        file_name=file_name,
        total_files=len(results),
        imported_count=imported_count,
        skipped_count=skipped_count,
        failed_count=failed_count,
        products_updated=len(updated_product_ids),
        items=results,
    )
