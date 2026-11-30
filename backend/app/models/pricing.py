"""Phase 5: price comparison across approved commerce sources.

Competitor prices enter the system only from an approved `PriceSource`: an authorized provider API or a licensed feed,
each carrying its licence reference and expiry and approved by a second person. Nothing is scraped and nothing is
typed in by hand. Every observation is immutable (`external_price_observations` is append-only) and keeps the
provider's own timestamp, so freshness is always provable. A competitor listing is compared with a DealsMart SKU only
through a confirmed `ProductMatch`. Customer-facing claims are computed from fresh, tax-comparable evidence at request
time and never stored as a label.
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class SourceKind(StrEnum):
    PROVIDER_API = "provider_api"      # authorized API of a price provider / marketplace partner (pulled by an adapter)
    LICENSED_FEED = "licensed_feed"    # licensed data feed delivered to us (pushed into /pricing/sources/{id}/feed)


class SourceStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SUSPENDED = "suspended"


class PriceSource(TimestampMixin, Base):
    __tablename__ = "price_sources"
    __table_args__ = (UniqueConstraint("org_id", "code", name="uq_price_source_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[SourceKind] = mapped_column(_enum(SourceKind, 20))
    adapter: Mapped[str] = mapped_column(String(30))                  # services.price_sources.ADAPTERS key
    config: Mapped[dict] = mapped_column(JSON, default=dict)          # adapter settings; secrets only as env-var *names*
    license_reference: Mapped[str] = mapped_column(String(300))       # contract / licence / API terms reference
    license_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    display_allowed: Mapped[bool] = mapped_column(Boolean, default=False)   # licence permits showing prices to customers
    max_age_hours: Mapped[int] = mapped_column(Integer, default=24)          # older observations are "outdated"
    prices_include_tax: Mapped[bool | None] = mapped_column(Boolean)         # None = unknown unless each row says so
    status: Mapped[SourceStatus] = mapped_column(_enum(SourceStatus, 20), default=SourceStatus.PENDING_APPROVAL)
    status_reason: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_result: Mapped[dict] = mapped_column(JSON, default=dict)


class ExternalProduct(Base):
    """A listing at a source, as the source describes it (title / brand / pack), normalized for matching."""
    __tablename__ = "external_products"
    __table_args__ = (UniqueConstraint("source_id", "external_id", name="uq_external_product"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("price_sources.id"), index=True)
    external_id: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(String(300))
    brand: Mapped[str | None] = mapped_column(String(120))
    gtin: Mapped[str | None] = mapped_column(String(14))
    pack_count: Mapped[int] = mapped_column(Integer, default=1)
    net_quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    unit: Mapped[str | None] = mapped_column(String(10))
    dimension: Mapped[str | None] = mapped_column(String(10))           # mass | volume | count (None = unparseable)
    base_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 3))  # total grams / millilitres / pieces
    url: Mapped[str | None] = mapped_column(String(500))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MatchStatus(StrEnum):
    SUGGESTED = "suggested"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class ProductMatch(Base):
    """DealsMart SKU <-> external listing. Only CONFIRMED matches are compared; an external listing is confirmed to at
    most one SKU. Auto-confirmation only for an identical valid GTIN with the same brand and pack; everything else is a
    suggestion a catalog / pricing user must confirm."""
    __tablename__ = "product_matches"
    __table_args__ = (
        UniqueConstraint("sku_id", "external_product_id", name="uq_product_match_pair"),
        Index("uq_product_match_confirmed_external", "external_product_id", unique=True,
              postgresql_where=text("status = 'CONFIRMED'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    external_product_id: Mapped[int] = mapped_column(ForeignKey("external_products.id"), index=True)
    status: Mapped[MatchStatus] = mapped_column(_enum(MatchStatus, 20), default=MatchStatus.SUGGESTED)
    method: Mapped[str] = mapped_column(String(20))                  # gtin | attributes
    score: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    pack_relation: Mapped[str] = mapped_column(String(20))           # same_pack | different_pack
    reasons: Mapped[dict] = mapped_column(JSON, default=dict)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExternalPriceObservation(Base):
    """One price as reported by a source at `observed_at` (append-only: price history is never rewritten)."""
    __tablename__ = "external_price_observations"
    __table_args__ = (
        UniqueConstraint("source_id", "external_product_id", "region_code", "postal_code", "observed_at", name="uq_external_price_obs"),
        Index("ix_external_price_latest", "external_product_id", "observed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("price_sources.id"))
    external_product_id: Mapped[int] = mapped_column(ForeignKey("external_products.id"))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3))
    tax_included: Mapped[bool | None] = mapped_column(Boolean)
    tax_rate_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    delivery_fee: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))   # None = not known
    in_stock: Mapped[bool | None] = mapped_column(Boolean)                 # None = not known
    region_code: Mapped[str] = mapped_column(String(10), default="IN")     # IN = national, else a state code (IN-TG)
    postal_code: Mapped[str] = mapped_column(String(12), default="")       # "" = not postal-code specific
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # the provider's timestamp
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    provider_ref: Mapped[str | None] = mapped_column(String(120))


class SkuPack(Base):
    """Brand / variant / net quantity of a DealsMart SKU (the canonical basis for matching and unit prices)."""
    __tablename__ = "sku_packs"

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), unique=True)
    brand: Mapped[str] = mapped_column(String(120))
    variant: Mapped[str | None] = mapped_column(String(120))
    pack_count: Mapped[int] = mapped_column(Integer, default=1)
    net_quantity: Mapped[Decimal] = mapped_column(Numeric(12, 3))
    unit: Mapped[str] = mapped_column(String(10))
    dimension: Mapped[str] = mapped_column(String(10))
    base_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3))
    updated_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PriceWatch(Base):
    """A customer asked to be told when the DealsMart price of a SKU drops (our own price only)."""
    __tablename__ = "price_watches"
    __table_args__ = (UniqueConstraint("customer_id", "sku_id", name="uq_price_watch"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"), index=True)
    price_at_watch: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
