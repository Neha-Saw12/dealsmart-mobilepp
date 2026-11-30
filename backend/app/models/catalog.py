from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


class ProductStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class Category(TimestampMixin, Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("org_id", "slug"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200))
    # product management: inactive categories (and their products) are hidden from the shop
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    image_key: Mapped[str | None] = mapped_column(String(200))


class Product(TimestampMixin, Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    tax_rate_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=0)
    track_batches: Mapped[bool] = mapped_column(default=False)
    status: Mapped[ProductStatus] = mapped_column(
        Enum(ProductStatus, native_enum=False, length=20), default=ProductStatus.DRAFT
    )
    # hidden products stay ACTIVE for operations (stock, transfers) but are not shown to customers
    is_visible: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class Sku(TimestampMixin, Base):
    __tablename__ = "skus"
    __table_args__ = (UniqueConstraint("org_id", "code"), UniqueConstraint("org_id", "barcode"))
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    code: Mapped[str] = mapped_column(String(100))
    barcode: Mapped[str | None] = mapped_column(String(100))
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # Deprecated: unit-less, not used by capacity validation. Kept for compatibility.
    storage_units_per_item: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    # Physical measurements used for godown capacity checks. Null = unknown (never guessed).
    weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    volume_m3: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    units_per_pallet: Mapped[int | None] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(default=True)


class ProductImage(Base):
    """Validated, re-encoded (WebP) product image. Originals are never stored as uploaded."""
    __tablename__ = "product_images"
    __table_args__ = (Index("uq_product_primary_image", "product_id", unique=True, postgresql_where=text("is_primary")),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True)
    thumb_key: Mapped[str] = mapped_column(String(200), unique=True)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    alt_text: Mapped[str | None] = mapped_column(String(200))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PriceChangeStatus(StrEnum):
    PENDING = "pending"      # scheduled for a future effective date
    APPLIED = "applied"
    CANCELLED = "cancelled"


class SkuPriceChange(Base):
    """Price history and scheduled changes. Orders / invoices keep their own price snapshots, so editing the
    current SKU price never changes historical transaction totals."""
    __tablename__ = "sku_price_changes"
    __table_args__ = (
        Index("ix_price_changes_due", "status", "effective_from"),
        CheckConstraint("new_price >= 0", name="ck_price_change_nonneg"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    old_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    new_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3))
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[PriceChangeStatus] = mapped_column(Enum(PriceChangeStatus, native_enum=False, length=20))
    reason: Mapped[str | None] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(20), default="manual")     # manual | import
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ImportStatus(StrEnum):
    VALIDATED = "validated"  # parsed + previewed, waiting for confirmation
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ProductImport(Base):
    """Bulk CSV / XLSX import: validate -> preview -> confirm (mode) -> async processing -> results."""
    __tablename__ = "product_imports"
    __table_args__ = (Index("ix_product_imports_org", "org_id", "created_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    file_name: Mapped[str] = mapped_column(String(200))
    file_sha256: Mapped[str] = mapped_column(String(64))
    file_format: Mapped[str] = mapped_column(String(8))
    mode: Mapped[str | None] = mapped_column(String(10))              # create | update | upsert (chosen at confirmation)
    status: Mapped[ImportStatus] = mapped_column(Enum(ImportStatus, native_enum=False, length=20))
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    valid_rows: Mapped[int] = mapped_column(Integer, default=0)
    error_rows: Mapped[int] = mapped_column(Integer, default=0)
    rows: Mapped[list] = mapped_column(JSON, default=list)            # normalized rows (validated, capped)
    errors: Mapped[list] = mapped_column(JSON, default=list)          # [{row, field, message}]
    result: Mapped[dict] = mapped_column(JSON, default=dict)          # {created, updated, skipped, failed: [...]}
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CampaignBanner(TimestampMixin, Base):
    """Dynamic promotional campaign banners displayed on Customer App homepage."""
    __tablename__ = "campaign_banners"
    __table_args__ = (Index("ix_campaign_banners_org_active", "org_id", "is_active", "priority"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    subtitle: Mapped[str | None] = mapped_column(String(300))
    tag: Mapped[str | None] = mapped_column(String(100))
    cta_label: Mapped[str] = mapped_column(String(100), default="Shop Now", server_default="Shop Now")
    destination_type: Mapped[str] = mapped_column(String(50), default="category", server_default="category")
    destination_target: Mapped[str | None] = mapped_column(String(255))
    image_url: Mapped[str | None] = mapped_column(String(500))
    badge_text: Mapped[str | None] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"), nullable=True)
    region_id: Mapped[int | None] = mapped_column(ForeignKey("regions.id"), nullable=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

