#!/usr/bin/env python3
"""Upload AI-generated demo product images through DealsMart's bulk image importer and set as primary."""

import base64
import io
import sys
import zipfile
from pathlib import Path

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.catalog import Product, ProductImage, Sku
from app.models.org import Organization, User
from app.services.bulk_image_import import apply_bulk_images, preview_bulk_images
from app.services.catalog import update_image


def run():
    images_dir = Path("assets/demo_images")
    if not images_dir.is_dir():
        print(f"Directory {images_dir} does not exist.")
        sys.exit(1)

    image_files = sorted(list(images_dir.glob("*.jpg")) + list(images_dir.glob("*.png")) + list(images_dir.glob("*.webp")))
    if not image_files:
        print(f"No images found in {images_dir}.")
        sys.exit(1)

    print(f"Found {len(image_files)} demo images to package into ZIP archive...")

    # Build ZIP archive in memory
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in image_files:
            zf.writestr(f.name, f.read_bytes())
            print(f"  + Added: {f.name} ({f.stat().st_size:,} bytes)")

    raw_zip = buf.getvalue()
    zip_b64 = base64.b64encode(raw_zip).decode("ascii")

    # Save physical zip file for administrative audit
    zip_path = Path("assets/dealsmart_demo_images.zip")
    zip_path.write_bytes(raw_zip)
    print(f"ZIP archive saved to {zip_path} ({len(raw_zip):,} bytes)")

    with SessionLocal() as db:
        org = db.scalar(select(Organization).where(Organization.code == "DM"))
        if not org:
            print("Organization DM not found.")
            sys.exit(1)

        admin = db.scalar(select(User).where(User.org_id == org.id).order_by(User.id))
        if not admin:
            print("No admin user found for organization DM.")
            sys.exit(1)

        print(f"\nRunning Bulk Preview for org {org.code} as {admin.email}...")
        preview = preview_bulk_images(db, admin, zip_path.name, zip_b64)
        print(f"Preview Results: Total={preview.total_files}, Matched={preview.matched_files}, Unmatched={preview.unmatched_files}, Duplicate={preview.duplicate_files}, Invalid={preview.invalid_files}")

        for item in preview.items:
            print(f"  - [{item.status.upper()}] {item.filename} -> Product: {item.product_name} ({item.sku_code}) | {item.width}x{item.height}")

        print(f"\nExecuting Bulk Upload Import (preserving existing galleries)...")
        result = apply_bulk_images(db, admin, zip_path.name, zip_b64, replace_existing=False)
        print(f"Import Results: Imported={result.imported_count}, Skipped={result.skipped_count}, Failed={result.failed_count}, Products Updated={result.products_updated}")

        # Set newly imported images as primary
        print(f"\nSetting approved imported images as primary on products...")
        promoted = 0
        for item in result.items:
            if item.status == "imported" and item.product_id and item.image_id:
                update_image(db, admin, item.product_id, item.image_id, {"is_primary": True, "sort_order": 0})
                promoted += 1
                print(f"  ✓ Product #{item.product_id} ({item.product_name}): Image #{item.image_id} set as Primary")
            elif item.status == "skipped" and item.product_id:
                # If already uploaded before, ensure the latest matching image is primary
                latest_img = db.scalar(
                    select(ProductImage)
                    .where(ProductImage.product_id == item.product_id)
                    .order_by(ProductImage.id.desc())
                )
                if latest_img:
                    update_image(db, admin, item.product_id, latest_img.id, {"is_primary": True, "sort_order": 0})
                    promoted += 1
                    print(f"  ✓ Product #{item.product_id} ({item.product_name}): Existing Image #{latest_img.id} set as Primary")

        db.commit()
        print(f"\nSuccessfully configured {promoted} primary product images.")


if __name__ == "__main__":
    run()
