"""DealsMart: Additional Products Seeder (Top up each category to 10 products).

Idempotently adds 25 new products (5 in each of the 5 categories) complete with:
- Subcategory associations
- SKU variants with barcodes and pricing
- High-res primary product images processed through the DealsMart media pipeline
- Stock receipts (50 units per SKU) recorded on the inventory ledger for the demo branch
"""
from __future__ import annotations

import io
import logging
import os
from decimal import Decimal
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.models.catalog import Category, Product, ProductImage, ProductStatus, Sku
from app.models.inventory import InventoryMovement, MovementType
from app.models.location import Location
from app.models.org import Organization, User
from app.services import media
from app.services.inventory import MovementRequest, apply_movement

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("seed_additional_products")


# --- Premium Product Image Card Renderer -----------------------------------------------------------------------------

def render_product_card(
    title: str,
    subtitle: str,
    badge_text: str,
    price_str: str,
    category_name: str,
    bg_color: tuple[int, int, int],
    accent_color: tuple[int, int, int],
    icon_type: str = "product",
) -> bytes:
    """Render an 800x800 high-resolution e-commerce visual presentation card."""
    width, height = 800, 800
    img = Image.new("RGB", (width, height), color=(250, 250, 252))
    draw = ImageDraw.Draw(img)

    # Load system fonts safely
    font_bold_path = "/System/Library/Fonts/Supplemental/Arial.ttf"
    font_reg_path = "/System/Library/Fonts/SFNS.ttf"
    if not os.path.exists(font_reg_path):
        font_reg_path = font_bold_path

    try:
        font_brand = ImageFont.truetype(font_bold_path, 22)
        font_title = ImageFont.truetype(font_bold_path, 34)
        font_subtitle = ImageFont.truetype(font_reg_path, 24)
        font_badge = ImageFont.truetype(font_bold_path, 20)
        font_price = ImageFont.truetype(font_bold_path, 36)
        font_footer = ImageFont.truetype(font_reg_path, 18)
    except Exception:
        font_brand = font_title = font_subtitle = font_badge = font_price = font_footer = ImageFont.load_default()

    # Outer container card with subtle rounded border
    margin = 30
    draw.rounded_rectangle(
        [(margin, margin), (width - margin, height - margin)],
        radius=28,
        fill=(255, 255, 255),
        outline=(226, 232, 240),
        width=2,
    )

    # Top Category & Store Bar
    draw.rounded_rectangle(
        [(margin + 16, margin + 16), (width - margin - 16, margin + 70)],
        radius=14,
        fill=bg_color,
    )
    draw.text((margin + 36, margin + 43), f"DEALSMART • {category_name.upper()}", fill=accent_color, font=font_brand, anchor="lm")
    draw.text((width - margin - 36, margin + 43), "OFFICIAL DEMO CATALOG", fill=accent_color, font=font_brand, anchor="rm")

    # Center Visual Stage (Circle with soft radial tint)
    cx, cy, radius = 400, 310, 160
    draw.ellipse(
        [(cx - radius, cy - radius), (cx + radius, cy + radius)],
        fill=bg_color,
        outline=accent_color,
        width=3,
    )
    # Inner decorative ring
    draw.ellipse(
        [(cx - radius + 15, cy - radius + 15), (cx + radius - 15, cy + radius - 15)],
        outline=(255, 255, 255),
        width=3,
    )

    # Badge in center stage
    badge_w, badge_h = 240, 48
    bx0, by0 = cx - badge_w // 2, cy - 24
    draw.rounded_rectangle(
        [(bx0, by0), (bx0 + badge_w, by0 + badge_h)],
        radius=24,
        fill=accent_color,
    )
    draw.text((cx, cy), badge_text, fill=(255, 255, 255), font=font_badge, anchor="mm")

    # Sub-indicator icon label above badge
    draw.text((cx, cy - 55), "PREMIUM SELECTION", fill=accent_color, font=font_brand, anchor="mm")
    draw.text((cx, cy + 55), "GUARANTEED FRESH", fill=(100, 116, 139), font=font_footer, anchor="mm")

    # Product Title (wrapped if needed)
    words = title.split()
    if len(words) > 5:
        line1 = " ".join(words[:4])
        line2 = " ".join(words[4:])
        draw.text((cx, 530), line1, fill=(15, 23, 42), font=font_title, anchor="mm")
        draw.text((cx, 575), line2, fill=(15, 23, 42), font=font_title, anchor="mm")
    else:
        draw.text((cx, 545), title, fill=(15, 23, 42), font=font_title, anchor="mm")

    # Subtitle / description
    draw.text((cx, 620), subtitle, fill=(100, 116, 139), font=font_subtitle, anchor="mm")

    # Bottom Price & Trust Bar
    bar_y0 = 665
    draw.rounded_rectangle(
        [(margin + 20, bar_y0), (width - margin - 20, bar_y0 + 75)],
        radius=16,
        fill=(248, 250, 252),
        outline=(226, 232, 240),
        width=1,
    )
    draw.text((margin + 45, bar_y0 + 38), f"₹{price_str}", fill=accent_color, font=font_price, anchor="lm")
    draw.text((margin + 210, bar_y0 + 38), "MRP (Inclusive of all taxes)", fill=(148, 163, 184), font=font_footer, anchor="lm")
    draw.text((width - margin - 45, bar_y0 + 38), "In Stock • Local Delivery Available", fill=(22, 101, 52), font=font_brand, anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# --- Catalog Definitions for 25 Additional Products ------------------------------------------------------------------

ADDITIONAL_PRODUCTS = [
    # -------------------------------------------------------------------------
    # 1. Groceries & Staples (Parent ID 23, slug: groceries-staples)
    # -------------------------------------------------------------------------
    {
        "name": "Demo Organic Yellow Moong Dal",
        "subcategory_slug": "dals-pulses",
        "parent_slug": "groceries-staples",
        "subtitle": "Unpolished Golden Split Moong • High Protein",
        "description": "Premium unpolished golden yellow split moong dal. High in protein, easy to digest, and perfect for comforting dal and khichdi.",
        "tax_rate_pct": Decimal("5.00"),
        "ai_image_path": "/Users/lapcom/.gemini/antigravity-ide/brain/08aa5c6f-fc3d-4df5-92a1-d05b752e5601/yellow_moong_dal_pack_1792047419890.jpg",
        "bg_color": (232, 245, 233),
        "accent_color": (46, 125, 50),
        "badge": "100% ORGANIC",
        "skus": [
            {"code": "DEMO-MOONGDAL-1KG", "barcode": "DEMO890100000041", "price": Decimal("145.00"), "weight_kg": Decimal("1.0"), "attributes": {"pack_size": "1 kg"}},
        ],
    },
    {
        "name": "Demo SunPure Refined Sunflower Oil",
        "subcategory_slug": "edible-oils-ghee",
        "parent_slug": "groceries-staples",
        "subtitle": "Light Cooking Oil • Enriched with Vitamin A & D",
        "description": "Light and clear refined sunflower oil enriched with Vitamins A & D. Low absorption formula ideal for everyday Indian cooking.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (255, 253, 231),
        "accent_color": (245, 127, 23),
        "badge": "VITAMIN ENRICHED",
        "skus": [
            {"code": "DEMO-SUNFLOWEROIL-1L", "barcode": "DEMO890100000042", "price": Decimal("135.00"), "weight_kg": Decimal("0.92"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    {
        "name": "Demo Select Silky Kolam Raw Rice",
        "subcategory_slug": "rice-rice-products",
        "parent_slug": "groceries-staples",
        "subtitle": "Naturally Aged Kolam Rice • Soft & Non-Sticky",
        "description": "Naturally aged medium-grain Kolam raw white rice. Known for its pleasant aroma, delicate texture, and non-sticky cooking.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (232, 245, 233),
        "accent_color": (46, 125, 50),
        "badge": "AGED GRAINS",
        "skus": [
            {"code": "DEMO-KOLAMRICE-5KG", "barcode": "DEMO890100000043", "price": Decimal("320.00"), "weight_kg": Decimal("5.0"), "attributes": {"pack_size": "5 kg"}},
        ],
    },
    {
        "name": "Demo Organic Roasted Chana Dal",
        "subcategory_slug": "dals-pulses",
        "parent_slug": "groceries-staples",
        "subtitle": "Crunchy Roasted Bengal Gram • Healthy Snack",
        "description": "Crisp, evenly roasted split Bengal gram. Ideal for traditional coconut chutneys, healthy snacking, and savory namkeens.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (255, 248, 225),
        "accent_color": (255, 143, 0),
        "badge": "NATURALLY ROASTED",
        "skus": [
            {"code": "DEMO-CHANADAL-500G", "barcode": "DEMO890100000044", "price": Decimal("65.00"), "weight_kg": Decimal("0.5"), "attributes": {"pack_size": "500 g"}},
        ],
    },
    {
        "name": "Demo Farm Roasted Sooji Rava",
        "subcategory_slug": "atta-flours-sooji",
        "parent_slug": "groceries-staples",
        "subtitle": "Pre-Roasted Semolina • For Fluffy Upma & Halwa",
        "description": "Pre-roasted granulated wheat semolina for quick, lump-free preparation of delicious upma, sheera, halwa, and rava dosa.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (232, 245, 233),
        "accent_color": (46, 125, 50),
        "badge": "READY TO COOK",
        "skus": [
            {"code": "DEMO-SOOJI-1KG", "barcode": "DEMO890100000045", "price": Decimal("58.00"), "weight_kg": Decimal("1.0"), "attributes": {"pack_size": "1 kg"}},
        ],
    },

    # -------------------------------------------------------------------------
    # 2. Snacks & Beverages (Parent ID 24, slug: snacks-beverages)
    # -------------------------------------------------------------------------
    {
        "name": "Demo Mountain Classic Green Tea",
        "subcategory_slug": "tea-coffee",
        "parent_slug": "snacks-beverages",
        "subtitle": "High Altitude Whole Leaf • Rich in Antioxidants",
        "description": "Handpicked whole green tea leaves from high-altitude estates. Rich in natural antioxidants with a smooth, refreshing vegetal note.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (232, 245, 233),
        "accent_color": (56, 142, 60),
        "badge": "ANTIOXIDANT RICH",
        "skus": [
            {"code": "DEMO-GREENTEA-25TB", "barcode": "DEMO890100000046", "price": Decimal("180.00"), "weight_kg": Decimal("0.15"), "attributes": {"pack_size": "25 Tea Bags"}},
        ],
    },
    {
        "name": "Demo Orchards Alphonso Mango Nectar",
        "subcategory_slug": "fruit-juices-drinks",
        "parent_slug": "snacks-beverages",
        "subtitle": "Ratnagiri Alphonso Mangoes • No Added Colors",
        "description": "Thick, indulgent fruit beverage made from ripe Ratnagiri Alphonso mango pulp. No artificial colors or preservatives.",
        "tax_rate_pct": Decimal("12.00"),
        "bg_color": (255, 243, 224),
        "accent_color": (230, 81, 0),
        "badge": "REAL MANGO PULP",
        "skus": [
            {"code": "DEMO-MANGONECTAR-1L", "barcode": "DEMO890100000047", "price": Decimal("110.00"), "weight_kg": Decimal("1.05"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    {
        "name": "Demo Crisp Salted Classic Potato Chips",
        "subcategory_slug": "chips-savory-snacks",
        "parent_slug": "snacks-beverages",
        "subtitle": "Kettle Fried • Seasoned with Mineral Rock Salt",
        "description": "Thinly sliced farm potatoes kettle-fried in pure edible vegetable oil and sprinkled with fine mineral rock salt.",
        "tax_rate_pct": Decimal("12.00"),
        "bg_color": (227, 242, 253),
        "accent_color": (25, 118, 210),
        "badge": "ROCK SALT CRUNCH",
        "skus": [
            {"code": "DEMO-SALTCHIPS-100G", "barcode": "DEMO890100000048", "price": Decimal("35.00"), "weight_kg": Decimal("0.1"), "attributes": {"pack_size": "100 g"}},
        ],
    },
    {
        "name": "Demo Bakery Butter Cashew Cookies",
        "subcategory_slug": "biscuits-cookies",
        "parent_slug": "snacks-beverages",
        "subtitle": "Artisanal Recipe • Melt-in-Mouth Butter & Cashews",
        "description": "Traditional bakery cookies baked with real dairy butter and studded with roasted crunchy cashew nut chunks.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (255, 248, 225),
        "accent_color": (216, 67, 21),
        "badge": "100% REAL BUTTER",
        "skus": [
            {"code": "DEMO-CASHEWCOOKIES-200G", "barcode": "DEMO890100000049", "price": Decimal("85.00"), "weight_kg": Decimal("0.22"), "attributes": {"pack_size": "200 g"}},
        ],
    },
    {
        "name": "Demo Crunch Roasted Salted Almonds",
        "subcategory_slug": "chips-savory-snacks",
        "parent_slug": "snacks-beverages",
        "subtitle": "California Whole Almonds • Sea Salted & Roasted",
        "description": "Slow dry-roasted California whole almonds lightly tossed in sea salt. High in healthy fats, vitamin E, and protein.",
        "tax_rate_pct": Decimal("12.00"),
        "bg_color": (255, 243, 224),
        "accent_color": (191, 54, 12),
        "badge": "SUPER SNACK",
        "skus": [
            {"code": "DEMO-SALTEDALMONDS-200G", "barcode": "DEMO890100000050", "price": Decimal("240.00"), "weight_kg": Decimal("0.2"), "attributes": {"pack_size": "200 g"}},
        ],
    },

    # -------------------------------------------------------------------------
    # 3. Dairy & Breakfast (Parent ID 25, slug: dairy-breakfast)
    # -------------------------------------------------------------------------
    {
        "name": "Demo Dairy Fresh Malai Paneer",
        "subcategory_slug": "butter-cheese",
        "parent_slug": "dairy-breakfast",
        "subtitle": "Soft Cow Milk Paneer • Vacuum Sealed Freshness",
        "description": "Vacuum-sealed block of velvety fresh malai paneer crafted from whole cow milk. Unmatched softness and melt-in-mouth texture.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (225, 245, 254),
        "accent_color": (2, 119, 189),
        "badge": "SOFT & RICH",
        "skus": [
            {"code": "DEMO-PANEER-200G", "barcode": "DEMO890100000051", "price": Decimal("95.00"), "weight_kg": Decimal("0.2"), "attributes": {"pack_size": "200 g"}},
        ],
    },
    {
        "name": "Demo Farm Fresh Brown Eggs",
        "subcategory_slug": "milk-curd",
        "parent_slug": "dairy-breakfast",
        "subtitle": "Free Range Brown Eggs • Rich in Protein & Omega-3",
        "description": "Nutrient-dense farm fresh brown eggs from healthy free-range hens. Thick yolks rich in protein, omega-3, and essential vitamins.",
        "tax_rate_pct": Decimal("0.00"),
        "bg_color": (239, 235, 233),
        "accent_color": (109, 76, 65),
        "badge": "FREE RANGE",
        "skus": [
            {"code": "DEMO-EGGS-6PK", "barcode": "DEMO890100000052", "price": Decimal("65.00"), "weight_kg": Decimal("0.35"), "attributes": {"pack_size": "Pack of 6"}},
        ],
    },
    {
        "name": "Demo Grain Crunchy Honey Almond Muesli",
        "subcategory_slug": "oats-cereals",
        "parent_slug": "dairy-breakfast",
        "subtitle": "Whole Grain Clusters • Almonds, Raisins & Honey",
        "description": "Toasted rolled oats, wheat flakes, whole almonds, and raisins coated in natural wildflower honey. Breakfast fuel for the entire family.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (255, 248, 225),
        "accent_color": (245, 127, 23),
        "badge": "WHOLE GRAIN",
        "skus": [
            {"code": "DEMO-MUESLI-400G", "barcode": "DEMO890100000053", "price": Decimal("260.00"), "weight_kg": Decimal("0.42"), "attributes": {"pack_size": "400 g"}},
        ],
    },
    {
        "name": "Demo Creamery Greek Strawberry Yogurt",
        "subcategory_slug": "milk-curd",
        "parent_slug": "dairy-breakfast",
        "subtitle": "Thick Greek Yogurt • Real Fruit Bits & Probiotics",
        "description": "Thick-strained Greek yogurt blended with real strawberry chunks. Contains live active gut-friendly probiotic cultures.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (252, 228, 236),
        "accent_color": (194, 24, 91),
        "badge": "PROBIOTIC RICH",
        "skus": [
            {"code": "DEMO-STRAWBERRYOGURT-100G", "barcode": "DEMO890100000054", "price": Decimal("45.00"), "weight_kg": Decimal("0.1"), "attributes": {"pack_size": "100 g"}},
        ],
    },
    {
        "name": "Demo Dairy Mozzarella Pizza Cheese Shreds",
        "subcategory_slug": "butter-cheese",
        "parent_slug": "dairy-breakfast",
        "subtitle": "Shredded Mozzarella • Outstanding Melt & Stretch",
        "description": "Finely shredded pure mozzarella cheese with outstanding stretch, golden browning, and creamy mild dairy flavor for homemade pizzas.",
        "tax_rate_pct": Decimal("12.00"),
        "bg_color": (255, 243, 224),
        "accent_color": (230, 81, 0),
        "badge": "PERFECT STRETCH",
        "skus": [
            {"code": "DEMO-MOZZARELLA-200G", "barcode": "DEMO890100000055", "price": Decimal("140.00"), "weight_kg": Decimal("0.2"), "attributes": {"pack_size": "200 g"}},
        ],
    },

    # -------------------------------------------------------------------------
    # 4. Personal Care (Parent ID 26, slug: personal-care)
    # -------------------------------------------------------------------------
    {
        "name": "Demo Care Neem & Aloe Vera Face Wash",
        "subcategory_slug": "soaps-body-wash",
        "parent_slug": "personal-care",
        "subtitle": "Herbal Deep Clean • Soap-Free Acne Control",
        "description": "Soap-free herbal face cleanser with active neem extract and organic aloe vera gel. Clears excess sebum and prevents acne.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (232, 245, 233),
        "accent_color": (46, 125, 50),
        "badge": "SOAP FREE",
        "skus": [
            {"code": "DEMO-FACEWASH-150ML", "barcode": "DEMO890100000056", "price": Decimal("165.00"), "weight_kg": Decimal("0.18"), "attributes": {"pack_size": "150 ml"}},
        ],
    },
    {
        "name": "Demo Botanics Pure Coconut Hair Oil",
        "subcategory_slug": "hair-care",
        "parent_slug": "personal-care",
        "subtitle": "Cold Pressed Virgin Coconut • Root Nourishment",
        "description": "100% pure cold-pressed edible-grade virgin coconut oil for deep scalp hydration, hair strength, and natural luster.",
        "tax_rate_pct": Decimal("5.00"),
        "bg_color": (227, 242, 253),
        "accent_color": (2, 119, 189),
        "badge": "100% PURE",
        "skus": [
            {"code": "DEMO-COCONUTOIL-200ML", "barcode": "DEMO890100000057", "price": Decimal("95.00"), "weight_kg": Decimal("0.2"), "attributes": {"pack_size": "200 ml"}},
        ],
    },
    {
        "name": "Demo Smile Eco Bamboo Toothbrush",
        "subcategory_slug": "oral-care",
        "parent_slug": "personal-care",
        "subtitle": "Biodegradable Bamboo • Soft Charcoal Bristles (2-Pk)",
        "description": "Pack of 2 biodegradable moso bamboo toothbrushes fitted with ultra-soft charcoal-infused antimicrobial bristles.",
        "tax_rate_pct": Decimal("12.00"),
        "bg_color": (241, 248, 233),
        "accent_color": (85, 139, 47),
        "badge": "ECO FRIENDLY",
        "skus": [
            {"code": "DEMO-BAMBOOBRUSH-2PK", "barcode": "DEMO890100000058", "price": Decimal("120.00"), "weight_kg": Decimal("0.05"), "attributes": {"pack_size": "Pack of 2"}},
        ],
    },
    {
        "name": "Demo Care Shea Butter Body Lotion",
        "subcategory_slug": "soaps-body-wash",
        "parent_slug": "personal-care",
        "subtitle": "Raw African Shea Butter • 48H Intense Moisture",
        "description": "Non-greasy nourishing body lotion formulated with raw African shea butter and vitamin E. Provides up to 48 hours of intense hydration.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (255, 248, 225),
        "accent_color": (141, 110, 99),
        "badge": "48H MOISTURE",
        "skus": [
            {"code": "DEMO-BODYLOTION-300ML", "barcode": "DEMO890100000059", "price": Decimal("245.00"), "weight_kg": Decimal("0.32"), "attributes": {"pack_size": "300 ml"}},
        ],
    },
    {
        "name": "Demo Smile Mint Fresh Mouthwash",
        "subcategory_slug": "oral-care",
        "parent_slug": "personal-care",
        "subtitle": "Peppermint Clean • Zero Alcohol Plaque Defense",
        "description": "Alcohol-free antibacterial oral rinse with active peppermint extract. Fights plaque, strengthens tooth enamel, and freshens breath.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (224, 247, 250),
        "accent_color": (0, 131, 143),
        "badge": "ZERO ALCOHOL",
        "skus": [
            {"code": "DEMO-MOUTHWASH-250ML", "barcode": "DEMO890100000060", "price": Decimal("130.00"), "weight_kg": Decimal("0.28"), "attributes": {"pack_size": "250 ml"}},
        ],
    },

    # -------------------------------------------------------------------------
    # 5. Home Essentials (Parent ID 27, slug: home-essentials)
    # -------------------------------------------------------------------------
    {
        "name": "Demo Shield Citrus Bathroom Cleaner",
        "subcategory_slug": "surface-cleaners",
        "parent_slug": "home-essentials",
        "subtitle": "Limescale & Soap Scum Dissolve • Citrus Sparkle",
        "description": "Powerful limescale and soap scum remover spray for bathroom tiles, taps, sinks, and shower glass with zesty citrus freshness.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (255, 243, 224),
        "accent_color": (239, 108, 0),
        "badge": "LIMESCALE EXPERT",
        "skus": [
            {"code": "DEMO-BATHCLEANER-500ML", "barcode": "DEMO890100000061", "price": Decimal("115.00"), "weight_kg": Decimal("0.55"), "attributes": {"pack_size": "500 ml"}},
        ],
    },
    {
        "name": "Demo Sparkle All-in-1 Dishwasher Pods",
        "subcategory_slug": "dishwashing-supplies",
        "parent_slug": "home-essentials",
        "subtitle": "Tough Greaselifter • Glass Protection (30 Pack)",
        "description": "Pre-measured detergent pods for automatic dishwashers. Dissolves burnt-on grease, prevents water spots, and leaves glassware sparkling.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (227, 242, 253),
        "accent_color": (21, 101, 192),
        "badge": "30 PODS PACK",
        "skus": [
            {"code": "DEMO-DISHTABS-30PK", "barcode": "DEMO890100000062", "price": Decimal("399.00"), "weight_kg": Decimal("0.5"), "attributes": {"pack_size": "30 Pods"}},
        ],
    },
    {
        "name": "Demo Clean Matic Liquid Laundry Detergent",
        "subcategory_slug": "detergents-laundry",
        "parent_slug": "home-essentials",
        "subtitle": "Front & Top Load Expert • Deep Stain Dissolve",
        "description": "Ultra-concentrated liquid laundry detergent specially engineered for high-efficiency front load and top load washing machines.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (232, 234, 246),
        "accent_color": (40, 53, 147),
        "badge": "FRONT & TOP LOAD",
        "skus": [
            {"code": "DEMO-LIQUIDDETERGENT-1L", "barcode": "DEMO890100000063", "price": Decimal("220.00"), "weight_kg": Decimal("1.05"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    {
        "name": "Demo Fresh Ocean Air Freshener Spray",
        "subcategory_slug": "surface-cleaners",
        "parent_slug": "home-essentials",
        "subtitle": "Odor Elimination Mist • Long-Lasting Ocean Breeze",
        "description": "Refreshing room and linen freshener with active odor-neutralizing molecules and crisp ocean mist aroma.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (224, 247, 250),
        "accent_color": (0, 131, 143),
        "badge": "ODOR NEUTRALIZER",
        "skus": [
            {"code": "DEMO-AIRFRESHENER-300ML", "barcode": "DEMO890100000064", "price": Decimal("150.00"), "weight_kg": Decimal("0.25"), "attributes": {"pack_size": "300 ml"}},
        ],
    },
    {
        "name": "Demo Sparkle Heavy Duty Scrub Sponges",
        "subcategory_slug": "dishwashing-supplies",
        "parent_slug": "home-essentials",
        "subtitle": "Non-Scratch Scouring Pad + Absorbent Foam (3-Pk)",
        "description": "Pack of 3 multi-purpose kitchen sponges featuring high-absorbency yellow cellulose and green anti-scratch scouring scrub pads.",
        "tax_rate_pct": Decimal("18.00"),
        "bg_color": (255, 253, 231),
        "accent_color": (46, 125, 50),
        "badge": "NON-SCRATCH",
        "skus": [
            {"code": "DEMO-SCRUBSPONGE-3PK", "barcode": "DEMO890100000065", "price": Decimal("75.00"), "weight_kg": Decimal("0.08"), "attributes": {"pack_size": "Pack of 3"}},
        ],
    },
]


def seed_additional_products(stock_units: int = 50) -> dict[str, Any]:
    """Seed 25 additional products to top up each parent category to 10 products."""
    with SessionLocal() as db:
        # 1. Organization & Actor
        org = db.scalar(select(Organization).where(Organization.code == "DM"))
        if not org:
            raise RuntimeError("Organization 'DM' not found.")

        admin_user = db.scalar(select(User).where(User.org_id == org.id).order_by(User.id))
        if not admin_user:
            raise RuntimeError("Admin user not found.")

        # 2. Branch
        branch = db.scalar(select(Location).where(Location.org_id == org.id, Location.code == "DEMO-BR-BLR-01"))
        if not branch:
            raise RuntimeError("Demo branch 'DEMO-BR-BLR-01' not found.")

        # 3. Subcategories map
        subcategories = db.scalars(select(Category).where(Category.org_id == org.id, Category.parent_id != None)).all()
        subcat_map = {s.slug: s for s in subcategories}

        parent_categories = db.scalars(select(Category).where(Category.org_id == org.id, Category.parent_id == None)).all()
        parent_map = {p.slug: p for p in parent_categories}

        products_created = 0
        skus_created = 0
        images_created = 0
        all_skus: list[Sku] = []

        for p_data in ADDITIONAL_PRODUCTS:
            subcat = subcat_map[p_data["subcategory_slug"]]
            parent_cat = parent_map[p_data["parent_slug"]]

            prod = db.scalar(select(Product).where(Product.org_id == org.id, Product.name == p_data["name"]))
            if prod is None:
                prod = Product(
                    org_id=org.id,
                    category_id=subcat.id,
                    name=p_data["name"],
                    description=p_data["description"],
                    tax_rate_pct=p_data["tax_rate_pct"],
                    status=ProductStatus.ACTIVE,
                    is_visible=True,
                )
                db.add(prod)
                db.flush()
                products_created += 1
                logger.info(f"Created Product: {prod.name} (id={prod.id})")
            else:
                prod.category_id = subcat.id
                prod.status = ProductStatus.ACTIVE
                prod.is_visible = True
                prod.tax_rate_pct = p_data["tax_rate_pct"]
                db.flush()

            # SKUs
            for s_data in p_data["skus"]:
                sku = db.scalar(select(Sku).where(Sku.org_id == org.id, Sku.code == s_data["code"]))
                if sku is None:
                    sku = Sku(
                        org_id=org.id,
                        product_id=prod.id,
                        code=s_data["code"],
                        barcode=s_data["barcode"],
                        price=s_data["price"],
                        weight_kg=s_data.get("weight_kg"),
                        attributes=s_data.get("attributes", {}),
                        is_active=True,
                    )
                    db.add(sku)
                    db.flush()
                    skus_created += 1
                    logger.info(f"  Created SKU: {sku.code} ({s_data['price']})")
                else:
                    sku.price = s_data["price"]
                    sku.barcode = s_data["barcode"]
                    sku.attributes = s_data.get("attributes", {})
                    sku.is_active = True
                    db.flush()
                all_skus.append(sku)

            # Primary Product Image
            existing_img = db.scalar(
                select(ProductImage).where(ProductImage.product_id == prod.id, ProductImage.is_primary)
            )
            if existing_img is None:
                ai_path = p_data.get("ai_image_path")
                if ai_path and os.path.exists(ai_path):
                    with open(ai_path, "rb") as f:
                        raw_bytes = f.read()
                    logger.info(f"  Using AI studio photo for {prod.name}")
                else:
                    lead_sku = p_data["skus"][0]
                    raw_bytes = render_product_card(
                        title=prod.name,
                        subtitle=p_data["subtitle"],
                        badge_text=p_data["badge"],
                        price_str=f"{lead_sku['price']:.2f}",
                        category_name=parent_cat.name,
                        bg_color=p_data["bg_color"],
                        accent_color=p_data["accent_color"],
                    )
                    logger.info(f"  Rendered premium visual card for {prod.name}")

                proc = media.process_image(raw_bytes)
                key, thumb = media.new_key(org.id, "products"), media.new_key(org.id, "products-thumb")
                media.media_storage().put(key, proc.main, "image/webp")
                media.media_storage().put(thumb, proc.thumb, "image/webp")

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
                    created_by=admin_user.id,
                )
                db.add(img_record)
                db.flush()
                images_created += 1

        # 4. Inventory Stock via apply_movement (RECEIPT)
        movements_applied = 0
        movements_skipped = 0

        for sku in all_skus:
            idempotency_key = f"demo-stock-seed-{branch.id}-{sku.code}"
            req = MovementRequest(
                location_id=branch.id,
                sku_id=sku.id,
                type=MovementType.RECEIPT,
                on_hand_delta=stock_units,
                reference_type="demo_seed",
                reference_id=f"seed-{sku.code}",
                reason="Demo catalog stock receipt for new products",
            )
            existing_m = db.scalar(
                select(InventoryMovement).where(
                    InventoryMovement.org_id == org.id,
                    InventoryMovement.idempotency_key == idempotency_key,
                )
            )
            if existing_m is not None:
                movements_skipped += 1
            else:
                apply_movement(db, actor=admin_user, req=req, idempotency_key=idempotency_key)
                movements_applied += 1

        db.commit()

        # 5. Final Category Verification
        category_counts: dict[str, int] = {}
        for parent in parent_categories:
            subs = db.scalars(select(Category).where(Category.parent_id == parent.id)).all()
            sub_ids = [s.id for s in subs] + [parent.id]
            cnt = db.scalar(select(func.count(Product.id)).where(Product.category_id.in_(sub_ids)))
            category_counts[parent.name] = cnt

        total_products = db.scalar(select(func.count(Product.id)).where(Product.org_id == org.id))
        total_skus = db.scalar(select(func.count(Sku.id)).where(Sku.org_id == org.id))

        summary = {
            "products_created": products_created,
            "skus_created": skus_created,
            "images_created": images_created,
            "movements_applied": movements_applied,
            "movements_skipped": movements_skipped,
            "total_products": total_products,
            "total_skus": total_skus,
            "category_counts": category_counts,
        }
        logger.info(f"Seed complete: {summary}")
        return summary


if __name__ == "__main__":
    summary = seed_additional_products()
    print("\n--- SEED EXECUTION SUMMARY ---")
    for k, v in summary.items():
        print(f"  {k}: {v}")
