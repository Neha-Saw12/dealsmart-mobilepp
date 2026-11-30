"""DealsMart: Seed Fashion, Beauty, Electronics, Footwear & Lifestyle Catalog.

Idempotently adds:
1. Root parent categories: Fashion, Beauty, Electronics, Lifestyle, Footwear
2. Subcategories with correct slugs matching customer app definitions
3. Realistic e-commerce products with descriptions, tax rates, and SKUs
4. High-resolution commercial product photography downloaded from the web & processed through the DealsMart media pipeline (with fallback rendering)
5. Stock inventory receipts (50 units per SKU) for branch DEMO-BR-BLR-01 so products are available and sellable
"""
from __future__ import annotations

import io
import logging
import os
import subprocess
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
logger = logging.getLogger("seed_fashion_beauty_electronics_footwear")


# --- Category Definitions --------------------------------------------------------------------------------------------

NEW_PARENT_CATEGORIES = [
    {"name": "Fashion", "slug": "fashion", "sort_order": 60},
    {"name": "Beauty", "slug": "beauty", "sort_order": 70},
    {"name": "Electronics", "slug": "electronics", "sort_order": 80},
    {"name": "Wellness & Lifestyle", "slug": "wellness_lifestyle", "sort_order": 90},
    {"name": "Footwear", "slug": "footwear", "sort_order": 100},
]

NEW_SUBCATEGORIES = [
    # Fashion
    {"parent_slug": "fashion", "name": "Women's Wear", "slug": "womens-wear", "sort_order": 1},
    {"parent_slug": "fashion", "name": "Men's Wear", "slug": "mens-wear", "sort_order": 2},
    {"parent_slug": "fashion", "name": "Footwear & Shoes", "slug": "footwear-shoes", "sort_order": 3},
    {"parent_slug": "fashion", "name": "Bags & Accessories", "slug": "bags-accessories", "sort_order": 4},

    # Beauty
    {"parent_slug": "beauty", "name": "Perfumes & Deos", "slug": "perfumes-fragrances", "sort_order": 1},
    {"parent_slug": "beauty", "name": "Makeup & Cosmetics", "slug": "makeup-cosmetics", "sort_order": 2},
    {"parent_slug": "beauty", "name": "Skincare & Glow", "slug": "skincare-glow", "sort_order": 3},

    # Electronics
    {"parent_slug": "electronics", "name": "Headphones & Audio", "slug": "headphones-audio", "sort_order": 1},
    {"parent_slug": "electronics", "name": "Smartwatches & Wearables", "slug": "smartwatches-wearables", "sort_order": 2},
    {"parent_slug": "electronics", "name": "Mobile Accessories", "slug": "mobile-accessories", "sort_order": 3},

    # Wellness & Lifestyle
    {"parent_slug": "wellness_lifestyle", "name": "Wellness & Yoga", "slug": "wellness_yoga", "sort_order": 1},
    {"parent_slug": "wellness_lifestyle", "name": "Travel & Outdoor", "slug": "travel_outdoor", "sort_order": 2},
    {"parent_slug": "wellness_lifestyle", "name": "Eco-Friendly & Reusable", "slug": "eco_reusable", "sort_order": 3},
    {"parent_slug": "wellness_lifestyle", "name": "Everyday Lifestyle", "slug": "everyday_lifestyle", "sort_order": 4},

    # Footwear
    {"parent_slug": "footwear", "name": "Sneakers & Casuals", "slug": "sneakers-casuals", "sort_order": 1},
    {"parent_slug": "footwear", "name": "Formal & Dress Shoes", "slug": "formal-shoes", "sort_order": 2},
    {"parent_slug": "footwear", "name": "Sports & Running", "slug": "sports-running", "sort_order": 3},
    {"parent_slug": "footwear", "name": "Sandals & Slippers", "slug": "sandals-slippers", "sort_order": 4},
]


# --- Products Definition ---------------------------------------------------------------------------------------------

