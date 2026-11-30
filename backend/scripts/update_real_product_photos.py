"""DealsMart: Update Demo Products with Real High-Resolution Product Photography.

Replaces the temporary graphic cards with real, commercial-grade product photography
for the 24 newly added products across all 5 categories.
"""
from __future__ import annotations

import io
import logging
import subprocess
import urllib.request
from PIL import Image, ImageOps
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.catalog import Product, ProductImage
from app.models.org import Organization, User
from app.services import media

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("update_real_product_photos")

# Curated, photorealistic product photography mapping for each product
PRODUCT_PHOTO_URLS = {
    # 1. Groceries & Staples
    "Demo SunPure Refined Sunflower Oil": "https://images.unsplash.com/photo-1552592074-ea7a91b851b3",
    "Demo Select Silky Kolam Raw Rice": "https://images.unsplash.com/photo-1536304993881-ff6e9eefa2a6",
    "Demo Organic Roasted Chana Dal": "https://images.unsplash.com/photo-1644432757699-bb5a01e8fb0e",
    "Demo Farm Roasted Sooji Rava": "https://images.unsplash.com/photo-1613222097523-87d3e3311c38",

    # 2. Snacks & Beverages
    "Demo Mountain Classic Green Tea": "https://images.unsplash.com/photo-1627435601361-ec25f5b1d0e5",
    "Demo Orchards Alphonso Mango Nectar": "https://images.unsplash.com/photo-1600271886742-f049cd451bba",
    "Demo Crisp Salted Classic Potato Chips": "https://images.unsplash.com/photo-1590165482129-1b8b27698780",
    "Demo Bakery Butter Cashew Cookies": "https://images.unsplash.com/photo-1595397351604-cf490cc38bf1",
    "Demo Crunch Roasted Salted Almonds": "https://images.unsplash.com/photo-1631815333332-e3ffb24e2bf8",

    # 3. Dairy & Breakfast
    "Demo Dairy Fresh Malai Paneer": "https://images.unsplash.com/photo-1631452180519-c014fe946bc7",
    "Demo Farm Fresh Brown Eggs": "https://images.unsplash.com/photo-1498654077810-12c21d4d6dc3",
    "Demo Grain Crunchy Honey Almond Muesli": "https://images.unsplash.com/photo-1724441980123-aca7911329d0",
    "Demo Creamery Greek Strawberry Yogurt": "https://images.unsplash.com/photo-1488477181946-6428a0291777",
    "Demo Dairy Mozzarella Pizza Cheese Shreds": "https://images.unsplash.com/photo-1584450086321-06632ca7faa7",

    # 4. Personal Care
    "Demo Care Neem & Aloe Vera Face Wash": "https://images.unsplash.com/photo-1653919198052-546d44e2458e",
    "Demo Botanics Pure Coconut Hair Oil": "https://images.unsplash.com/photo-1474979266404-7eaacbcd87c5",
    "Demo Smile Eco Bamboo Toothbrush": "https://images.unsplash.com/photo-1589365252845-092198ba5334",
    "Demo Care Shea Butter Body Lotion": "https://images.unsplash.com/photo-1580870069867-74c57ee1bb07",
    "Demo Smile Mint Fresh Mouthwash": "https://images.unsplash.com/photo-1626006864160-aa21716d0204",

    # 5. Home Essentials
    "Demo Shield Citrus Bathroom Cleaner": "https://images.unsplash.com/photo-1563453392212-326f5e854473",
    "Demo Sparkle All-in-1 Dishwasher Pods": "https://images.unsplash.com/photo-1581622558663-b2e33377dfb2",
    "Demo Clean Matic Liquid Laundry Detergent": "https://images.unsplash.com/photo-1626806819282-2c1dc01a5e0c",
    "Demo Fresh Ocean Air Freshener Spray": "https://images.unsplash.com/photo-1632243575963-3143700087ed",
    "Demo Sparkle Heavy Duty Scrub Sponges": "https://images.unsplash.com/photo-1722356541555-eeabc38f80a8",
}


def download_and_crop_square(photo_url: str) -> bytes:
    """Download the photo and crop to a square aspect ratio with clean framing."""
    full_url = f"{photo_url}?w=900&auto=format&fit=crop&q=85"
    res = subprocess.run(
        ["curl", "-s", "-A", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", full_url],
        capture_output=True,
        check=True
    )
    raw_data = res.stdout
    img = Image.open(io.BytesIO(raw_data)).convert("RGB")

    # Crop to square (centered)
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    cropped = img.crop((left, top, left + side, top + side))

    # Resize to standard 800x800
    resized = cropped.resize((800, 800), Image.Resampling.LANCZOS)

    out_buf = io.BytesIO()
    resized.save(out_buf, format="JPEG", quality=90)
    return out_buf.getvalue()


def update_photos() -> int:
    with SessionLocal() as db:
        org = db.scalar(select(Organization).where(Organization.code == "DM"))
        if not org:
            raise RuntimeError("Organization 'DM' not found")
        admin_user = db.scalar(select(User).where(User.org_id == org.id).order_by(User.id))

        updated_count = 0
        for name, photo_url in PRODUCT_PHOTO_URLS.items():
            prod = db.scalar(select(Product).where(Product.org_id == org.id, Product.name == name))
            if not prod:
                logger.warning(f"Product not found: {name}")
                continue

            logger.info(f"Downloading real photo for: {prod.name}...")
            try:
                jpeg_bytes = download_and_crop_square(photo_url)
                proc = media.process_image(jpeg_bytes)

                key = media.new_key(org.id, "products")
                thumb = media.new_key(org.id, "products-thumb")
                media.media_storage().put(key, proc.main, "image/webp")
                media.media_storage().put(thumb, proc.thumb, "image/webp")

                # Look for existing primary image
                existing_imgs = db.scalars(
                    select(ProductImage).where(ProductImage.product_id == prod.id)
                ).all()

                for img in existing_imgs:
                    img.is_primary = False

                new_img = ProductImage(
                    org_id=org.id,
                    product_id=prod.id,
                    storage_key=key,
                    thumb_key=thumb,
                    width=proc.width,
                    height=proc.height,
                    bytes=len(proc.main),
                    sha256=proc.sha256,
                    alt_text=f"Product photo for {prod.name}",
                    sort_order=0,
                    is_primary=True,
                    created_by=admin_user.id if admin_user else 1,
                )
                db.add(new_img)
                db.flush()
                updated_count += 1
                logger.info(f"  Successfully updated image for: {prod.name} (key={key})")
            except Exception as e:
                logger.error(f"  Failed to update image for {prod.name}: {e}")

        db.commit()
        logger.info(f"\nAll done! Updated {updated_count} products with real photography.")
        return updated_count


if __name__ == "__main__":
    update_photos()
