"""DealsMart Phase 1: Realistic Demonstration Product Catalog Setup.

Creates a complete, realistic, and fully ledger-backed demo catalog for the DM organization:
1. Demo region and active branch ("DealsMart Demo Store - Indiranagar") with online commerce enabled.
2. 5 parent categories and 15 subcategories with hierarchy and demo iconography.
3. 25 realistic demonstration products across all categories with full metadata.
4. 40 SKU variants with distinct pack sizes, barcodes, prices, and physical specs.
5. High-resolution WebP demonstration placeholder images processed through the media pipeline.
6. Safe stock ingestion (50 units per SKU) strictly via services.inventory.apply_movement (RECEIPT).

IDEMPOTENT: Safe to run repeatedly without creating duplicates or duplicating stock ledgers.
"""
from __future__ import annotations

import functools
import io
import logging
from decimal import Decimal
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.models.catalog import Category, Product, ProductImage, ProductStatus, Sku
from app.models.commerce import BranchCommerceSettings
from app.models.inventory import InventoryBalance, InventoryMovement, MovementType
from app.models.location import Location, LocationType, Region
from app.models.org import Organization, User
from app.services import media
from app.services.inventory import MovementRequest, apply_movement

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("seed_sample_catalog")


# --- Palette and Image Helpers ---------------------------------------------------------------------------------------

CATEGORY_THEMES = {
    "groceries-staples": {"bg": (232, 245, 233), "accent": (46, 125, 50), "badge_bg": (200, 230, 201)},
    "snacks-beverages": {"bg": (255, 243, 224), "accent": (230, 81, 0), "badge_bg": (255, 224, 178)},
    "dairy-breakfast": {"bg": (225, 245, 254), "accent": (2, 119, 189), "badge_bg": (179, 229, 252)},
    "personal-care": {"bg": (243, 229, 245), "accent": (123, 31, 162), "badge_bg": (225, 190, 231)},
    "home-essentials": {"bg": (224, 242, 241), "accent": (0, 121, 107), "badge_bg": (178, 223, 219)},
}


@functools.lru_cache(maxsize=64)
def _create_placeholder_image(
    title: str,
    category_slug: str,
    subtitle: str = "DealsMart Demonstration Catalog",
    badge: str = "DEMO PRODUCT",
) -> bytes:
    """Generate a clean, high-resolution 600x600 demonstration image with Pillow."""
    theme = CATEGORY_THEMES.get(category_slug, {"bg": (245, 245, 245), "accent": (66, 66, 66), "badge_bg": (224, 224, 224)})
    img = Image.new("RGB", (600, 600), color=theme["bg"])
    draw = ImageDraw.Draw(img)

    # Outer decorative card border
    draw.rectangle([(20, 20), (580, 580)], outline=theme["accent"], width=3)
    draw.rectangle([(30, 30), (570, 570)], outline=(255, 255, 255), width=2)

    # Top brand banner
    draw.rectangle([(40, 45), (560, 95)], fill=theme["badge_bg"])
    draw.text((300, 70), "DEALSMART DEMO STORE", fill=theme["accent"], anchor="mm")

    # Center demo graphic placeholder
    draw.ellipse([(210, 140), (390, 320)], fill=(255, 255, 255), outline=theme["accent"], width=2)
    draw.text((300, 220), badge, fill=theme["accent"], anchor="mm")
    draw.text((300, 250), "SAMPLE ITEM", fill=(120, 120, 120), anchor="mm")

    # Product Title (wrapped if long)
    words = title.split()
    line1 = " ".join(words[:4])
    line2 = " ".join(words[4:]) if len(words) > 4 else ""
    draw.text((300, 370), line1, fill=(33, 33, 33), anchor="mm")
    if line2:
        draw.text((300, 405), line2, fill=(33, 33, 33), anchor="mm")

    # Subtitle / Category
    draw.text((300, 455), subtitle, fill=(100, 100, 100), anchor="mm")

    # Bottom notice
    draw.rectangle([(40, 505), (560, 555)], fill=(255, 255, 255))
    draw.text((300, 530), "VERIFIED LOCAL DEMO DATA • NOT FOR RESALE", fill=(130, 130, 130), anchor="mm")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# --- Catalog Definitions ---------------------------------------------------------------------------------------------

PARENT_CATEGORIES = [
    {"name": "Groceries & Staples", "slug": "groceries-staples", "sort_order": 10},
    {"name": "Snacks & Beverages", "slug": "snacks-beverages", "sort_order": 20},
    {"name": "Dairy & Breakfast", "slug": "dairy-breakfast", "sort_order": 30},
    {"name": "Personal Care", "slug": "personal-care", "sort_order": 40},
    {"name": "Home Essentials", "slug": "home-essentials", "sort_order": 50},
]