NEW_PRODUCTS = [
    # =========================================================================
    # 1. Fashion
    # =========================================================================
    {
        "name": "Demo Summer Floral A-Line Midi Dress",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Breezy Floral Chiffon • Flattering A-Line Cut",
        "description": "Elegant floral printed midi dress tailored from lightweight, breathable fabric. Features a delicate V-neckline, flutter sleeves, and adjustable waist tie.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1572804013309-59a88b7e92f1",
        "bg_color": (253, 232, 237),
        "accent_color": (136, 19, 55),
        "badge": "NEW ARRIVAL",
        "skus": [
            {"code": "DEMO-FASH-DRESS-M", "barcode": "DEMO890200000001", "price": Decimal("1499.00"), "weight_kg": Decimal("0.35"), "attributes": {"size": "M", "color": "Floral Pink"}},
            {"code": "DEMO-FASH-DRESS-L", "barcode": "DEMO890200000002", "price": Decimal("1499.00"), "weight_kg": Decimal("0.37"), "attributes": {"size": "L", "color": "Floral Pink"}},
        ],
    },
    {
        "name": "Demo Banarasi Silk Zari Woven Saree",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Pure Art Silk • Intricate Golden Zari Pallu",
        "description": "Handcrafted Banarasi art silk saree in opulent crimson red featuring rich golden zari floral jaal weaves, ornate border, and matching unstitched blouse piece.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/banarasi_saree.jpg",
        "bg_color": (254, 242, 242),
        "accent_color": (185, 28, 28),
        "badge": "BANARASI SILK",
        "skus": [
            {"code": "DEMO-FASH-SAREE-BANARASI", "barcode": "DEMO890200000037", "price": Decimal("2499.00"), "weight_kg": Decimal("0.75"), "attributes": {"color": "Crimson Red & Gold", "fabric": "Art Silk"}},
        ],
    },
    {
        "name": "Demo Kanjivaram Style Soft Silk Saree",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Handloom Weave Accent • Temple Zari Border",
        "description": "Royal emerald green Kanjivaram soft silk saree highlighted with rich magenta pink contrast pallu, traditional peacock motifs, and temple gold zari border.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/kanjivaram_saree.jpg",
        "bg_color": (236, 253, 245),
        "accent_color": (5, 150, 105),
        "badge": "ROYAL KANJI",
        "skus": [
            {"code": "DEMO-FASH-SAREE-KANJI", "barcode": "DEMO890200000038", "price": Decimal("2999.00"), "weight_kg": Decimal("0.80"), "attributes": {"color": "Emerald Green & Magenta", "fabric": "Soft Silk"}},
        ],
    },
    {
        "name": "Demo Georgette Embellished Sequin Party Saree",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Micro-Sequin Embroidery • Featherlight Georgette",
        "description": "Glamorous midnight black cocktail saree tailored in lightweight poly-georgette with intricate tone-on-tone sequin embroidery and scalloped border.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/sequin_party_saree.jpg",
        "bg_color": (243, 244, 246),
        "accent_color": (31, 41, 55),
        "badge": "PARTY WEAR",
        "skus": [
            {"code": "DEMO-FASH-SAREE-SEQUIN", "barcode": "DEMO890200000039", "price": Decimal("1899.00"), "weight_kg": Decimal("0.65"), "attributes": {"color": "Midnight Black", "fabric": "Georgette"}},
        ],
    },
    {
        "name": "Demo Rose Gold Sequin Cocktail Evening Gown",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Floor-Length Silhouette • Rose Gold Micro-Sequins",
        "description": "Head-turning floor-length cocktail gown with shimmering rose gold sequins, sleeveless V-neckline, concealed back zip, and inner stretch lining.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/cocktail_gown.jpg",
        "bg_color": (255, 241, 242),
        "accent_color": (225, 29, 72),
        "badge": "COCKTAIL GOWN",
        "skus": [
            {"code": "DEMO-FASH-GOWN-ROSE-M", "barcode": "DEMO890200000040", "price": Decimal("3499.00"), "weight_kg": Decimal("0.70"), "attributes": {"size": "M", "color": "Rose Gold"}},
            {"code": "DEMO-FASH-GOWN-ROSE-L", "barcode": "DEMO890200000041", "price": Decimal("3499.00"), "weight_kg": Decimal("0.75"), "attributes": {"size": "L", "color": "Rose Gold"}},
        ],
    },
    {
        "name": "Demo Luxe Velvet Sweetheart Slit Midi Dress",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Luxe Stretch Velvet • Sweetheart Neckline & Slit",
        "description": "Sophisticated deep emerald green bodycon midi dress sculpted from plush stretch velvet with corset sweetheart bodice and dramatic thigh-high slit.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/velvet_party_dress.jpg",
        "bg_color": (236, 253, 245),
        "accent_color": (4, 120, 87),
        "badge": "VELVET PARTY",
        "skus": [
            {"code": "DEMO-FASH-DRESS-VELVET-S", "barcode": "DEMO890200000042", "price": Decimal("1799.00"), "weight_kg": Decimal("0.45"), "attributes": {"size": "S", "color": "Emerald Green"}},
            {"code": "DEMO-FASH-DRESS-VELVET-M", "barcode": "DEMO890200000043", "price": Decimal("1799.00"), "weight_kg": Decimal("0.48"), "attributes": {"size": "M", "color": "Emerald Green"}},
        ],
    },
    {
        "name": "Demo Flared Tiered Satin Evening Maxi Dress",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Glossy Liquid Satin • Flowing Tiered Hem",
        "description": "Effortlessly chic wine burgundy evening maxi dress crafted in liquid satin with graceful flutter sleeves, wrap V-neckline, and tiered sweeping hem.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/satin_maxi_dress.jpg",
        "bg_color": (254, 242, 242),
        "accent_color": (159, 18, 57),
        "badge": "SATIN MAXI",
        "skus": [
            {"code": "DEMO-FASH-DRESS-SATIN-M", "barcode": "DEMO890200000044", "price": Decimal("2199.00"), "weight_kg": Decimal("0.50"), "attributes": {"size": "M", "color": "Burgundy Wine"}},
            {"code": "DEMO-FASH-DRESS-SATIN-L", "barcode": "DEMO890200000045", "price": Decimal("2199.00"), "weight_kg": Decimal("0.52"), "attributes": {"size": "L", "color": "Burgundy Wine"}},
        ],
    },
    {
        "name": "Demo Foil Mirror Embroidered Anarkali Kurta Set",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Foil Mirror Embroidery • Matching Organza Dupatta",
        "description": "Grand festive Anarkali suit in ethereal dusty rose georgette, embellished with foil mirror embroidery and golden zari, paired with churidar and embroidered organza dupatta.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/anarkali_suit.jpg",
        "bg_color": (253, 242, 248),
        "accent_color": (190, 24, 93),
        "badge": "ANARKALI SUIT",
        "skus": [
            {"code": "DEMO-FASH-ANARKALI-M", "barcode": "DEMO890200000046", "price": Decimal("2799.00"), "weight_kg": Decimal("0.85"), "attributes": {"size": "M", "color": "Dusty Rose"}},
            {"code": "DEMO-FASH-ANARKALI-L", "barcode": "DEMO890200000047", "price": Decimal("2799.00"), "weight_kg": Decimal("0.90"), "attributes": {"size": "L", "color": "Dusty Rose"}},
        ],
    },
    {
        "name": "Demo Pastel Lavender Floral Ruffle Ready-to-Wear Saree",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Pre-Stitched Ruffled Pleats • With Embellished Belt",
        "description": "Chic modern ruffle saree in pastel lavender chiffon georgette featuring blooming floral prints, tiered pleats, and an ornate pearl-embellished waist belt.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/ruffle_saree.jpg",
        "bg_color": (245, 243, 255),
        "accent_color": (109, 40, 217),
        "badge": "RUFFLE SAREE",
        "skus": [
            {"code": "DEMO-FASH-SAREE-RUFFLE", "barcode": "DEMO890200000048", "price": Decimal("1999.00"), "weight_kg": Decimal("0.60"), "attributes": {"color": "Pastel Lavender", "style": "Ready to Wear"}},
        ],
    },
    {
        "name": "Demo Handcrafted Chanderi Kurta Pant Set with Zari",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Breathable Chanderi Weave • Straight Cut with Trousers",
        "description": "Understated elegance in soft mint green Chanderi cotton silk with delicate golden zari neck yoke and sleeve borders, matched with straight trousers and lightweight dupatta.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/chanderi_kurta_set.jpg",
        "bg_color": (240, 253, 244),
        "accent_color": (22, 101, 52),
        "badge": "CHANDERI SILK",
        "skus": [
            {"code": "DEMO-FASH-KURTA-M", "barcode": "DEMO890200000049", "price": Decimal("1699.00"), "weight_kg": Decimal("0.40"), "attributes": {"size": "M", "color": "Sage Mint"}},
            {"code": "DEMO-FASH-KURTA-L", "barcode": "DEMO890200000050", "price": Decimal("1699.00"), "weight_kg": Decimal("0.42"), "attributes": {"size": "L", "color": "Sage Mint"}},
        ],
    },
    {
        "name": "Demo Heavy Embroidered Navy Velvet Lehenga Choli Set",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "Heavy Dori & Sequin Work • Semi-Stitched Flared Skirt",
        "description": "Show-stopping royal navy blue bridal velvet lehenga choli adorned with heavy golden dori, zari and sequin embroidery, complete with sheer netted embroidered dupatta.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/velvet_lehenga.jpg",
        "bg_color": (238, 242, 255),
        "accent_color": (30, 58, 138),
        "badge": "BRIDAL LEHENGA",
        "skus": [
            {"code": "DEMO-FASH-LEHENGA-NAVY", "barcode": "DEMO890200000051", "price": Decimal("4499.00"), "weight_kg": Decimal("1.80"), "attributes": {"color": "Royal Navy Blue", "type": "Semi-Stitched"}},
        ],
    },
    {
        "name": "Demo Slim Fit Oxford Cotton Shirt",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "100% Combed Cotton • Tailored Button-Down",
        "description": "Premium pinpoint Oxford cotton shirt with crisp button-down collar, curved hemline, and breathable weave for day-long formal and smart-casual comfort.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1602810318383-e386cc2a3ccf",
        "bg_color": (237, 242, 247),
        "accent_color": (43, 108, 176),
        "badge": "BESTSELLER",
        "skus": [
            {"code": "DEMO-FASH-SHIRT-M", "barcode": "DEMO890200000003", "price": Decimal("1299.00"), "weight_kg": Decimal("0.28"), "attributes": {"size": "40 (M)", "color": "Classic Blue"}},
            {"code": "DEMO-FASH-SHIRT-L", "barcode": "DEMO890200000004", "price": Decimal("1299.00"), "weight_kg": Decimal("0.30"), "attributes": {"size": "42 (L)", "color": "Classic Blue"}},
        ],
    },
    {
        "name": "Demo Vintage Washed Indigo Denim Jacket",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Heavyweight Cotton Denim • Copper Hardware",
        "description": "Classic trucker silhouette jacket in authentic washed indigo denim. Features dual button-flap chest pockets, welt hand pockets, and reinforced stitch seams.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1576995853123-5a10305d93c0",
        "bg_color": (227, 242, 253),
        "accent_color": (25, 118, 210),
        "badge": "VINTAGE WASH",
        "skus": [
            {"code": "DEMO-FASH-JACKET-L", "barcode": "DEMO890200000005", "price": Decimal("2499.00"), "weight_kg": Decimal("0.85"), "attributes": {"size": "L", "color": "Indigo Blue"}},
        ],
    },
    {
        "name": "Demo Classic Heavyweight Cotton Crew Neck T-Shirt",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "100% Combed Cotton • Ribbed Collar & Regular Fit",
        "description": "Wardrobe essential crafted from 220 GSM premium combed cotton with durable double-needle stitching, shape-retaining ribbed crew collar, and ultra-soft breathability.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/mens_crew_tshirt.jpg",
        "bg_color": (243, 244, 246),
        "accent_color": (75, 85, 99),
        "badge": "EVERYDAY BASIC",
        "skus": [
            {"code": "DEMO-FASH-MENS-CREW-M", "barcode": "DEMO890200000052", "price": Decimal("599.00"), "weight_kg": Decimal("0.22"), "attributes": {"size": "M", "color": "Crisp White"}},
            {"code": "DEMO-FASH-MENS-CREW-L", "barcode": "DEMO890200000053", "price": Decimal("599.00"), "weight_kg": Decimal("0.24"), "attributes": {"size": "L", "color": "Crisp White"}},
        ],
    },
    {
        "name": "Demo Urban Collective Oversized Graphic T-Shirt",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Streetwear Drop-Shoulder • Acid Washed Charcoal",
        "description": "Contemporary streetwear oversized t-shirt in vintage acid-washed charcoal cotton, featuring bold minimalist chest typography, relaxed dropped shoulders, and loose boxy cut.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/mens_graphic_tee.jpg",
        "bg_color": (243, 244, 246),
        "accent_color": (31, 41, 55),
        "badge": "STREETWEAR",
        "skus": [
            {"code": "DEMO-FASH-MENS-GRAPH-M", "barcode": "DEMO890200000054", "price": Decimal("799.00"), "weight_kg": Decimal("0.26"), "attributes": {"size": "M", "color": "Acid Charcoal"}},
            {"code": "DEMO-FASH-MENS-GRAPH-L", "barcode": "DEMO890200000055", "price": Decimal("799.00"), "weight_kg": Decimal("0.28"), "attributes": {"size": "L", "color": "Acid Charcoal"}},
        ],
    },
    {
        "name": "Demo Contrast Tipped Pique Cotton Polo Shirt",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Breathable Honeycomb Pique • Dual Tipped Ribbed Collar",
        "description": "Sporty smart polo shirt spun from 100% breathable honeycomb pique cotton. Features two-tone contrast tipping on collar and armbands, two-button placket, and subtle chest embroidery.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_path": "backend/assets/products/mens_polo_tshirt.jpg",
        "bg_color": (248, 250, 252),
        "accent_color": (30, 41, 59),
        "badge": "SMART POLO",
        "skus": [
            {"code": "DEMO-FASH-MENS-POLO-M", "barcode": "DEMO890200000056", "price": Decimal("999.00"), "weight_kg": Decimal("0.26"), "attributes": {"size": "M", "color": "White & Navy"}},
            {"code": "DEMO-FASH-MENS-POLO-L", "barcode": "DEMO890200000057", "price": Decimal("999.00"), "weight_kg": Decimal("0.28"), "attributes": {"size": "L", "color": "White & Navy"}},
        ],
    },
    {
        "name": "Demo Classic Buffalo Plaid Cotton Check Shirt",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Brushed Twill Weave • Patch Pocket & Spread Collar",
        "description": "Rugged yet refined casual shirt woven in soft brushed cotton twill with monochrome buffalo check pattern. Features chest patch pocket, adjustable barrel cuffs, and curved hem.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/mens_casual_shirt.jpg",
        "bg_color": (243, 244, 246),
        "accent_color": (55, 65, 81),
        "badge": "CLASSIC CHECK",
        "skus": [
            {"code": "DEMO-FASH-MENS-CHECK-M", "barcode": "DEMO890200000058", "price": Decimal("1199.00"), "weight_kg": Decimal("0.30"), "attributes": {"size": "40 (M)", "color": "Charcoal Check"}},
            {"code": "DEMO-FASH-MENS-CHECK-L", "barcode": "DEMO890200000059", "price": Decimal("1199.00"), "weight_kg": Decimal("0.32"), "attributes": {"size": "42 (L)", "color": "Charcoal Check"}},
        ],
    },
    {
        "name": "Demo Slim Fit Whiskered Blue Stretch Jeans",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Comfort Stretch Denim • 3D Whiskered Indigo Fade",
        "description": "Modern mid-rise slim tapered jeans tailored with 11.5 oz cotton-elastane denim. Featuring vintage whiskering, subtle distressing along the thighs, and copper button fly.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/mens_washed_jeans.jpg",
        "bg_color": (239, 246, 255),
        "accent_color": (29, 78, 216),
        "badge": "FITTED DENIM",
        "skus": [
            {"code": "DEMO-FASH-MENS-JEAN-32", "barcode": "DEMO890200000060", "price": Decimal("1699.00"), "weight_kg": Decimal("0.65"), "attributes": {"waist": "32", "fit": "Slim Fit", "color": "Washed Blue"}},
            {"code": "DEMO-FASH-MENS-JEAN-34", "barcode": "DEMO890200000061", "price": Decimal("1699.00"), "weight_kg": Decimal("0.68"), "attributes": {"waist": "34", "fit": "Slim Fit", "color": "Washed Blue"}},
        ],
    },
    {
        "name": "Demo Authentic Straight Fit Selvedge Raw Denim Jeans",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "13 oz Rigid Cotton Denim • Deep Indigo Unwashed Finish",
        "description": "Heritage straight-leg raw denim jeans crafted from unwashed 13 oz denim that moulds to your body over time, developing unique individual fades and honeycomb creases.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/mens_raw_denim_jeans.jpg",
        "bg_color": (238, 242, 255),
        "accent_color": (30, 58, 138),
        "badge": "RAW SELVEDGE",
        "skus": [
            {"code": "DEMO-FASH-MENS-RAW-32", "barcode": "DEMO890200000062", "price": Decimal("1999.00"), "weight_kg": Decimal("0.72"), "attributes": {"waist": "32", "fit": "Straight Leg", "color": "Raw Indigo"}},
            {"code": "DEMO-FASH-MENS-RAW-34", "barcode": "DEMO890200000063", "price": Decimal("1999.00"), "weight_kg": Decimal("0.75"), "attributes": {"waist": "34", "fit": "Straight Leg", "color": "Raw Indigo"}},
        ],
    },
    {
        "name": "Demo Relaxed Fit Multi-Pocket Military Cargo Trousers",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Heavy Duty Cotton Ripstop • 6 Utility Flap Pockets",
        "description": "Tactical utility cargo trousers cut in rugged cotton ripstop with reinforced knee stitching, spacious dual side bellows pockets with storm flaps, and adjustable drawstring cuffs.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/mens_cargo_trousers.jpg",
        "bg_color": (240, 253, 244),
        "accent_color": (21, 128, 61),
        "badge": "CARGO UTILITY",
        "skus": [
            {"code": "DEMO-FASH-MENS-CARGO-32", "barcode": "DEMO890200000064", "price": Decimal("1599.00"), "weight_kg": Decimal("0.58"), "attributes": {"waist": "32", "fit": "Relaxed Cargo", "color": "Military Olive"}},
            {"code": "DEMO-FASH-MENS-CARGO-34", "barcode": "DEMO890200000065", "price": Decimal("1599.00"), "weight_kg": Decimal("0.62"), "attributes": {"waist": "34", "fit": "Relaxed Cargo", "color": "Military Olive"}},
        ],
    },
    {
        "name": "Demo Tailored Stretch Cotton Khaki Chino Trousers",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Breathable Twill Stretch • Clean Flat-Front Tailoring",
        "description": "Versatile modern chinos made with a durable cotton-spandex stretch blend. Features a clean flat front, slanted slash side pockets, welt back pockets, and tapered ankle silhouette.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/mens_khaki_chinos.jpg",
        "bg_color": (254, 252, 232),
        "accent_color": (161, 98, 7),
        "badge": "STRETCH CHINOS",
        "skus": [
            {"code": "DEMO-FASH-MENS-CHINO-32", "barcode": "DEMO890200000066", "price": Decimal("1399.00"), "weight_kg": Decimal("0.48"), "attributes": {"waist": "32", "fit": "Tapered Chino", "color": "Classic Khaki"}},
            {"code": "DEMO-FASH-MENS-CHINO-34", "barcode": "DEMO890200000067", "price": Decimal("1399.00"), "weight_kg": Decimal("0.50"), "attributes": {"waist": "34", "fit": "Tapered Chino", "color": "Classic Khaki"}},
        ],
    },
    {
        "name": "Demo Moto Racer Zip-Up Faux Leather Biker Jacket",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Weatherproof Vegan Leather • Mandarin Collar & Asymmetric Zips",
        "description": "Edge-driven moto racer jacket in supple faux leather with snap-button mandarin collar, racing shoulder panels, zippered chest vents, and soft quilted thermal interior lining.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/mens_leather_jacket.jpg",
        "bg_color": (243, 244, 246),
        "accent_color": (17, 24, 39),
        "badge": "BIKER JACKET",
        "skus": [
            {"code": "DEMO-FASH-MENS-LEATH-L", "barcode": "DEMO890200000068", "price": Decimal("3299.00"), "weight_kg": Decimal("1.10"), "attributes": {"size": "L", "color": "Jet Black"}},
            {"code": "DEMO-FASH-MENS-LEATH-XL", "barcode": "DEMO890200000069", "price": Decimal("3299.00"), "weight_kg": Decimal("1.15"), "attributes": {"size": "XL", "color": "Jet Black"}},
        ],
    },
    {
        "name": "Demo Structured Navy Single-Breasted Formal Blazer",
        "parent_slug": "fashion",
        "subcategory_slug": "mens-wear",
        "subtitle": "Tailored Wool Blend • Notch Lapel & Dual Vents",
        "description": "Sharp two-button single-breasted blazer expertly tailored in a premium wrinkle-resistant wool blend. Features classic notch lapels, flap pockets, double rear vents, and silky inner lining.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/mens_casual_blazer.jpg",
        "bg_color": (238, 242, 255),
        "accent_color": (30, 58, 138),
        "badge": "FORMAL BLAZER",
        "skus": [
            {"code": "DEMO-FASH-MENS-BLAZER-40", "barcode": "DEMO890200000070", "price": Decimal("3999.00"), "weight_kg": Decimal("0.95"), "attributes": {"chest": "40 (M)", "color": "Midnight Navy"}},
            {"code": "DEMO-FASH-MENS-BLAZER-42", "barcode": "DEMO890200000071", "price": Decimal("3999.00"), "weight_kg": Decimal("1.00"), "attributes": {"chest": "42 (L)", "color": "Midnight Navy"}},
        ],
    },
    {
        "name": "Demo Artisan Leather Crossbody Messenger Bag",
        "parent_slug": "fashion",
        "subcategory_slug": "bags-accessories",
        "subtitle": "Handcrafted Genuine Leather • Multi-Compartment",
        "description": "Timeless leather crossbody bag fitted with solid brass hardware, padded tablet pocket, organizer slots, and adjustable heavy-duty strap.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1548036328-c9fa89d128fa",
        "bg_color": (255, 243, 224),
        "accent_color": (230, 81, 0),
        "badge": "GENUINE LEATHER",
        "skus": [
            {"code": "DEMO-FASH-BAG-TAN", "barcode": "DEMO890200000006", "price": Decimal("1899.00"), "weight_kg": Decimal("0.60"), "attributes": {"color": "Saddle Tan"}},
        ],
    },
    {
        "name": "Demo Pure Cotton Oversized Graphic Tee",
        "parent_slug": "fashion",
        "subcategory_slug": "womens-wear",
        "subtitle": "240 GSM Combed Cotton • Drop Shoulder Relaxed Fit",
        "description": "Ultra-soft heavyweight pre-shrunk cotton tee with ribbed crew neck and modern aesthetic graphic print. Designed for an effortless street-style drape.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_url": "https://images.unsplash.com/photo-1620799140408-edc6dcb6d633",
        "bg_color": (245, 245, 245),
        "accent_color": (66, 66, 66),
        "badge": "STREETWEAR",
        "skus": [
            {"code": "DEMO-FASH-TEE-OVR", "barcode": "DEMO890200000007", "price": Decimal("799.00"), "weight_kg": Decimal("0.25"), "attributes": {"size": "Free Size", "fit": "Oversized"}},
        ],
    },
    {
        "name": "Demo UV400 Polarized Classic Sunglasses",
        "parent_slug": "fashion",
        "subcategory_slug": "bags-accessories",
        "subtitle": "Anti-Glare Polarized Lenses • Lightweight Acetate",
        "description": "Iconic square-frame sunglasses offering complete UV400 protection against UVA/UVB rays. Built with flexible metal spring hinges and scratch-resistant lenses.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_path": "backend/assets/products/polarized_sunglasses.jpg",
        "bg_color": (238, 242, 255),
        "accent_color": (79, 70, 229),
        "badge": "POLARIZED",
        "skus": [
            {"code": "DEMO-FASH-SUNGLASSES", "barcode": "DEMO890200000008", "price": Decimal("899.00"), "weight_kg": Decimal("0.12"), "attributes": {"frame": "Matte Black"}},
        ],
    },

    # =========================================================================
    # 2. Beauty
    # =========================================================================
    {
        "name": "Demo Luxury French Rose Eau De Parfum",
        "parent_slug": "beauty",
        "subcategory_slug": "perfumes-fragrances",
        "subtitle": "Grasse Damask Rose & White Musk • 100ml Spray",
        "description": "An exquisite bouquet of handpicked French Damask roses, sparkling Italian bergamot, velvet peony petals, and sensuous cashmeran wood. Long-lasting sillage.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1592945403244-b3fbafd7f539",
        "bg_color": (253, 242, 244),
        "accent_color": (159, 18, 57),
        "badge": "SIGNATURE SCENT",
        "skus": [
            {"code": "DEMO-BEAUTY-PERFUME-100", "barcode": "DEMO890200000009", "price": Decimal("1899.00"), "weight_kg": Decimal("0.38"), "attributes": {"volume": "100 ml"}},
        ],
    },
    {
        "name": "Demo Matte Velvet Longwear Crimson Lipstick",
        "parent_slug": "beauty",
        "subcategory_slug": "makeup-cosmetics",
        "subtitle": "16-Hour Hydrating Matte • Enriched with Vitamin E",
        "description": "Richly pigmented statement red lipstick delivering an opulent velvety matte finish without drying or feathering. Non-transfer, feather-light formulation.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1586495777744-4413f21062fa",
        "bg_color": (255, 235, 238),
        "accent_color": (198, 40, 40),
        "badge": "TRANSFER PROOF",
        "skus": [
            {"code": "DEMO-BEAUTY-LIPSTICK-RED", "barcode": "DEMO890200000010", "price": Decimal("649.00"), "weight_kg": Decimal("0.04"), "attributes": {"shade": "Ruby Crimson 05"}},
        ],
    },
    {
        "name": "Demo Radiance Vitamin C 20% Glow Face Serum",
        "parent_slug": "beauty",
        "subcategory_slug": "skincare-glow",
        "subtitle": "Ferulic Acid & Hyaluronic Acid • Fades Dark Spots",
        "description": "Potent clinical-grade brightening serum featuring 20% stabilized Ethyl Ascorbic Acid to visibly fade pigmentation, even skin tone, and restore natural luminosity.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1620916566398-39f1143ab7be",
        "bg_color": (255, 248, 225),
        "accent_color": (245, 127, 23),
        "badge": "DERMAT TESTED",
        "skus": [
            {"code": "DEMO-BEAUTY-SERUM-30ML", "barcode": "DEMO890200000011", "price": Decimal("799.00"), "weight_kg": Decimal("0.12"), "attributes": {"volume": "30 ml"}},
        ],
    },
    {
        "name": "Demo Ultra Light Daily Gel Sunscreen SPF 50+",
        "parent_slug": "beauty",
        "subcategory_slug": "skincare-glow",
        "subtitle": "Broad Spectrum PA++++ • Zero White Cast Water Gel",
        "description": "Revolutionary quick-absorbing gel sunscreen offering complete protection from UVA, UVB, and blue light. Infused with Centella Asiatica for all-day skin barrier support.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1556228720-195a672e8a03",
        "bg_color": (224, 242, 254),
        "accent_color": (2, 132, 199),
        "badge": "SPF 50+ PA++++",
        "skus": [
            {"code": "DEMO-BEAUTY-SUNSCREEN-50G", "barcode": "DEMO890200000012", "price": Decimal("599.00"), "weight_kg": Decimal("0.08"), "attributes": {"weight": "50 g"}},
        ],
    },
    {
        "name": "Demo Golden Bloom Luxury Eau De Toilette",
        "parent_slug": "beauty",
        "subcategory_slug": "perfumes-fragrances",
        "subtitle": "Sun-Drenched Orange Blossom & Amber Vanilla",
        "description": "Warm, uplifting floral oriental eau de toilette opening with sparkling neroli and juicy mandarin, settling into golden Madagascar vanilla and amber resin.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1522335789203-aabd1fc54bc9",
        "bg_color": (255, 243, 224),
        "accent_color": (230, 81, 0),
        "badge": "CITRUS ORIENTAL",
        "skus": [
            {"code": "DEMO-BEAUTY-EDT-100", "barcode": "DEMO890200000013", "price": Decimal("1499.00"), "weight_kg": Decimal("0.36"), "attributes": {"volume": "100 ml"}},
        ],
    },
    {
        "name": "Demo Velvet Matte Precision Blush Palette",
        "parent_slug": "beauty",
        "subcategory_slug": "makeup-cosmetics",
        "subtitle": "Tri-Shade Cheek Enhancer • Micro-Milled Pigment",
        "description": "Buttery soft trio featuring soft peach, rose quartz, and terracotta blush shades. Blendable seamless texture for an effortlessly youthful flush of color.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1512496015851-a90fb38ba796",
        "bg_color": (252, 228, 236),
        "accent_color": (194, 24, 91),
        "badge": "TRIO PALETTE",
        "skus": [
            {"code": "DEMO-BEAUTY-BLUSH-TRIO", "barcode": "DEMO890200000014", "price": Decimal("699.00"), "weight_kg": Decimal("0.10"), "attributes": {"palette": "Blush Harmony"}},
        ],
    },

    # =========================================================================
    # 3. Electronics
    # =========================================================================
    {
        "name": "Demo Active Noise Cancelling Wireless Headphones",
        "parent_slug": "electronics",
        "subcategory_slug": "headphones-audio",
        "subtitle": "40mm Titanium Drivers • 40-Hour Battery ANC",
        "description": "High-fidelity audio headphones with hybrid active noise cancellation (-35dB). Ultra-soft protein leather ear cushions, multi-point Bluetooth pairing, and rapid charging.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e",
        "bg_color": (237, 231, 246),
        "accent_color": (59, 30, 109),
        "badge": "HYBRID ANC",
        "skus": [
            {"code": "DEMO-ELEC-HEADPHONE-ANC", "barcode": "DEMO890200000015", "price": Decimal("3499.00"), "weight_kg": Decimal("0.45"), "attributes": {"color": "Space Gray"}},
        ],
    },
    {
        "name": "Demo Pro GPS AMOLED Smart Fitness Watch",
        "parent_slug": "electronics",
        "subcategory_slug": "smartwatches-wearables",
        "subtitle": "1.78\" Retina AMOLED • 24/7 Heart & SpO2 Tracking",
        "description": "Always-on high-brightness AMOLED display, integrated GPS tracker, 120+ sport modes, sleep stage analysis, 5ATM water resistance, and 12-day battery life.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1523275335684-37898b6baf30",
        "bg_color": (232, 234, 246),
        "accent_color": (40, 53, 147),
        "badge": "AMOLED DISPLAY",
        "skus": [
            {"code": "DEMO-ELEC-WATCH-GPS", "barcode": "DEMO890200000016", "price": Decimal("2999.00"), "weight_kg": Decimal("0.18"), "attributes": {"strap": "Silicone Black"}},
        ],
    },
    {
        "name": "Demo True Wireless ANC Earbuds with Spatial Audio",
        "parent_slug": "electronics",
        "subcategory_slug": "headphones-audio",
        "subtitle": "Quad-Mic ENC • 32H Playtime with Wireless Case",
        "description": "Ultra-compact ergonomic earbuds featuring custom neodymium acoustic drivers, crystal clear call isolation with quad ENC microphones, and low-latency gaming mode.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1590658268037-6bf12165a8df",
        "bg_color": (224, 247, 250),
        "accent_color": (0, 131, 143),
        "badge": "SPATIAL AUDIO",
        "skus": [
            {"code": "DEMO-ELEC-TWS-BUDS", "barcode": "DEMO890200000017", "price": Decimal("1599.00"), "weight_kg": Decimal("0.10"), "attributes": {"color": "Pearl White"}},
        ],
    },
    {
        "name": "Demo 20000mAh 65W PD Fast Charging Power Bank",
        "parent_slug": "electronics",
        "subcategory_slug": "mobile-accessories",
        "subtitle": "Charges Laptops & Phones • Dual USB-C + USB-A",
        "description": "High-density lithium polymer power bank capable of 65W fast charging for MacBooks, laptops, tablets, and phones. Smart digital LED battery percentage readout.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_path": "backend/assets/power_bank.jpg",
        "bg_color": (236, 239, 241),
        "accent_color": (55, 71, 79),
        "badge": "65W POWER DELIVERY",
        "skus": [
            {"code": "DEMO-ELEC-PB-20K", "barcode": "DEMO890200000018", "price": Decimal("1899.00"), "weight_kg": Decimal("0.42"), "attributes": {"capacity": "20000 mAh"}},
        ],
    },
    {
        "name": "Demo Portable IPX7 Rugged Bluetooth Speaker",
        "parent_slug": "electronics",
        "subcategory_slug": "headphones-audio",
        "subtitle": "20W Punchy Bass • 100% Waterproof Outdoor Design",
        "description": "Compact cylindrical Bluetooth 5.3 speaker engineered with dual full-range drivers and passive radiators. Submersible IPX7 waterproof rating and 16-hour continuous play.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1545454675-3531b543be5d",
        "bg_color": (238, 242, 255),
        "accent_color": (67, 56, 202),
        "badge": "IPX7 WATERPROOF",
        "skus": [
            {"code": "DEMO-ELEC-SPK-IPX7", "barcode": "DEMO890200000019", "price": Decimal("1799.00"), "weight_kg": Decimal("0.55"), "attributes": {"color": "Midnight Black"}},
        ],
    },
    {
        "name": "Demo Smart Fitness Tracker Band with Heart Rate",
        "parent_slug": "electronics",
        "subcategory_slug": "smartwatches-wearables",
        "subtitle": "Color Touch Screen • 14-Day Battery • 50m Water Resist",
        "description": "Slim, featherweight fitness band tracking daily steps, calorie expenditure, sleep efficiency, and heart rhythm alerts. Quick snap magnetic USB charging.",
        "tax_rate_pct": Decimal("18.00"),
        "photo_url": "https://images.unsplash.com/photo-1508685096489-7aacd43bd3b1",
        "bg_color": (232, 245, 233),
        "accent_color": (46, 125, 50),
        "badge": "14-DAY BATTERY",
        "skus": [
            {"code": "DEMO-ELEC-BAND-HR", "barcode": "DEMO890200000020", "price": Decimal("1499.00"), "weight_kg": Decimal("0.08"), "attributes": {"color": "Graphite"}},
        ],
    },

    # =========================================================================
    # 4. Footwear
    # =========================================================================
    {
        "name": "Demo Air Cushion Pastel Street Sneakers",
        "parent_slug": "footwear",
        "subcategory_slug": "sneakers-casuals",
        "subtitle": "Pastel Colorblock • Visible Heel Air Cushioning",
        "description": "Fashion-forward street sneakers styled in refreshing pastel hues. Built with responsive heel air-unit absorption, padded collar, and durable rubber traction tread.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1595950653106-6c9ebd614d3a",
        "bg_color": (255, 242, 238),
        "accent_color": (154, 52, 18),
        "badge": "STREET STYLE",
        "skus": [
            {"code": "DEMO-FOOT-SNEAKER-UK7", "barcode": "DEMO890200000021", "price": Decimal("2199.00"), "weight_kg": Decimal("0.75"), "attributes": {"size": "UK 7", "color": "Pastel Pink/Blue"}},
            {"code": "DEMO-FOOT-SNEAKER-UK8", "barcode": "DEMO890200000022", "price": Decimal("2199.00"), "weight_kg": Decimal("0.80"), "attributes": {"size": "UK 8", "color": "Pastel Pink/Blue"}},
        ],
    },
    {
        "name": "Demo Handcrafted Burnished Leather Oxford Shoes",
        "parent_slug": "footwear",
        "subcategory_slug": "formal-shoes",
        "subtitle": "Full Grain Argentine Leather • Closed Lacing",
        "description": "Timeless formal Oxford dress shoes crafted from hand-burnished genuine leather. Features an orthopedic leather footbed and stitched non-slip sole for boardroom sophistication.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1614252235316-8c857d38b5f4",
        "bg_color": (245, 239, 235),
        "accent_color": (120, 53, 15),
        "badge": "HANDCRAFTED",
        "skus": [
            {"code": "DEMO-FOOT-OXFORD-UK8", "barcode": "DEMO890200000023", "price": Decimal("2999.00"), "weight_kg": Decimal("0.90"), "attributes": {"size": "UK 8", "color": "Cognac Brown"}},
            {"code": "DEMO-FOOT-OXFORD-UK9", "barcode": "DEMO890200000024", "price": Decimal("2999.00"), "weight_kg": Decimal("0.95"), "attributes": {"size": "UK 9", "color": "Cognac Brown"}},
        ],
    },
    {
        "name": "Demo Cloudfoam Pro Lightweight Running Shoes",
        "parent_slug": "footwear",
        "subcategory_slug": "sports-running",
        "subtitle": "Responsive Energy Return • Engineered Breathable Mesh",
        "description": "Engineered for maximum marathon endurance and daily 5K runs. Features ultra-light breathable seamless mesh upper and responsive dual-density cushioning foam midsole.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1542291026-7eec264c27ff",
        "bg_color": (255, 235, 238),
        "accent_color": (211, 47, 47),
        "badge": "ULTRA LIGHT",
        "skus": [
            {"code": "DEMO-FOOT-RUNNING-UK8", "barcode": "DEMO890200000025", "price": Decimal("1799.00"), "weight_kg": Decimal("0.60"), "attributes": {"size": "UK 8", "color": "Fiery Red/White"}},
            {"code": "DEMO-FOOT-RUNNING-UK9", "barcode": "DEMO890200000026", "price": Decimal("1799.00"), "weight_kg": Decimal("0.65"), "attributes": {"size": "UK 9", "color": "Fiery Red/White"}},
        ],
    },
    {
        "name": "Demo Classic Suede Penny Loafers",
        "parent_slug": "footwear",
        "subcategory_slug": "sneakers-casuals",
        "subtitle": "Velvet Suede Leather • Moccasin Hand-Stitched",
        "description": "Slip into everyday luxury with our genuine suede penny loafers. Unlined for breathable barefoot wear, with flexible driving rubber pebble outsoles.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1533867617858-e7b97e060509",
        "bg_color": (254, 243, 199),
        "accent_color": (180, 83, 9),
        "badge": "SUEDE LUXURY",
        "skus": [
            {"code": "DEMO-FOOT-LOAFER-UK8", "barcode": "DEMO890200000027", "price": Decimal("2399.00"), "weight_kg": Decimal("0.70"), "attributes": {"size": "UK 8", "color": "Tobacco Tan"}},
        ],
    },
    {
        "name": "Demo Ergonomic Arch Support Slide Sandals",
        "parent_slug": "footwear",
        "subcategory_slug": "sandals-slippers",
        "subtitle": "Contoured EVA Footbed • Water-Resistant Slide",
        "description": "Featherweight recovery slide sandals contoured with anatomical arch support and deep heel cups. Shock-absorbing slip-resistant textured sole for beach and lounge.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1603808033192-082d6919d3e1",
        "bg_color": (241, 245, 249),
        "accent_color": (71, 85, 105),
        "badge": "ARCH COMFORT",
        "skus": [
            {"code": "DEMO-FOOT-SLIDE-UK8", "barcode": "DEMO890200000028", "price": Decimal("799.00"), "weight_kg": Decimal("0.35"), "attributes": {"size": "UK 8", "color": "Slate Gray"}},
        ],
    },
    {
        "name": "Demo SpeedGrip Athletic Training Sneakers",
        "parent_slug": "footwear",
        "subcategory_slug": "sports-running",
        "subtitle": "Multi-Surface Grip • Lateral Stability Reinforcement",
        "description": "Built for gym cross-training, HIIT, and agility workouts. High-abrasion mesh upper with TPU midfoot lockdown wrap and flexible flex-groove rubber outsole.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1608231387042-66d1773070a5",
        "bg_color": (240, 253, 244),
        "accent_color": (22, 101, 52),
        "badge": "CROSS TRAINING",
        "skus": [
            {"code": "DEMO-FOOT-SPEED-UK8", "barcode": "DEMO890200000029", "price": Decimal("2099.00"), "weight_kg": Decimal("0.70"), "attributes": {"size": "UK 8", "color": "Black/Volt Green"}},
        ],
    },

    # =========================================================================
    # 5. Wellness & Lifestyle
    # =========================================================================
    {
        "name": "Demo Eco Natural Cork & Rubber Yoga Mat",
        "parent_slug": "wellness_lifestyle",
        "subcategory_slug": "wellness_yoga",
        "subtitle": "Organic Antimicrobial Cork • High-Density Grip (6mm)",
        "description": "Eco-friendly yoga mat constructed from sustainable organic oak tree cork backed with non-slip natural tree rubber. Superior grip that improves with sweat.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1601925260368-ae2f83cf8b7f",
        "bg_color": (232, 245, 233),
        "accent_color": (46, 125, 50),
        "badge": "100% ECO CORK",
        "skus": [
            {"code": "DEMO-LIFE-YOGAMAT", "barcode": "DEMO890200000030", "price": Decimal("1299.00"), "weight_kg": Decimal("1.2"), "attributes": {"thickness": "6 mm"}},
        ],
    },
    {
        "name": "Demo Insulated Stainless Steel Thermal Bottle 1000ml",
        "parent_slug": "wellness_lifestyle",
        "subcategory_slug": "eco_reusable",
        "subtitle": "Double-Wall Vacuum • 24H Cold / 12H Hot Hydration",
        "description": "Pro-grade 18/8 food-grade stainless steel flask with sweat-free powder coat exterior, wide mouth for ice cubes, and leak-proof loop cap.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1602143407151-7111542de6e8",
        "bg_color": (224, 242, 254),
        "accent_color": (2, 132, 199),
        "badge": "VACUUM INSULATED",
        "skus": [
            {"code": "DEMO-LIFE-BOTTLE-1L", "barcode": "DEMO890200000031", "price": Decimal("899.00"), "weight_kg": Decimal("0.45"), "attributes": {"volume": "1000 ml"}},
        ],
    },
    {
        "name": "Demo Ceramic Glazed Potted Peperomia Plant",
        "parent_slug": "wellness_lifestyle",
        "subcategory_slug": "everyday_lifestyle",
        "subtitle": "Live Air-Purifying Indoor Plant • Handcrafted Planter",
        "description": "Healthy lush live Peperomia indoor plant potted in a minimalist matte ceramic planter with drainage tray. Low-maintenance air purifier for desks and shelves.",
        "tax_rate_pct": Decimal("5.00"),
        "photo_url": "https://images.unsplash.com/photo-1485955900006-10f4d324d411",
        "bg_color": (240, 253, 244),
        "accent_color": (21, 128, 61),
        "badge": "AIR PURIFIER",
        "skus": [
            {"code": "DEMO-LIFE-PLANT-CER", "barcode": "DEMO890200000032", "price": Decimal("599.00"), "weight_kg": Decimal("1.1"), "attributes": {"planter": "Ceramic White"}},
        ],
    },
    {
        "name": "Demo Ultra-Light Water Resistant Trekking Backpack 40L",
        "parent_slug": "wellness_lifestyle",
        "subcategory_slug": "travel_outdoor",
        "subtitle": "Ripstop Nylon • Ergonomic Breathable Airflow Backing",
        "description": "Durable, ultra-lightweight 40-liter hiking and travel backpack featuring water-resistant ripstop fabric, dedicated trekking pole attachments, hydration bladder sleeve, and padded ergonomic hip support.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1553062407-98eeb64c6a62",
        "bg_color": (238, 242, 255),
        "accent_color": (67, 56, 202),
        "badge": "TREK READY",
        "skus": [
            {"code": "DEMO-LIFE-TREK-BAG", "barcode": "DEMO890200000033", "price": Decimal("1899.00"), "weight_kg": Decimal("0.75"), "attributes": {"capacity": "40 Litres"}},
        ],
    },
    {
        "name": "Demo Memory Foam Travel Neck Pillow & Eye Mask Set",
        "parent_slug": "wellness_lifestyle",
        "subcategory_slug": "travel_outdoor",
        "subtitle": "360° Ergonomic Head Support • Breathable Cooling Cover",
        "description": "High-density responsive memory foam travel pillow with snap closure and zippered breathable washable case. Includes contoured blackout eye mask and compact travel pouch.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1584100936595-c0654b55a2e2",
        "bg_color": (241, 245, 249),
        "accent_color": (51, 65, 85),
        "badge": "ERGONOMIC 360°",
        "skus": [
            {"code": "DEMO-LIFE-NECK-PILLOW", "barcode": "DEMO890200000034", "price": Decimal("649.00"), "weight_kg": Decimal("0.32"), "attributes": {"color": "Midnight Blue"}},
        ],
    },
    {
        "name": "Demo All-Weather Quick-Dry Microfiber Camp Towel",
        "parent_slug": "wellness_lifestyle",
        "subcategory_slug": "travel_outdoor",
        "subtitle": "Super Absorbent • Compact Carry Pouch (Extra Large)",
        "description": "Ultra-absorbent microfiber towel that dries 3x faster than cotton. Packs down to pocket size, perfect for outdoor camping, hiking, gym, and travel.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_url": "https://images.unsplash.com/photo-1584824486509-112e4181ff6b",
        "bg_color": (236, 253, 245),
        "accent_color": (5, 150, 105),
        "badge": "QUICK DRY 3X",
        "skus": [
            {"code": "DEMO-LIFE-CAMP-TOWEL", "barcode": "DEMO890200000035", "price": Decimal("499.00"), "weight_kg": Decimal("0.22"), "attributes": {"size": "140 x 70 cm"}},
        ],
    },
    {
        "name": "Demo Stainless Steel Insulated Travel Tumbler 600ml",
        "parent_slug": "wellness_lifestyle",
        "subcategory_slug": "travel_outdoor",
        "subtitle": "Double-Wall Vacuum • Splash-Resistant Slider Lid",
        "description": "Keep coffee hot for 8 hours or iced drinks cold for 18 hours on the go. Cupholder-friendly tapered design with durable powder-coat grip and BPA-free spill-proof sliding lid.",
        "tax_rate_pct": Decimal("12.00"),
        "photo_path": "backend/assets/products/travel_tumbler.jpg",
        "bg_color": (254, 243, 199),
        "accent_color": (180, 83, 9),
        "badge": "VACUUM FLASK",
        "skus": [
            {"code": "DEMO-LIFE-TUMBLER-600", "barcode": "DEMO890200000036", "price": Decimal("799.00"), "weight_kg": Decimal("0.38"), "attributes": {"volume": "600 ml"}},
        ],
    },
]


