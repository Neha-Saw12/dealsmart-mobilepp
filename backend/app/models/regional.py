"""Phase 5: regional products. Region-of-origin metadata, localized product text, state collections, and the
cross-region shipping lanes and restrictions used by fulfillment-origin selection.

Region codes are the reference list in services.regions (Indian states and union territories, plus countries as they
are added). A lane is a delivery-fee *quote* from an origin location to a destination region. Checkout today accepts
only the branch's own local delivery area, so cross-region options are never presented as orderable (see the
Phase 5 report).
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import utcnow


class ProductOrigin(Base):
    __tablename__ = "product_origins"

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), unique=True)
    region_code: Mapped[str] = mapped_column(String(10), index=True)
    locality: Mapped[str | None] = mapped_column(String(120))         # district / town of origin
    specialty: Mapped[str | None] = mapped_column(String(200))        # e.g. "Malabar spice blend"
    is_regional_brand: Mapped[bool] = mapped_column(Boolean, default=False)
    gi_registration: Mapped[str | None] = mapped_column(String(60))   # Geographical Indication no., only if registered
    primary_language: Mapped[str] = mapped_column(String(5), default="en")
    localized: Mapped[dict] = mapped_column(JSON, default=dict)       # {"ml": {"name": ..., "description": ...}}
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RegionalCollection(Base):
    """A state-specific category (e.g. "Kerala spices") curated by the catalog team."""
    __tablename__ = "regional_collections"
    __table_args__ = (UniqueConstraint("org_id", "slug", name="uq_regional_collection_slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    region_code: Mapped[str] = mapped_column(String(10))
    slug: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RegionalCollectionItem(Base):
    __tablename__ = "regional_collection_items"
    __table_args__ = (UniqueConstraint("collection_id", "product_id", name="uq_regional_collection_item"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("regional_collections.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class ShippingLane(Base):
    """Origin location -> destination region, with the fee rule: base + per started kg."""
    __tablename__ = "shipping_lanes"
    __table_args__ = (
        UniqueConstraint("origin_location_id", "destination_region_code", name="uq_shipping_lane"),
        CheckConstraint("base_fee >= 0 AND per_kg_fee >= 0", name="ck_shipping_lane_fees"),
        CheckConstraint("eta_min_days >= 0 AND eta_max_days >= eta_min_days", name="ck_shipping_lane_eta"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    origin_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    destination_region_code: Mapped[str] = mapped_column(String(10))
    base_fee: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    per_kg_fee: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    max_weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    eta_min_days: Mapped[int] = mapped_column(Integer)
    eta_max_days: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ShippingRestriction(Base):
    """A product or category that must not ship across regions: to one destination region, or anywhere outside its
    origin location's own region (destination_region_code NULL), e.g. perishables or state-regulated goods."""
    __tablename__ = "shipping_restrictions"
    __table_args__ = (CheckConstraint("(product_id IS NULL) <> (category_id IS NULL)", name="ck_shipping_restriction_target"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    destination_region_code: Mapped[str | None] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