SUBCATEGORIES = [
    # Groceries & Staples
    {"parent_slug": "groceries-staples", "name": "Atta, Flours & Sooji", "slug": "atta-flours-sooji", "sort_order": 1},
    {"parent_slug": "groceries-staples", "name": "Rice & Rice Products", "slug": "rice-rice-products", "sort_order": 2},
    {"parent_slug": "groceries-staples", "name": "Dals & Pulses", "slug": "dals-pulses", "sort_order": 3},
    {"parent_slug": "groceries-staples", "name": "Edible Oils & Ghee", "slug": "edible-oils-ghee", "sort_order": 4},
    # Snacks & Beverages
    {"parent_slug": "snacks-beverages", "name": "Tea & Coffee", "slug": "tea-coffee", "sort_order": 1},
    {"parent_slug": "snacks-beverages", "name": "Fruit Juices & Drinks", "slug": "fruit-juices-drinks", "sort_order": 2},
    {"parent_slug": "snacks-beverages", "name": "Biscuits & Cookies", "slug": "biscuits-cookies", "sort_order": 3},
    {"parent_slug": "snacks-beverages", "name": "Chips & Savory Snacks", "slug": "chips-savory-snacks", "sort_order": 4},
    # Dairy & Breakfast
    {"parent_slug": "dairy-breakfast", "name": "Milk & Curd", "slug": "milk-curd", "sort_order": 1},
    {"parent_slug": "dairy-breakfast", "name": "Butter & Cheese", "slug": "butter-cheese", "sort_order": 2},
    {"parent_slug": "dairy-breakfast", "name": "Oats & Cereals", "slug": "oats-cereals", "sort_order": 3},
    # Personal Care
    {"parent_slug": "personal-care", "name": "Soaps & Body Wash", "slug": "soaps-body-wash", "sort_order": 1},
    {"parent_slug": "personal-care", "name": "Hair Care", "slug": "hair-care", "sort_order": 2},
    {"parent_slug": "personal-care", "name": "Oral Care", "slug": "oral-care", "sort_order": 3},
    # Home Essentials
    {"parent_slug": "home-essentials", "name": "Detergents & Laundry", "slug": "detergents-laundry", "sort_order": 1},
    {"parent_slug": "home-essentials", "name": "Dishwashing Supplies", "slug": "dishwashing-supplies", "sort_order": 2},
    {"parent_slug": "home-essentials", "name": "Surface Cleaners", "slug": "surface-cleaners", "sort_order": 3},
]