# --- Fallback Graphic Card Renderer ----------------------------------------------------------------------------------

def render_fallback_card(
    title: str,
    subtitle: str,
    badge_text: str,
    price_str: str,
    category_name: str,
    bg_color: tuple[int, int, int],
    accent_color: tuple[int, int, int],
) -> bytes:
    """Render an 800x800 high-resolution presentation card if photo download fails."""
    width, height = 800, 800
    img = Image.new("RGB", (width, height), color=(250, 250, 252))
    draw = ImageDraw.Draw(img)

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

    margin = 30
    draw.rounded_rectangle([(margin, margin), (width - margin, height - margin)], radius=28, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.rounded_rectangle([(margin + 16, margin + 16), (width - margin - 16, margin + 70)], radius=14, fill=bg_color)
    draw.text((margin + 36, margin + 43), f"DEALSMART • {category_name.upper()}", fill=accent_color, font=font_brand, anchor="lm")
    draw.text((width - margin - 36, margin + 43), "OFFICIAL DEMO CATALOG", fill=accent_color, font=font_brand, anchor="rm")

    cx, cy, radius = 400, 310, 160
    draw.ellipse([(cx - radius, cy - radius), (cx + radius, cy + radius)], fill=bg_color, outline=accent_color, width=3)
    badge_w, badge_h = 240, 48
    bx0, by0 = cx - badge_w // 2, cy - 24
    draw.rounded_rectangle([(bx0, by0), (bx0 + badge_w, by0 + badge_h)], radius=24, fill=accent_color)
    draw.text((cx, cy), badge_text, fill=(255, 255, 255), font=font_badge, anchor="mm")
    draw.text((cx, 545), title, fill=(15, 23, 42), font=font_title, anchor="mm")
    draw.text((cx, 620), subtitle, fill=(100, 116, 139), font=font_subtitle, anchor="mm")

    bar_y0 = 665
    draw.rounded_rectangle([(margin + 20, bar_y0), (width - margin - 20, bar_y0 + 75)], radius=16, fill=(248, 250, 252), outline=(226, 232, 240), width=1)
    draw.text((margin + 45, bar_y0 + 38), f"₹{price_str}", fill=accent_color, font=font_price, anchor="lm")
    draw.text((width - margin - 45, bar_y0 + 38), "In Stock • Local Delivery Available", fill=(22, 101, 52), font=font_brand, anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def download_and_crop(photo_url: str) -> bytes:
    """Download photo and center-crop to square 800x800."""
    full_url = f"{photo_url}?w=900&auto=format&fit=crop&q=85"
    res = subprocess.run(
        ["curl", "-s", "-A", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", full_url],
        capture_output=True,
        check=True,
    )
    img = Image.open(io.BytesIO(res.stdout)).convert("RGB")
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    cropped = img.crop((left, top, left + side, top + side))
    resized = cropped.resize((800, 800), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    resized.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


# --- Main Seeder -----------------------------------------------------------------------------------------------------

def seed_catalog(stock_units: int = 50) -> dict[str, Any]:
    with SessionLocal() as db:
        # 1. Verify Organization & Admin User
        org = db.scalar(select(Organization).where(Organization.code == "DM"))
        if not org:
            raise RuntimeError("Organization 'DM' not found.")

        admin_user = db.scalar(select(User).where(User.org_id == org.id).order_by(User.id))
        if not admin_user:
            raise RuntimeError("Admin user not found.")

        branch = db.scalar(select(Location).where(Location.org_id == org.id, Location.code == "DEMO-BR-BLR-01"))
        if not branch:
            raise RuntimeError("Demo branch 'DEMO-BR-BLR-01' not found.")

        # 2. Seed Root Categories
        parent_map: dict[str, Category] = {}
        for p_cat in NEW_PARENT_CATEGORIES:
            cat = db.scalar(select(Category).where(Category.org_id == org.id, Category.slug == p_cat["slug"]))
            if cat is None and p_cat["slug"] == "wellness_lifestyle":
                cat = db.scalar(select(Category).where(Category.org_id == org.id, Category.slug == "lifestyle"))
                if cat is not None:
                    cat.slug = "wellness_lifestyle"
                    cat.name = p_cat["name"]
                    db.flush()
            if cat is None:
                cat = Category(
                    org_id=org.id,
                    parent_id=None,
                    name=p_cat["name"],
                    slug=p_cat["slug"],
                    sort_order=p_cat["sort_order"],
                    is_active=True,
                )
                db.add(cat)
                db.flush()
                logger.info(f"Created Root Category: {cat.name} (id={cat.id}, slug={cat.slug})")
            else:
                cat.name = p_cat["name"]
                cat.is_active = True
                db.flush()
            parent_map[cat.slug] = cat

        # 3. Seed Subcategories
        subcat_map: dict[str, Category] = {}
        for s_cat in NEW_SUBCATEGORIES:
            parent = parent_map[s_cat["parent_slug"]]
            cat = db.scalar(select(Category).where(Category.org_id == org.id, Category.slug == s_cat["slug"]))
            if cat is None:
                cat = Category(
                    org_id=org.id,
                    parent_id=parent.id,
                    name=s_cat["name"],
                    slug=s_cat["slug"],
                    sort_order=s_cat["sort_order"],
                    is_active=True,
                )
                db.add(cat)
                db.flush()
                logger.info(f"Created Subcategory: {cat.name} (id={cat.id}, parent={parent.name})")
            else:
                cat.parent_id = parent.id
                cat.name = s_cat["name"]
                cat.is_active = True
                db.flush()
            subcat_map[cat.slug] = cat

        # 4. Seed Products, SKUs, and Images
        products_created = 0
        skus_created = 0
        images_created = 0
        all_skus: list[Sku] = []

        for p_data in NEW_PRODUCTS:
            subcat = subcat_map[p_data["subcategory_slug"]]
            parent = parent_map[p_data["parent_slug"]]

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
                prod.description = p_data["description"]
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
                raw_bytes = None
                photo_path = p_data.get("photo_path")
                if photo_path:
                    for cand in [photo_path, photo_path.replace("backend/", "", 1), os.path.join("backend", photo_path)]:
                        if os.path.exists(cand):
                            try:
                                logger.info(f"  Loading local photo for {prod.name} from {cand}...")
                                raw_bytes = open(cand, "rb").read()
                                break
                            except Exception as e:
                                logger.warning(f"  Failed reading {cand} ({e})")

                if raw_bytes is None:
                    photo_url = p_data.get("photo_url")
                    if photo_url:
                        try:
                            logger.info(f"  Downloading photo for {prod.name}...")
                            raw_bytes = download_and_crop(photo_url)
                        except Exception as e:
                            logger.warning(f"  Failed downloading {photo_url} ({e}); using fallback card")

                if raw_bytes is None:
                    lead_sku = p_data["skus"][0]
                    raw_bytes = render_fallback_card(
                        title=prod.name,
                        subtitle=p_data["subtitle"],
                        badge_text=p_data["badge"],
                        price_str=f"{lead_sku['price']:.2f}",
                        category_name=parent.name,
                        bg_color=p_data["bg_color"],
                        accent_color=p_data["accent_color"],
                    )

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

        # 5. Inventory Stock Receipts (50 units per SKU)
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
                reason="Demo catalog stock receipt for new categories",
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

        # 6. Category product counts verification
        cat_counts: dict[str, int] = {}
        for p_cat in NEW_PARENT_CATEGORIES:
            parent = parent_map[p_cat["slug"]]
            subs = db.scalars(select(Category).where(Category.parent_id == parent.id)).all()
            sub_ids = [s.id for s in subs] + [parent.id]
            cnt = db.scalar(select(func.count(Product.id)).where(Product.category_id.in_(sub_ids)))
            cat_counts[parent.name] = cnt

        total_prods = db.scalar(select(func.count(Product.id)).where(Product.org_id == org.id))
        total_skus = db.scalar(select(func.count(Sku.id)).where(Sku.org_id == org.id))

        summary = {
            "products_created": products_created,
            "skus_created": skus_created,
            "images_created": images_created,
            "movements_applied": movements_applied,
            "movements_skipped": movements_skipped,
            "total_products": total_prods,
            "total_skus": total_skus,
            "new_category_counts": cat_counts,
        }
        logger.info(f"Seed complete: {summary}")
        return summary


if __name__ == "__main__":
    summary = seed_catalog()
    print("\n=== SEED SUMMARY ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")
