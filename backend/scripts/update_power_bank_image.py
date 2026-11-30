"""Update the product photo for Demo 20000mAh 65W PD Fast Charging Power Bank."""
from __future__ import annotations

import sys
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select
from app.services import media
from app.core.db import SessionLocal
from app.models.org import Organization
from app.models.catalog import Product, ProductImage

IMAGE_PATH = Path("/Users/lapcom/.gemini/antigravity-ide/brain/08aa5c6f-fc3d-4df5-92a1-d05b752e5601/power_bank_demo_1792578372333.jpg")

def update_power_bank_image():
    if not IMAGE_PATH.exists():
        print(f"Error: image not found at {IMAGE_PATH}")
        return

    raw_bytes = IMAGE_PATH.read_bytes()
    proc = media.process_image(raw_bytes)

    with SessionLocal() as db:
        org = db.scalar(select(Organization).order_by(Organization.id))
        if not org:
            print("No organization found")
            return

        prod = db.scalar(
            select(Product).where(Product.name.like("%Power Bank%"))
        )
        if not prod:
            print("Product not found")
            return

        print(f"Found product: ID={prod.id}, Name={prod.name}")

        key = media.new_key(org.id, "products")
        thumb = media.new_key(org.id, "products-thumb")
        media.media_storage().put(key, proc.main, "image/webp")
        media.media_storage().put(thumb, proc.thumb, "image/webp")

        existing_img = db.scalar(
            select(ProductImage).where(ProductImage.product_id == prod.id, ProductImage.is_primary)
        )
        if existing_img:
            print(f"Updating existing image record {existing_img.id}...")
            existing_img.storage_key = key
            existing_img.thumb_key = thumb
            existing_img.width = proc.width
            existing_img.height = proc.height
            existing_img.bytes = len(proc.main)
            existing_img.sha256 = proc.sha256
            existing_img.alt_text = f"Product image for {prod.name}"
        else:
            print("Creating new image record...")
            img_record = ProductImage(
                org_id=org.id,
                product_id=prod.id,
                storage_key=key,
                thumb_key=thumb,
                width=proc.width,
                height=proc.height,
                bytes=len(proc.main),
                sha256=proc.sha256,
                alt_text=f"Product image for {prod.name}",
                sort_order=0,
                is_primary=True,
                created_by=prod.created_by,
            )
            db.add(img_record)

        db.commit()
        print("Successfully updated power bank product image!")

if __name__ == "__main__":
    update_power_bank_image()