DEMO_PRODUCTS = [
    # -----------------------------------------------------------------------------------------------------------------
    # Category 1: Groceries & Staples (5 Products)
    # -----------------------------------------------------------------------------------------------------------------
    {
        "name": "Demo Farm Sharbati Whole Wheat Atta",
        "slug": "demo-farm-sharbati-whole-wheat-atta",
        "subcategory_slug": "atta-flours-sooji",
        "parent_slug": "groceries-staples",
        "description": "Stone-ground whole wheat flour milled from MP Sharbati grains. Ideal for soft, fluffy rotis and chapatis.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-WHEAT-5KG", "barcode": "DEMO890100000001", "price": Decimal("245.00"), "weight_kg": Decimal("5.0"), "attributes": {"pack_size": "5 kg"}},
            {"code": "DEMO-WHEAT-10KG", "barcode": "DEMO890100000002", "price": Decimal("470.00"), "weight_kg": Decimal("10.0"), "attributes": {"pack_size": "10 kg"}},
        ],
    },
    {
        "name": "Demo Select Premium Basmati Rice",
        "slug": "demo-select-premium-basmati-rice",
        "subcategory_slug": "rice-rice-products",
        "parent_slug": "groceries-staples",
        "description": "Aged long-grain royal basmati rice with delicate aroma and fluffy texture for biryanis and pulao.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-RICE-1KG", "barcode": "DEMO890100000003", "price": Decimal("135.00"), "weight_kg": Decimal("1.0"), "attributes": {"pack_size": "1 kg"}},
            {"code": "DEMO-RICE-5KG", "barcode": "DEMO890100000004", "price": Decimal("620.00"), "weight_kg": Decimal("5.0"), "attributes": {"pack_size": "5 kg"}},
        ],
    },
    {
        "name": "Demo Organic Unpolished Toor Dal",
        "slug": "demo-organic-unpolished-toor-dal",
        "subcategory_slug": "dals-pulses",
        "parent_slug": "groceries-staples",
        "description": "High-protein unpolished pigeon pea lentils without artificial color or polish for nutritious daily dal.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-TOORDAL-500G", "barcode": "DEMO890100000005", "price": Decimal("85.00"), "weight_kg": Decimal("0.5"), "attributes": {"pack_size": "500 g"}},
            {"code": "DEMO-TOORDAL-1KG", "barcode": "DEMO890100000006", "price": Decimal("165.00"), "weight_kg": Decimal("1.0"), "attributes": {"pack_size": "1 kg"}},
        ],
    },
    {
        "name": "Demo Harvest Cold Pressed Mustard Oil",
        "slug": "demo-harvest-cold-pressed-mustard-oil",
        "subcategory_slug": "edible-oils-ghee",
        "parent_slug": "groceries-staples",
        "description": "Traditional kachi ghani mustard oil with strong pungency and high smoke point for authentic Indian cooking.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-MUSTARDOIL-1L", "barcode": "DEMO890100000007", "price": Decimal("175.00"), "weight_kg": Decimal("0.91"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    {
        "name": "Demo Dairy Traditional Pure Cow Ghee",
        "slug": "demo-dairy-traditional-pure-cow-ghee",
        "subcategory_slug": "edible-oils-ghee",
        "parent_slug": "groceries-staples",
        "description": "Slow-cooked golden cow ghee with rich granular texture and aromatic flavor for traditional sweets and cooking.",
        "tax_rate_pct": Decimal("12.00"),
        "skus": [
            {"code": "DEMO-GHEE-500ML", "barcode": "DEMO890100000008", "price": Decimal("340.00"), "weight_kg": Decimal("0.45"), "attributes": {"pack_size": "500 ml"}},
            {"code": "DEMO-GHEE-1L", "barcode": "DEMO890100000009", "price": Decimal("660.00"), "weight_kg": Decimal("0.90"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    # -----------------------------------------------------------------------------------------------------------------
    # Category 2: Snacks & Beverages (5 Products)
    # -----------------------------------------------------------------------------------------------------------------
    {
        "name": "Demo Roast Premium Assam CTC Tea",
        "slug": "demo-roast-premium-assam-ctc-tea",
        "subcategory_slug": "tea-coffee",
        "parent_slug": "snacks-beverages",
        "description": "Strong, malty Assam black CTC tea granules crafted for the perfect morning chai with milk.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-TEA-250G", "barcode": "DEMO890100000010", "price": Decimal("120.00"), "weight_kg": Decimal("0.25"), "attributes": {"pack_size": "250 g"}},
            {"code": "DEMO-TEA-500G", "barcode": "DEMO890100000011", "price": Decimal("225.00"), "weight_kg": Decimal("0.50"), "attributes": {"pack_size": "500 g"}},
        ],
    },
    {
        "name": "Demo Mountain Estate Arabica Ground Coffee",
        "slug": "demo-mountain-estate-arabica-ground-coffee",
        "subcategory_slug": "tea-coffee",
        "parent_slug": "snacks-beverages",
        "description": "Medium-dark roasted 100% Arabica filter coffee grounds sourced from high-altitude Coorg estates.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-COFFEE-200G", "barcode": "DEMO890100000012", "price": Decimal("280.00"), "weight_kg": Decimal("0.20"), "attributes": {"pack_size": "200 g"}},
        ],
    },
    {
        "name": "Demo Orchards Pure Valencia Orange Juice",
        "slug": "demo-orchards-pure-valencia-orange-juice",
        "subcategory_slug": "fruit-juices-drinks",
        "parent_slug": "snacks-beverages",
        "description": "Refreshing Valencia orange juice with real fruit pulp, enriched with Vitamin C and zero added sugars.",
        "tax_rate_pct": Decimal("12.00"),
        "skus": [
            {"code": "DEMO-JUICE-ORANGE-1L", "barcode": "DEMO890100000013", "price": Decimal("110.00"), "weight_kg": Decimal("1.05"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    {
        "name": "Demo Bakery Crunchy Choco Chip Cookies",
        "slug": "demo-bakery-crunchy-choco-chip-cookies",
        "subcategory_slug": "biscuits-cookies",
        "parent_slug": "snacks-beverages",
        "description": "Oven-baked crunchy butter cookies loaded with rich chocolate chips. An all-time favorite snack.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-COOKIE-150G", "barcode": "DEMO890100000014", "price": Decimal("45.00"), "weight_kg": Decimal("0.15"), "attributes": {"pack_size": "150 g"}},
            {"code": "DEMO-COOKIE-300G", "barcode": "DEMO890100000015", "price": Decimal("85.00"), "weight_kg": Decimal("0.30"), "attributes": {"pack_size": "300 g"}},
        ],
    },
    {
        "name": "Demo Crisp Tangy Tomato Potato Chips",
        "slug": "demo-crisp-tangy-tomato-potato-chips",
        "subcategory_slug": "chips-savory-snacks",
        "parent_slug": "snacks-beverages",
        "description": "Crispy golden potato wafers seasoned with tangy sun-ripened tomato spices and herbs.",
        "tax_rate_pct": Decimal("12.00"),
        "skus": [
            {"code": "DEMO-CHIPS-TOMATO-80G", "barcode": "DEMO890100000016", "price": Decimal("30.00"), "weight_kg": Decimal("0.08"), "attributes": {"pack_size": "80 g"}},
        ],
    },
    # -----------------------------------------------------------------------------------------------------------------
    # Category 3: Dairy & Breakfast (5 Products)
    # -----------------------------------------------------------------------------------------------------------------
    {
        "name": "Demo Farm Fresh Pasteurized Toned Milk",
        "slug": "demo-farm-fresh-pasteurized-toned-milk",
        "subcategory_slug": "milk-curd",
        "parent_slug": "dairy-breakfast",
        "description": "Homogenized and pasteurized toned cow milk rich in calcium and vitamin D, perfect for tea, coffee and cereal.",
        "tax_rate_pct": Decimal("0.00"),
        "skus": [
            {"code": "DEMO-MILK-500ML", "barcode": "DEMO890100000017", "price": Decimal("28.00"), "weight_kg": Decimal("0.50"), "attributes": {"pack_size": "500 ml"}},
            {"code": "DEMO-MILK-1L", "barcode": "DEMO890100000018", "price": Decimal("54.00"), "weight_kg": Decimal("1.00"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    {
        "name": "Demo Creamery Thick Natural Greek Curd",
        "slug": "demo-creamery-thick-natural-greek-curd",
        "subcategory_slug": "milk-curd",
        "parent_slug": "dairy-breakfast",
        "description": "Creamy, naturally set probiotic dahi with thick texture and no added preservatives or gelatin.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-CURD-400G", "barcode": "DEMO890100000019", "price": Decimal("45.00"), "weight_kg": Decimal("0.40"), "attributes": {"pack_size": "400 g"}},
        ],
    },
    {
        "name": "Demo Dairy Salted Cream Butter",
        "slug": "demo-dairy-salted-cream-butter",
        "subcategory_slug": "butter-cheese",
        "parent_slug": "dairy-breakfast",
        "description": "Smooth, spreadable table butter churned from pure pasteurized fresh cream with a pinch of salt.",
        "tax_rate_pct": Decimal("12.00"),
        "skus": [
            {"code": "DEMO-BUTTER-100G", "barcode": "DEMO890100000020", "price": Decimal("58.00"), "weight_kg": Decimal("0.10"), "attributes": {"pack_size": "100 g"}},
            {"code": "DEMO-BUTTER-500G", "barcode": "DEMO890100000021", "price": Decimal("275.00"), "weight_kg": Decimal("0.50"), "attributes": {"pack_size": "500 g"}},
        ],
    },
    {
        "name": "Demo Dairy Processed Cheese Slices",
        "slug": "demo-dairy-processed-cheese-slices",
        "subcategory_slug": "butter-cheese",
        "parent_slug": "dairy-breakfast",
        "description": "Individually wrapped creamy cheddar-blend cheese slices that melt evenly on toasts and burgers.",
        "tax_rate_pct": Decimal("12.00"),
        "skus": [
            {"code": "DEMO-CHEESE-200G", "barcode": "DEMO890100000022", "price": Decimal("140.00"), "weight_kg": Decimal("0.20"), "attributes": {"pack_size": "200 g (10 slices)"}},
        ],
    },
    {
        "name": "Demo Grain Rolled Whole Oats",
        "slug": "demo-grain-rolled-whole-oats",
        "subcategory_slug": "oats-cereals",
        "parent_slug": "dairy-breakfast",
        "description": "100% whole grain jumbo rolled oats packed with dietary soluble fiber for a heart-healthy breakfast porridge.",
        "tax_rate_pct": Decimal("5.00"),
        "skus": [
            {"code": "DEMO-OATS-500G", "barcode": "DEMO890100000023", "price": Decimal("95.00"), "weight_kg": Decimal("0.50"), "attributes": {"pack_size": "500 g"}},
            {"code": "DEMO-OATS-1KG", "barcode": "DEMO890100000024", "price": Decimal("180.00"), "weight_kg": Decimal("1.00"), "attributes": {"pack_size": "1 kg"}},
        ],
    },
    # -----------------------------------------------------------------------------------------------------------------
    # Category 4: Personal Care (5 Products)
    # -----------------------------------------------------------------------------------------------------------------
    {
        "name": "Demo Care Nourishing Glycerin Bathing Bar",
        "slug": "demo-care-nourishing-glycerin-bathing-bar",
        "subcategory_slug": "soaps-body-wash",
        "parent_slug": "personal-care",
        "description": "Gentle, non-drying glycerin soap enriched with natural almond oil and vitamin E for smooth skin.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-SOAP-75G", "barcode": "DEMO890100000025", "price": Decimal("35.00"), "weight_kg": Decimal("0.075"), "attributes": {"pack_size": "75 g"}},
            {"code": "DEMO-SOAP-3PACK", "barcode": "DEMO890100000026", "price": Decimal("95.00"), "weight_kg": Decimal("0.225"), "attributes": {"pack_size": "3 x 75 g"}},
        ],
    },
    {
        "name": "Demo Botanics Deep Hydration Body Wash",
        "slug": "demo-botanics-deep-hydration-body-wash",
        "subcategory_slug": "soaps-body-wash",
        "parent_slug": "personal-care",
        "description": "Sulfate-free hydrating shower gel with aloe vera extract and refreshing sea minerals.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-BODYWASH-250ML", "barcode": "DEMO890100000027", "price": Decimal("199.00"), "weight_kg": Decimal("0.28"), "attributes": {"pack_size": "250 ml"}},
        ],
    },
    {
        "name": "Demo Herbal Anti-Dandruff Shampoo",
        "slug": "demo-herbal-anti-dandruff-shampoo",
        "subcategory_slug": "hair-care",
        "parent_slug": "personal-care",
        "description": "Purifying shampoo powered by tea tree oil and neem extract to eliminate dandruff and soothe dry scalp.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-SHAMPOO-180ML", "barcode": "DEMO890100000028", "price": Decimal("145.00"), "weight_kg": Decimal("0.20"), "attributes": {"pack_size": "180 ml"}},
            {"code": "DEMO-SHAMPOO-340ML", "barcode": "DEMO890100000029", "price": Decimal("265.00"), "weight_kg": Decimal("0.38"), "attributes": {"pack_size": "340 ml"}},
        ],
    },
    {
        "name": "Demo Botanics Moroccan Argan Hair Conditioner",
        "slug": "demo-botanics-moroccan-argan-hair-conditioner",
        "subcategory_slug": "hair-care",
        "parent_slug": "personal-care",
        "description": "Intense restorative hair conditioner formulated with cold-pressed argan oil for silky, frizz-free locks.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-COND-180ML", "barcode": "DEMO890100000030", "price": Decimal("185.00"), "weight_kg": Decimal("0.20"), "attributes": {"pack_size": "180 ml"}},
        ],
    },
    {
        "name": "Demo Smile Complete Herbal Toothpaste",
        "slug": "demo-smile-complete-herbal-toothpaste",
        "subcategory_slug": "oral-care",
        "parent_slug": "personal-care",
        "description": "All-in-one dental protection with clove oil, mint and fluoride for fresh breath and strong enamel.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-PASTE-100G", "barcode": "DEMO890100000031", "price": Decimal("55.00"), "weight_kg": Decimal("0.12"), "attributes": {"pack_size": "100 g"}},
            {"code": "DEMO-PASTE-200G", "barcode": "DEMO890100000032", "price": Decimal("99.00"), "weight_kg": Decimal("0.24"), "attributes": {"pack_size": "200 g"}},
        ],
    },
    # -----------------------------------------------------------------------------------------------------------------
    # Category 5: Home Essentials (5 Products)
    # -----------------------------------------------------------------------------------------------------------------
    {
        "name": "Demo Clean Active Enzyme Detergent Powder",
        "slug": "demo-clean-active-enzyme-detergent-powder",
        "subcategory_slug": "detergents-laundry",
        "parent_slug": "home-essentials",
        "description": "Advanced stain-lifting enzyme laundry powder formulated for top-load and front-load washing machines.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-DETERGENT-1KG", "barcode": "DEMO890100000033", "price": Decimal("115.00"), "weight_kg": Decimal("1.00"), "attributes": {"pack_size": "1 kg"}},
            {"code": "DEMO-DETERGENT-3KG", "barcode": "DEMO890100000034", "price": Decimal("310.00"), "weight_kg": Decimal("3.00"), "attributes": {"pack_size": "3 kg"}},
        ],
    },
    {
        "name": "Demo Clean Concentrated Liquid Fabric Softener",
        "slug": "demo-clean-concentrated-liquid-fabric-softener",
        "subcategory_slug": "detergents-laundry",
        "parent_slug": "home-essentials",
        "description": "Floral fragrance after-wash fabric conditioner providing static reduction and lasting morning freshness.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-SOFTENER-1L", "barcode": "DEMO890100000035", "price": Decimal("210.00"), "weight_kg": Decimal("1.05"), "attributes": {"pack_size": "1 L"}},
        ],
    },
    {
        "name": "Demo Sparkle Lemon Dishwash Gel",
        "slug": "demo-sparkle-lemon-dishwash-gel",
        "subcategory_slug": "dishwashing-supplies",
        "parent_slug": "home-essentials",
        "description": "Tough grease-cutting dishwashing liquid infused with real lemon juice. Gentle on hands, spotless on utensils.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-DISHWASH-250ML", "barcode": "DEMO890100000036", "price": Decimal("55.00"), "weight_kg": Decimal("0.28"), "attributes": {"pack_size": "250 ml"}},
            {"code": "DEMO-DISHWASH-750ML", "barcode": "DEMO890100000037", "price": Decimal("145.00"), "weight_kg": Decimal("0.82"), "attributes": {"pack_size": "750 ml"}},
        ],
    },
    {
        "name": "Demo Shield Pine Disinfectant Floor Cleaner",
        "slug": "demo-shield-pine-disinfectant-floor-cleaner",
        "subcategory_slug": "surface-cleaners",
        "parent_slug": "home-essentials",
        "description": "Hospital-grade pine antibacterial surface cleaner kills 99.9% germs and repels insects on marble and tiles.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-FLOORCLEAN-1L", "barcode": "DEMO890100000038", "price": Decimal("125.00"), "weight_kg": Decimal("1.05"), "attributes": {"pack_size": "1 L"}},
            {"code": "DEMO-FLOORCLEAN-2L", "barcode": "DEMO890100000039", "price": Decimal("230.00"), "weight_kg": Decimal("2.10"), "attributes": {"pack_size": "2 L"}},
        ],
    },
    {
        "name": "Demo Pure Multi-Surface Kitchen Spray",
        "slug": "demo-pure-multi-surface-kitchen-spray",
        "subcategory_slug": "surface-cleaners",
        "parent_slug": "home-essentials",
        "description": "Fast-action degreaser spray for kitchen countertops, stovetops, chimneys and ceramic backsplashes.",
        "tax_rate_pct": Decimal("18.00"),
        "skus": [
            {"code": "DEMO-KITCHENSPRAY-500ML", "barcode": "DEMO890100000040", "price": Decimal("160.00"), "weight_kg": Decimal("0.55"), "attributes": {"pack_size": "500 ml"}},
        ],
    },
]


# --- Seeding Engine --------------------------------------------------------------------------------------------------

def seed_demo_catalog(db: Session, stock_units: int = 50) -> dict[str, Any]:
    """Execute idempotent seed for demo store, categories, products, images, and inventory ledger."""
    # 1. Organization & Admin Actor
    org = db.scalar(select(Organization).where(Organization.code == "DM"))
    if org is None:
        raise RuntimeError("Organization 'DM' not found. Run bootstrap_super_admin first.")

    admin_user = db.scalar(select(User).where(User.org_id == org.id).order_by(User.id))
    if admin_user is None:
        raise RuntimeError("No active admin user found for org 'DM'.")

    logger.info(f"Using Organization: {org.name} (id={org.id}), Actor: {admin_user.email} (id={admin_user.id})")

    # 2. Region & Store Location
    region_code = "DEMO-REG-BLR"
    region = db.scalar(select(Region).where(Region.org_id == org.id, Region.code == region_code))
    if region is None:
        region = Region(
            org_id=org.id,
            code=region_code,
            name="Bengaluru Urban",
            country="IN",
            state="KA",
            is_active=True,
        )
        db.add(region)
        db.flush()
        logger.info(f"Created demo Region: {region.name} (id={region.id})")
    else:
        logger.info(f"Existing demo Region found: {region.name} (id={region.id})")

    branch_code = "DEMO-BR-BLR-01"
    branch = db.scalar(select(Location).where(Location.org_id == org.id, Location.code == branch_code))
    if branch is None:
        branch = Location(
            org_id=org.id,
            region_id=region.id,
            type=LocationType.BRANCH,
            code=branch_code,
            name="DealsMart Demo Store - Indiranagar",
            city="Bengaluru",
            address="100 Feet Road, Indiranagar, Bengaluru, Karnataka 560038",
            latitude=Decimal("12.971600"),
            longitude=Decimal("77.641200"),
            alert_threshold_pct=80,
            critical_threshold_pct=90,
            alert_hysteresis_pct=Decimal("2"),
            is_active=True,
        )
        db.add(branch)
        db.flush()
        logger.info(f"Created demo Branch: {branch.name} (id={branch.id})")
    else:
        branch.is_active = True
        logger.info(f"Existing demo Branch found: {branch.name} (id={branch.id})")

    # Branch Commerce Settings
    commerce_settings = db.scalar(select(BranchCommerceSettings).where(BranchCommerceSettings.location_id == branch.id))
    if commerce_settings is None:
        commerce_settings = BranchCommerceSettings(
            org_id=org.id,
            location_id=branch.id,
            online_orders_enabled=True,
            pickup_enabled=True,
            delivery_enabled=True,
            delivery_fee=Decimal("25.00"),
            serviceable_postal_codes=["560038", "560008", "560001", "560075"],
            min_order_value=Decimal("99.00"),
            prices_include_tax=True,
            currency="INR",
            online_payments_enabled=True,
            updated_by=admin_user.id,
        )
        db.add(commerce_settings)
        db.flush()
        logger.info("Configured branch commerce settings (online orders, pickup & delivery enabled).")
    else:
        commerce_settings.online_orders_enabled = True
        commerce_settings.pickup_enabled = True
        commerce_settings.delivery_enabled = True
        commerce_settings.prices_include_tax = True
        commerce_settings.currency = "INR"
        db.flush()
        logger.info("Updated existing branch commerce settings to active online state.")

    # 3. Categories & Subcategories
    category_map: dict[str, Category] = {}

    for cat_data in PARENT_CATEGORIES:
        cat = db.scalar(select(Category).where(Category.org_id == org.id, Category.slug == cat_data["slug"]))
        if cat is None:
            cat = Category(
                org_id=org.id,
                parent_id=None,
                name=cat_data["name"],
                slug=cat_data["slug"],
                sort_order=cat_data["sort_order"],
                is_active=True,
            )
            db.add(cat)
            db.flush()
            logger.info(f"Created parent category: {cat.name} (id={cat.id})")
        else:
            cat.is_active = True
            cat.sort_order = cat_data["sort_order"]
            db.flush()

        # Generate category banner/icon image if missing
        if not cat.image_key:
            raw_png = _create_placeholder_image(cat.name, cat.slug, subtitle="Category Showcase", badge="CATEGORY")
            proc = media.process_image(raw_png)
            key = media.new_key(org.id, "categories")
            media.media_storage().put(key, proc.main, "image/webp")
            cat.image_key = key
            db.flush()

        category_map[cat.slug] = cat

    for sub_data in SUBCATEGORIES:
        parent = category_map[sub_data["parent_slug"]]
        sub = db.scalar(select(Category).where(Category.org_id == org.id, Category.slug == sub_data["slug"]))
        if sub is None:
            sub = Category(
                org_id=org.id,
                parent_id=parent.id,
                name=sub_data["name"],
                slug=sub_data["slug"],
                sort_order=sub_data["sort_order"],
                is_active=True,
            )
            db.add(sub)
            db.flush()
            logger.info(f"Created subcategory: {sub.name} (parent={parent.name})")
        else:
            sub.is_active = True
            sub.parent_id = parent.id
            sub.sort_order = sub_data["sort_order"]
            db.flush()
        category_map[sub.slug] = sub

    # 4. Products, SKUs, and Images
    products_created = 0
    skus_created = 0
    images_created = 0
    all_seeded_skus: list[Sku] = []

    for p_data in DEMO_PRODUCTS:
        subcategory = category_map[p_data["subcategory_slug"]]
        prod = db.scalar(select(Product).where(Product.org_id == org.id, Product.name == p_data["name"]))
        if prod is None:
            prod = Product(
                org_id=org.id,
                category_id=subcategory.id,
                name=p_data["name"],
                description=p_data["description"],
                tax_rate_pct=p_data["tax_rate_pct"],
                status=ProductStatus.ACTIVE,
                is_visible=True,
            )
            db.add(prod)
            db.flush()
            products_created += 1
            logger.info(f"Created product: {prod.name} (id={prod.id})")
        else:
            prod.category_id = subcategory.id
            prod.status = ProductStatus.ACTIVE
            prod.is_visible = True
            prod.tax_rate_pct = p_data["tax_rate_pct"]
            db.flush()

        # SKUs
        for sku_data in p_data["skus"]:
            sku = db.scalar(select(Sku).where(Sku.org_id == org.id, Sku.code == sku_data["code"]))
            if sku is None:
                sku = Sku(
                    org_id=org.id,
                    product_id=prod.id,
                    code=sku_data["code"],
                    barcode=sku_data["barcode"],
                    price=sku_data["price"],
                    weight_kg=sku_data.get("weight_kg"),
                    attributes=sku_data.get("attributes", {}),
                    is_active=True,
                )
                db.add(sku)
                db.flush()
                skus_created += 1
            else:
                sku.price = sku_data["price"]
                sku.barcode = sku_data["barcode"]
                sku.attributes = sku_data.get("attributes", {})
                sku.is_active = True
                db.flush()
            all_seeded_skus.append(sku)

        # Primary Demonstration Image
        existing_img = db.scalar(select(ProductImage).where(ProductImage.product_id == prod.id, ProductImage.is_primary))
        if existing_img is None:
            raw_png = _create_placeholder_image(
                title=prod.name,
                category_slug=p_data["parent_slug"],
                subtitle=f"{subcategory.name} • DealsMart Demo Catalog",
                badge="DEMO PRODUCT",
            )
            proc = media.process_image(raw_png)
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
                alt_text=f"Demonstration image for {prod.name}",
                sort_order=0,
                is_primary=True,
                created_by=admin_user.id,
            )
            db.add(img_record)
            db.flush()
            images_created += 1

    # 5. Inventory Ledgers via apply_movement (RECEIPT)
    movements_applied = 0
    movements_replayed = 0

    for sku in all_seeded_skus:
        idempotency_key = f"demo-stock-seed-{branch.id}-{sku.code}"
        req = MovementRequest(
            location_id=branch.id,
            sku_id=sku.id,
            type=MovementType.RECEIPT,
            on_hand_delta=stock_units,
            reference_type="demo_seed",
            reference_id=f"seed-{sku.code}",
            reason="Demo catalog initial stock receipt",
        )
        # Check if already applied before calling
        existing_m = db.scalar(
            select(InventoryMovement).where(
                InventoryMovement.org_id == org.id,
                InventoryMovement.idempotency_key == idempotency_key,
            )
        )
        if existing_m is not None:
            movements_replayed += 1
        else:
            apply_movement(db, actor=admin_user, req=req, idempotency_key=idempotency_key)
            movements_applied += 1

    db.commit()

    # 6. Verification and Summary
    total_categories = db.scalar(select(func.count(Category.id)).where(Category.org_id == org.id))
    total_products = db.scalar(select(func.count(Product.id)).where(Product.org_id == org.id))
    total_skus = db.scalar(select(func.count(Sku.id)).where(Sku.org_id == org.id))
    total_images = db.scalar(select(func.count(ProductImage.id)).where(ProductImage.org_id == org.id))
    total_movements = db.scalar(select(func.count(InventoryMovement.id)).where(InventoryMovement.org_id == org.id))
    total_balances = db.scalar(select(func.count(InventoryBalance.id)).where(InventoryBalance.org_id == org.id))

    summary = {
        "org_code": org.code,
        "region_id": region.id,
        "branch_id": branch.id,
        "branch_code": branch.code,
        "branch_name": branch.name,
        "total_categories": total_categories,
        "total_products": total_products,
        "total_skus": total_skus,
        "total_images": total_images,
        "total_movements": total_movements,
        "total_balances": total_balances,
        "movements_applied_this_run": movements_applied,
        "movements_replayed_this_run": movements_replayed,
    }
    logger.info("Seed execution complete: %s", summary)
    return summary


def main() -> None:
    with SessionLocal() as db:
        res = seed_demo_catalog(db, stock_units=50)
        print("\n" + "=" * 60)
        print("DEMO CATALOG SEED RESULT")
        print("=" * 60)
        for k, v in res.items():
            print(f"  {k:30}: {v}")
        print("=" * 60 + "\n")


if __name__ == "__main__":
    main()
