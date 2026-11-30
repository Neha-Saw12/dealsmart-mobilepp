"""Phase 5 price comparison.

Evidence rules (enforced here, covered by tests/test_pricing_regional.py):
* Data comes only from an APPROVED source with an unexpired licence. Creating and approving a source take two
  different people. Customers see a source's prices only if its licence allows display.
* An external listing is compared with a SKU only through a CONFIRMED match. Brand, unit dimension (mass, volume,
  count) and variant must agree. A pack-size difference is compared on unit price only. A different valid GTIN at the
  same pack size is not a match.
* An observation is evidence only while fresh (provider timestamp within the source's max_age_hours) and when its
  tax basis is known. Outdated, tax-unknown or unit-unknown offers are shown with the reason and never used for a claim.
* DealsMart is never labelled "cheapest". With current comparable evidence the claim is "lowest among the N verified
  sources checked", qualified by the time of the oldest observation used. Without that evidence no claim is made, and
  when a source is lower, that is shown.
"""
import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, has_permission
from app.models import (
    BranchCommerceSettings, Customer, ExternalPriceObservation, ExternalProduct, Location, MatchStatus, PriceSource, PriceWatch,
    Product, ProductMatch, Region, Sku, SkuPack, SkuPriceChange, SourceKind, SourceStatus, User,
)
from app.models.catalog import PriceChangeStatus
from app.models.common import utcnow
from app.services import audit, commerce, regions
from app.services.transfers import TransferError

CENT = Decimal("0.01")
UNITS = {  # unit -> (dimension, multiplier to the base unit: gram / millilitre / piece)
    "mg": ("mass", Decimal("0.001")), "g": ("mass", Decimal(1)), "gm": ("mass", Decimal(1)), "gms": ("mass", Decimal(1)),
    "gram": ("mass", Decimal(1)), "grams": ("mass", Decimal(1)), "kg": ("mass", Decimal(1000)), "kgs": ("mass", Decimal(1000)),
    "ml": ("volume", Decimal(1)), "l": ("volume", Decimal(1000)), "ltr": ("volume", Decimal(1000)), "litre": ("volume", Decimal(1000)),
    "liter": ("volume", Decimal(1000)), "pc": ("count", Decimal(1)), "pcs": ("count", Decimal(1)), "piece": ("count", Decimal(1)),
    "pieces": ("count", Decimal(1)), "unit": ("count", Decimal(1)), "units": ("count", Decimal(1)), "count": ("count", Decimal(1)),
    "nos": ("count", Decimal(1)),
}
BASIS = {"mass": (Decimal(1000), "per_kg"), "volume": (Decimal(1000), "per_litre"), "count": (Decimal(1), "per_piece")}
_TITLE_PACK = re.compile(r"(?:(\d+)\s*[x×]\s*)?(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|grams?|mg|ml|ltr|litre|liter|l|pcs|pc|pieces?)\b", re.I)
_STOP = {"the", "and", "with", "for", "of", "pack", "new", "pouch", "jar", "bottle", "box", "combo", "x"}


def money(v: Decimal) -> Decimal:
    return Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP)


def _require(user: User, perm: Perm) -> None:
    if not has_permission(user.role, perm):
        raise TransferError(403, "Insufficient permissions")


# --- normalization --------------------------------------------------------------------------------------------------------

def normalize_pack(net_quantity, unit: str | None, pack_count: int = 1) -> tuple[str, str, Decimal] | None:
    """(unit, dimension, base_quantity) or None when the quantity cannot be normalized."""
    if net_quantity is None or not unit:
        return None
    u = unit.strip().lower()
    if u not in UNITS or pack_count < 1:
        return None
    q = Decimal(str(net_quantity))
    if q <= 0:
        return None
    dim, mult = UNITS[u]
    return u, dim, (q * mult * pack_count).quantize(Decimal("0.001"))


def parse_title_pack(title: str) -> tuple[int, Decimal, str] | None:
    """'Aashirvaad Atta 2 x 5 kg' -> (2, 5, 'kg'). Only an unambiguous single quantity in the title is used."""
    found = _TITLE_PACK.findall(title or "")
    if len(found) != 1:
        return None
    count, qty, unit = found[0]
    return int(count or 1), Decimal(qty), unit.lower()


def unit_price(price: Decimal, dimension: str, base_quantity: Decimal) -> tuple[Decimal, str]:
    per, label = BASIS[dimension]
    return money(Decimal(price) / Decimal(base_quantity) * per), label


def _norm_brand(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").casefold())


def _tokens(s: str | None) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (s or "").casefold())
    return {w for w in words if len(w) > 1 and not w.isdigit() and w not in _STOP and w not in UNITS
            and not re.fullmatch(r"\d+(?:\.\d+)?(?:kg|g|gm|ml|l|ltr|pcs?)", w)}


def gtin_valid(code: str | None) -> bool:
    if not code or not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    digits = [int(c) for c in code]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits[:-1])))
    return (10 - total % 10) % 10 == digits[-1]


def _gtin14(code: str | None) -> str | None:
    return code.zfill(14) if gtin_valid(code) else None


# --- sources ---------------------------------------------------------------------------------------------------------------

def _source(db: Session, org_id: int, source_id: int, lock: bool = False) -> PriceSource:
    stmt = select(PriceSource).where(PriceSource.id == source_id, PriceSource.org_id == org_id)
    s = db.scalar(stmt.with_for_update() if lock else stmt)
    if s is None:
        raise TransferError(404, "Price source not found")
    return s


def create_source(db: Session, user: User, body: dict) -> PriceSource:
    _require(user, Perm.PRICING_MANAGE)
    from app.services.price_sources import ADAPTERS, validate_config
    kind = SourceKind(body["kind"])
    adapter = body["adapter"]
    if adapter not in ADAPTERS or ADAPTERS[adapter]["kind"] != kind:
        raise TransferError(422, f"Adapter {adapter!r} is not available for {kind.value} sources")
    if body["license_expires_at"] <= utcnow():
        raise TransferError(422, "The licence has already expired")
    validate_config(adapter, body.get("config") or {})
    s = PriceSource(org_id=user.org_id, code=body["code"].strip().upper(), name=body["name"].strip(), kind=kind, adapter=adapter,
                    config=body.get("config") or {}, license_reference=body["license_reference"].strip(),
                    license_expires_at=body["license_expires_at"], display_allowed=bool(body.get("display_allowed")),
                    max_age_hours=body.get("max_age_hours") or 24, prices_include_tax=body.get("prices_include_tax"),
                    status=SourceStatus.PENDING_APPROVAL, created_by=user.id)
    db.add(s)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "A price source with this code exists")
    audit.record(db, user, user.org_id, "price_source.created", "price_source", s.id, None,
                 {"code": s.code, "kind": kind.value, "adapter": adapter, "license_reference": s.license_reference})
    return s


def approve_source(db: Session, user: User, source_id: int, note: str) -> PriceSource:
    _require(user, Perm.PRICING_APPROVE)
    s = _source(db, user.org_id, source_id, lock=True)
    if s.created_by == user.id:
        raise TransferError(403, "A price source must be approved by someone other than its creator")
    if s.license_expires_at <= utcnow():
        raise TransferError(409, "The licence has expired; renew it before approving")
    if s.status == SourceStatus.APPROVED:
        return s
    s.status, s.status_reason, s.approved_by, s.approved_at = SourceStatus.APPROVED, note, user.id, utcnow()
    audit.record(db, user, user.org_id, "price_source.approved", "price_source", s.id, None, {"note": note})
    return s


def suspend_source(db: Session, user: User, source_id: int, reason: str) -> PriceSource:
    _require(user, Perm.PRICING_APPROVE)
    s = _source(db, user.org_id, source_id, lock=True)
    s.status, s.status_reason = SourceStatus.SUSPENDED, reason
    audit.record(db, user, user.org_id, "price_source.suspended", "price_source", s.id, None, {"reason": reason})
    return s


def source_usable(s: PriceSource, now: datetime | None = None) -> str | None:
    """Why data from this source may not be used right now (None = usable)."""
    if s.status != SourceStatus.APPROVED:
        return f"source is {s.status.value}"
    if s.license_expires_at <= (now or utcnow()):
        return "source licence expired"
    return None


# --- ingestion (both adapters end here) -------------------------------------------------------------------------------------

class FeedRow(BaseModel):
    external_id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=2, max_length=300)
    brand: str | None = Field(None, max_length=120)
    gtin: str | None = Field(None, max_length=14)
    pack_count: int = Field(1, ge=1, le=1000)
    net_quantity: Decimal | None = Field(None, gt=0)
    unit: str | None = Field(None, max_length=10)
    price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(min_length=3, max_length=3)
    tax_included: bool | None = None
    tax_rate_pct: Decimal | None = Field(None, ge=0, le=100)
    delivery_fee: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2)
    in_stock: bool | None = None
    region_code: str = "IN"
    postal_code: str | None = Field(None, pattern=r"^\d{6}$")
    observed_at: datetime
    provider_ref: str | None = Field(None, max_length=120)
    url: str | None = Field(None, max_length=500)

    @field_validator("observed_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("observed_at needs a timezone")
        return v


def ingest(db: Session, org_id: int, source: PriceSource, rows: list[dict], actor: User | None) -> dict:
    """Validate and store observations from an approved, licensed source. Idempotent per (listing, region, postal, time)."""
    why = source_usable(source)
    if why:
        raise TransferError(409, f"Data cannot be accepted: {why}")
    now = utcnow()
    out = {"accepted": 0, "duplicates": 0, "rejected": []}
    touched: set[int] = set()
    for i, raw in enumerate(rows):
        try:
            r = FeedRow.model_validate(raw)
        except ValidationError as e:
            out["rejected"].append({"index": i, "error": "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())[:300]})
            continue
        err = None
        if r.currency.upper() != settings.catalog_currency:
            err = f"currency must be {settings.catalog_currency}"
        elif r.observed_at > now + timedelta(minutes=5):
            err = "observed_at is in the future"
        region = regions.NATIONAL if r.region_code.upper() == regions.NATIONAL else regions.resolve(r.region_code)
        if err is None and region is None:
            err = f"unknown region_code {r.region_code!r}"
        if err is None and r.gtin and not gtin_valid(r.gtin):
            err = "gtin check digit is invalid"
        if err:
            out["rejected"].append({"index": i, "error": err, "external_id": r.external_id})
            continue
        ext = _upsert_listing(db, org_id, source, r, now)
        nid = db.execute(pg_insert(ExternalPriceObservation).values(
            org_id=org_id, source_id=source.id, external_product_id=ext.id, price=money(r.price), currency=r.currency.upper(),
            tax_included=r.tax_included, tax_rate_pct=r.tax_rate_pct, delivery_fee=r.delivery_fee, in_stock=r.in_stock,
            region_code=region, postal_code=r.postal_code or "", observed_at=r.observed_at, received_at=now, provider_ref=r.provider_ref,
        ).on_conflict_do_nothing(constraint="uq_external_price_obs").returning(ExternalPriceObservation.id)).scalar()
        if nid is None:
            out["duplicates"] += 1
        else:
            out["accepted"] += 1
            touched.add(ext.id)
    db.flush()
    out["undercut_alerts"] = _undercut_alerts(db, org_id, touched)
    audit.record(db, actor, org_id, "price_source.ingested", "price_source", source.id, None,
                 {k: (len(v) if isinstance(v, list) else v) for k, v in out.items()})
    return out


def _upsert_listing(db: Session, org_id: int, source: PriceSource, r: FeedRow, now: datetime) -> ExternalProduct:
    ext = db.scalar(select(ExternalProduct).where(ExternalProduct.source_id == source.id, ExternalProduct.external_id == r.external_id))
    count, qty, unit = r.pack_count, r.net_quantity, r.unit
    if qty is None or unit is None:
        parsed = parse_title_pack(r.title)
        if parsed:
            count, qty, unit = parsed
    norm = normalize_pack(qty, unit, count)
    values = dict(title=r.title, brand=r.brand, gtin=_gtin14(r.gtin), pack_count=count, net_quantity=qty, unit=norm[0] if norm else unit,
                  dimension=norm[1] if norm else None, base_quantity=norm[2] if norm else None, url=r.url, last_seen_at=now)
    if ext is None:
        ext = ExternalProduct(org_id=org_id, source_id=source.id, external_id=r.external_id, first_seen_at=now, **values)
        db.add(ext)
        db.flush()
        return ext
    pack_changed = (ext.dimension, ext.base_quantity) != (values["dimension"], values["base_quantity"]) or \
        _norm_brand(ext.brand) != _norm_brand(values["brand"]) or ext.gtin != values["gtin"]
    for k, v in values.items():
        setattr(ext, k, v)
    if pack_changed:   # the listing now describes something else: its matches must be reviewed again
        for m in db.scalars(select(ProductMatch).where(ProductMatch.external_product_id == ext.id,
                                                       ProductMatch.status == MatchStatus.CONFIRMED)):
            m.status, m.decision_note, m.decided_by, m.decided_at = MatchStatus.SUGGESTED, "listing changed: re-review", None, now
    return ext


def sync_source(db: Session, user: User | None, org_id: int, source_id: int) -> dict:
    """Pull from a provider API through its adapter (licensed feeds are pushed instead)."""
    if user is not None:
        _require(user, Perm.PRICING_MANAGE)
    from app.services.price_sources import ADAPTERS
    s = _source(db, org_id, source_id, lock=True)
    why = source_usable(s)
    if why:
        raise TransferError(409, f"Cannot sync: {why}")
    pull = ADAPTERS[s.adapter]["pull"]
    if pull is None:
        raise TransferError(409, "This source delivers a licensed feed; it is not pulled")
    rows = pull(s)
    out = ingest(db, org_id, s, rows, user)
    s.last_sync_at, s.last_sync_result = utcnow(), {"accepted": out["accepted"], "duplicates": out["duplicates"],
                                                   "rejected": len(out["rejected"])}
    return out


# --- matching ----------------------------------------------------------------------------------------------------------------

def set_pack(db: Session, user: User, sku_id: int, body: dict) -> SkuPack:
    _require(user, Perm.CATALOG_WRITE)
    from app.services.catalog import owned
    sku = owned(db, Sku, sku_id, user.org_id, "SKU")
    norm = normalize_pack(body["net_quantity"], body["unit"], body.get("pack_count") or 1)
    if norm is None:
        raise TransferError(422, f"Unsupported unit {body['unit']!r}; use one of {', '.join(sorted(UNITS))}")
    p = db.scalar(select(SkuPack).where(SkuPack.sku_id == sku.id).with_for_update())
    changed = p is not None and (p.dimension, p.base_quantity, _norm_brand(p.brand)) != (norm[1], norm[2], _norm_brand(body["brand"]))
    if p is None:
        p = SkuPack(org_id=user.org_id, sku_id=sku.id, updated_by=user.id)
        db.add(p)
    p.brand, p.variant, p.pack_count, p.net_quantity = body["brand"].strip(), (body.get("variant") or None), body.get("pack_count") or 1, \
        Decimal(str(body["net_quantity"]))
    p.unit, p.dimension, p.base_quantity, p.updated_by = norm[0], norm[1], norm[2], user.id
    if changed:   # confirmed comparisons were made for the old pack
        for m in db.scalars(select(ProductMatch).where(ProductMatch.sku_id == sku.id, ProductMatch.status == MatchStatus.CONFIRMED)):
            m.status, m.decision_note, m.decided_by, m.decided_at = MatchStatus.SUGGESTED, "SKU pack changed: re-review", None, utcnow()
    db.flush()
    audit.record(db, user, user.org_id, "sku.pack_set", "sku", sku.id, None,
                 {"brand": p.brand, "variant": p.variant, "pack_count": p.pack_count, "net_quantity": str(p.net_quantity), "unit": p.unit})
    return p


def evaluate(sku: Sku, product: Product, pack: SkuPack, ext: ExternalProduct) -> dict:
    """Decide whether an external listing is the same product as a SKU (pure: no database access)."""
    if ext.dimension is None or ext.base_quantity is None:
        return {"match": False, "reason": "external pack size unknown"}
    g_ours, g_ext = _gtin14(sku.barcode), ext.gtin
    same_pack = Decimal(ext.base_quantity) == Decimal(pack.base_quantity)
    if ext.dimension != pack.dimension:
        return {"match": False, "reason": f"unit mismatch ({pack.dimension} vs {ext.dimension})"}
    brand_ext = _norm_brand(ext.brand)
    if brand_ext and brand_ext != _norm_brand(pack.brand):
        return {"match": False, "reason": f"brand mismatch ({pack.brand} vs {ext.brand})"}
    if not brand_ext and _norm_brand(pack.brand) not in {_norm_brand(t) for t in re.findall(r"\w+", ext.title)} \
            and _norm_brand(pack.brand) not in _norm_brand(ext.title):
        return {"match": False, "reason": "brand not stated by the listing"}
    if g_ours and g_ext:
        if g_ours == g_ext:
            if not same_pack:
                return {"match": True, "method": "gtin", "score": Decimal("0.9000"), "pack_relation": "different_pack",
                        "auto_confirm": False, "reasons": {"gtin": "identical", "warning": "identical GTIN but different pack size"}}
            return {"match": True, "method": "gtin", "score": Decimal("1.0000"), "pack_relation": "same_pack", "auto_confirm": True,
                    "reasons": {"gtin": "identical", "brand": "same", "pack": "same"}}
        if same_pack:
            return {"match": False, "reason": "different GTIN for the same pack size (a different product or variant)"}
    brand_tokens = _tokens(pack.brand)
    ours = _tokens(f"{product.name} {pack.variant or ''}") - brand_tokens
    theirs = _tokens(ext.title) - brand_tokens
    if pack.variant and not _tokens(pack.variant) <= theirs:
        return {"match": False, "reason": f"variant {pack.variant!r} not in the listing title"}
    if not ours or not theirs:
        return {"match": False, "reason": "not enough descriptive words to compare"}
    jacc = Decimal(len(ours & theirs)) / Decimal(len(ours | theirs))
    if jacc < Decimal("0.5"):
        return {"match": False, "reason": f"names differ (similarity {jacc:.2f})"}
    score = (jacc * Decimal("0.7") + (Decimal("0.3") if same_pack else Decimal("0.1"))).quantize(Decimal("0.0001"))
    return {"match": True, "method": "attributes", "score": score, "pack_relation": "same_pack" if same_pack else "different_pack",
            "auto_confirm": False, "reasons": {"brand": "same", "name_similarity": str(jacc.quantize(Decimal("0.01"))),
                                               "pack": "same" if same_pack else f"{ext.base_quantity} vs {pack.base_quantity}"}}


def suggest_matches(db: Session, user: User, sku_id: int | None = None, source_id: int | None = None) -> dict:
    """Run matching for one SKU (against every usable source) or one source (against every SKU with pack data)."""
    _require(user, Perm.PRICING_MANAGE)
    packs = select(SkuPack, Sku, Product).join(Sku, Sku.id == SkuPack.sku_id).join(Product, Product.id == Sku.product_id).where(
        SkuPack.org_id == user.org_id)
    if sku_id is not None:
        packs = packs.where(SkuPack.sku_id == sku_id)
    pack_rows = db.execute(packs).all()
    if sku_id is not None and not pack_rows:
        raise TransferError(409, "Set the SKU's brand and pack size before matching")
    exts = select(ExternalProduct, PriceSource).join(PriceSource, PriceSource.id == ExternalProduct.source_id).where(
        ExternalProduct.org_id == user.org_id, PriceSource.status == SourceStatus.APPROVED)
    if source_id is not None:
        exts = exts.where(ExternalProduct.source_id == source_id)
    ext_rows = db.execute(exts).all()
    existing = {(m.sku_id, m.external_product_id): m for m in db.scalars(select(ProductMatch).where(ProductMatch.org_id == user.org_id))}
    out = {"evaluated": 0, "suggested": 0, "auto_confirmed": 0, "skipped_rejected": 0}
    for pack, sku, product in pack_rows:
        for ext, _src in ext_rows:
            out["evaluated"] += 1
            ev = evaluate(sku, product, pack, ext)
            m = existing.get((sku.id, ext.id))
            if m is not None and m.status != MatchStatus.SUGGESTED:   # a person already decided this pair
                out["skipped_rejected"] += m.status == MatchStatus.REJECTED
                continue
            if not ev["match"]:
                if m is not None:      # an earlier suggestion no longer holds
                    m.status, m.decision_note, m.decided_at = MatchStatus.REJECTED, f"auto: {ev['reason']}"[:300], utcnow()
                continue
            if m is None:
                m = ProductMatch(org_id=user.org_id, sku_id=sku.id, external_product_id=ext.id)
                db.add(m)
            m.method, m.score, m.pack_relation, m.reasons = ev["method"], ev["score"], ev["pack_relation"], ev["reasons"]
            if ev["auto_confirm"] and not _confirmed_elsewhere(db, ext.id, sku.id):
                m.status, m.decided_at, m.decision_note = MatchStatus.CONFIRMED, utcnow(), "auto: identical GTIN, brand and pack"
                out["auto_confirmed"] += 1
            else:
                out["suggested"] += 1
            db.flush()
    return out


def _confirmed_elsewhere(db: Session, external_product_id: int, sku_id: int) -> bool:
    return db.scalar(select(func.count()).select_from(ProductMatch).where(
        ProductMatch.external_product_id == external_product_id, ProductMatch.status == MatchStatus.CONFIRMED,
        ProductMatch.sku_id != sku_id)) > 0


def decide_match(db: Session, user: User, match_id: int, confirm: bool, note: str) -> ProductMatch:
    _require(user, Perm.PRICING_MANAGE)
    m = db.scalar(select(ProductMatch).where(ProductMatch.id == match_id, ProductMatch.org_id == user.org_id).with_for_update())
    if m is None:
        raise TransferError(404, "Match not found")
    if confirm:
        sku, ext = db.get(Sku, m.sku_id), db.get(ExternalProduct, m.external_product_id)
        pack = db.scalar(select(SkuPack).where(SkuPack.sku_id == sku.id))
        ev = evaluate(sku, db.get(Product, sku.product_id), pack, ext) if pack else {"match": False, "reason": "SKU pack size missing"}
        if not ev["match"]:   # a person cannot override a hard mismatch (brand / unit / GTIN / variant)
            raise TransferError(409, f"Cannot confirm: {ev['reason']}")
        if _confirmed_elsewhere(db, ext.id, sku.id):
            raise TransferError(409, "This listing is already confirmed as another SKU")
        m.pack_relation = ev["pack_relation"]
    m.status = MatchStatus.CONFIRMED if confirm else MatchStatus.REJECTED
    m.decided_by, m.decided_at, m.decision_note = user.id, utcnow(), note
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "This listing is already confirmed as another SKU")
    audit.record(db, user, user.org_id, "price_match.confirmed" if confirm else "price_match.rejected", "product_match", m.id, None,
                 {"sku_id": m.sku_id, "external_product_id": m.external_product_id, "note": note})
    return m


# --- comparison ----------------------------------------------------------------------------------------------------------------

def location_region(db: Session, loc: Location) -> str | None:
    r = db.get(Region, loc.region_id)
    return regions.resolve(r.state) if r else None


def _latest_observation(db: Session, ext_id: int, region: str | None, postal_code: str | None) -> ExternalPriceObservation | None:
    """Most specific evidence available for the customer's area: their postal code, their state, then national."""
    tiers = []
    if postal_code:
        tiers.append(ExternalPriceObservation.postal_code == postal_code)
    if region:
        tiers.append((ExternalPriceObservation.region_code == region) & (ExternalPriceObservation.postal_code == ""))
    tiers.append((ExternalPriceObservation.region_code == regions.NATIONAL) & (ExternalPriceObservation.postal_code == ""))
    for cond in tiers:
        o = db.scalar(select(ExternalPriceObservation).where(ExternalPriceObservation.external_product_id == ext_id, cond)
                      .order_by(ExternalPriceObservation.observed_at.desc(), ExternalPriceObservation.id.desc()).limit(1))
        if o is not None:
            return o
    return None


def _ours(db: Session, org_id: int, sku: Sku, product: Product, pack: SkuPack | None, loc: Location, s: BranchCommerceSettings,
          postal_code: str | None) -> dict:
    rate = Decimal(product.tax_rate_pct) / 100
    price_incl = money(Decimal(sku.price)) if s.prices_include_tax else money(Decimal(sku.price) * (1 + rate))
    avail = commerce.availability(db, loc.id, [sku.id]).get(sku.id, 0)
    fee = None
    if postal_code and s.delivery_enabled and s.delivery_fee is not None and postal_code in (s.serviceable_postal_codes or []):
        fee = money(Decimal(s.delivery_fee))
    out = {"seller": "DealsMart", "location_id": loc.id, "location_name": loc.name, "sku_id": sku.id, "price_incl_tax": price_incl,
           "price_basis": "incl_tax", "availability": commerce.stock_label(avail), "delivery_fee": fee,
           "delivery": "served" if fee is not None else ("not_served" if postal_code else "unknown"),
           "pack": None, "unit_price": None, "unit_price_basis": None, "as_of": utcnow()}
    if pack is not None:
        out["pack"] = {"brand": pack.brand, "variant": pack.variant, "pack_count": pack.pack_count, "net_quantity": pack.net_quantity,
                       "unit": pack.unit, "base_quantity": pack.base_quantity, "dimension": pack.dimension}
        out["unit_price"], out["unit_price_basis"] = unit_price(price_incl, pack.dimension, pack.base_quantity)
    return out


def compare(db: Session, org_id: int, sku_id: int, location_id: int, postal_code: str | None = None,
            audience: str = "customer", now: datetime | None = None) -> dict:
    now = now or utcnow()
    row = db.execute(commerce.sellable_skus_stmt(org_id).where(Sku.id == sku_id)).first()
    if row is None:
        raise TransferError(404, "Product not found")
    sku, product = row
    loc, s = commerce.sellable_branch(db, org_id, location_id)
    region = location_region(db, loc)
    pack = db.scalar(select(SkuPack).where(SkuPack.sku_id == sku.id))
    ours = _ours(db, org_id, sku, product, pack, loc, s, postal_code)
    offers = []
    q = select(ProductMatch, ExternalProduct, PriceSource).join(ExternalProduct, ExternalProduct.id == ProductMatch.external_product_id) \
        .join(PriceSource, PriceSource.id == ExternalProduct.source_id).where(
            ProductMatch.org_id == org_id, ProductMatch.sku_id == sku.id, ProductMatch.status == MatchStatus.CONFIRMED)
    for m, ext, src in db.execute(q.order_by(PriceSource.name, ExternalProduct.id)).all():
        if source_usable(src, now) or (audience == "customer" and not src.display_allowed):
            continue
        o = _latest_observation(db, ext.id, region, postal_code)
        if o is None:
            continue
        offers.append(_offer(ours, pack, m, ext, src, o, now))
    return {"sku_id": sku.id, "product_id": product.id, "product_name": product.name, "region_code": region,
            "postal_code": postal_code, "dealsmart": ours, "offers": offers, **_verdict(ours, offers, now)}


def _offer(ours: dict, pack: SkuPack | None, m: ProductMatch, ext: ExternalProduct, src: PriceSource,
           o: ExternalPriceObservation, now: datetime) -> dict:
    age_h = (now - o.observed_at).total_seconds() / 3600
    tax_included = o.tax_included if o.tax_included is not None else src.prices_include_tax
    issues = []
    if age_h > src.max_age_hours:
        issues.append("outdated")
    if tax_included is True:
        price_incl = money(o.price)
    elif tax_included is False and o.tax_rate_pct is not None:
        price_incl = money(Decimal(o.price) * (1 + Decimal(o.tax_rate_pct) / 100))
    else:
        price_incl = None
        issues.append("tax_basis_unknown")
    up = None
    if price_incl is not None and ext.dimension and ext.base_quantity:
        up, _ = unit_price(price_incl, ext.dimension, ext.base_quantity)
    if pack is None or up is None:
        issues.append("unit_price_unavailable")
    if o.in_stock is False:
        issues.append("out_of_stock_at_source")
    landed = money(price_incl + o.delivery_fee) if price_incl is not None and o.delivery_fee is not None else None
    return {"source": src.name, "source_code": src.code, "listing_title": ext.title, "pack_relation": m.pack_relation,
            "pack": {"pack_count": ext.pack_count, "net_quantity": ext.net_quantity, "unit": ext.unit},
            "price": money(o.price), "price_incl_tax": price_incl, "unit_price": up, "unit_price_basis": ours["unit_price_basis"],
            "delivery_fee": o.delivery_fee, "delivered_price": landed, "in_stock": o.in_stock,
            "observed_at": o.observed_at, "age_hours": round(age_h, 1), "fresh": "outdated" not in issues,
            "region_code": o.region_code, "postal_code": o.postal_code or None,
            "comparable": not issues, "issues": issues}


def _verdict(ours: dict, offers: list[dict], now: datetime) -> dict:
    usable = [o for o in offers if o["comparable"]]
    base = {"verified_sources": len(usable), "excluded_offers": len(offers) - len(usable), "claim": None, "claim_text": None,
            "evidence_as_of": min((o["observed_at"] for o in usable), default=None),
            "savings": None, "delivered_comparison": None}
    if ours["unit_price"] is None:
        return {**base, "verdict": "no_verified_comparison", "claim_text": "No comparison: pack size not recorded for this item"}
    if not usable:
        return {**base, "verdict": "no_verified_comparison", "claim_text": "No current verified prices from other sources"}
    if ours["availability"] == "out_of_stock":
        return {**base, "verdict": "dealsmart_unavailable", "claim_text": "Out of stock at this store"}
    best = min(usable, key=lambda o: o["unit_price"])
    oldest = min(o["observed_at"] for o in usable)
    since = f"oldest price used observed {oldest.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC"
    n = len(usable)
    if ours["unit_price"] < best["unit_price"]:
        verdict, claim = "lowest_among_checked", f"Lowest unit price among {n} verified source{'s' if n > 1 else ''} checked ({since})"
    elif ours["unit_price"] == best["unit_price"]:
        verdict, claim = "equal_lowest_among_checked", f"Same unit price as the lowest of {n} verified source{'s' if n > 1 else ''} ({since})"
    else:
        verdict, claim = "lower_price_elsewhere", f"{best['source']} lists a lower unit price ({since})"
    savings = None
    if verdict == "lowest_among_checked":
        # what the same quantity costs at the next-lowest source, scaled to our pack
        scale = Decimal(ours["pack"]["base_quantity"]) / BASIS[ours["pack"]["dimension"]][0]
        equiv = money(best["unit_price"] * scale)
        amount = money(equiv - ours["price_incl_tax"])
        if amount > 0:
            savings = {"amount": amount, "percent": float((amount / equiv * 100).quantize(Decimal("0.1"))), "versus": best["source"],
                       "basis": "same quantity, tax included, excluding delivery"}
    delivered = None
    if ours["delivery_fee"] is not None:
        both = [o for o in usable if o["delivered_price"] is not None and o["pack_relation"] == "same_pack"]
        if both:
            ours_landed = money(ours["price_incl_tax"] + ours["delivery_fee"])
            lowest = min(both, key=lambda o: o["delivered_price"])
            delivered = {"dealsmart_delivered_price": ours_landed, "lowest_other_delivered_price": lowest["delivered_price"],
                         "lowest_other_source": lowest["source"], "sources_with_known_fee": len(both),
                         "dealsmart_is_lowest": ours_landed < lowest["delivered_price"]}
    return {**base, "verdict": verdict, "claim": verdict, "claim_text": claim, "savings": savings, "delivered_comparison": delivered}


def best_deal(db: Session, org_id: int, product_id: int, location_id: int) -> dict:
    """The best-value DealsMart pack of a product at a store: lowest tax-inclusive unit price among in-stock SKUs."""
    loc, s = commerce.sellable_branch(db, org_id, location_id)
    rows = db.execute(commerce.sellable_skus_stmt(org_id).where(Product.id == product_id).order_by(Sku.id)).all()
    if not rows:
        raise TransferError(404, "Product not found")
    packs = {p.sku_id: p for p in db.scalars(select(SkuPack).where(SkuPack.sku_id.in_([sk.id for sk, _ in rows])))}
    items = [_ours(db, org_id, sku, prod, packs.get(sku.id), loc, s, None) for sku, prod in rows]
    for it, (sku, _p) in zip(items, rows, strict=True):
        it["sku_code"] = sku.code
        it["attributes"] = sku.attributes
    candidates = [i for i in items if i["availability"] == "available" and i["unit_price"] is not None]
    dims = {packs[i["sku_id"]].dimension for i in candidates}
    best = None
    if len(candidates) >= 2 and len(dims) == 1:
        best = min(candidates, key=lambda i: (i["unit_price"], i["price_incl_tax"]))
    return {"product_id": product_id, "location_id": loc.id, "skus": items,
            "best_value_sku_id": best["sku_id"] if best else None,
            "note": None if best else "Best value needs at least two in-stock packs with recorded sizes"}


def price_history(db: Session, user: User, sku_id: int, days: int = 90) -> dict:
    _require(user, Perm.PRICING_READ)
    from app.services.catalog import owned
    sku = owned(db, Sku, sku_id, user.org_id, "SKU")
    since = utcnow() - timedelta(days=days)
    ours = [{"price": c.new_price, "previous": c.old_price, "applied_at": c.applied_at, "source": c.source}
            for c in db.scalars(select(SkuPriceChange).where(SkuPriceChange.sku_id == sku.id, SkuPriceChange.status == PriceChangeStatus.APPLIED,
                                                             SkuPriceChange.applied_at >= since).order_by(SkuPriceChange.applied_at))]
    external = []
    for m, ext, src in db.execute(select(ProductMatch, ExternalProduct, PriceSource)
                                  .join(ExternalProduct, ExternalProduct.id == ProductMatch.external_product_id)
                                  .join(PriceSource, PriceSource.id == ExternalProduct.source_id)
                                  .where(ProductMatch.sku_id == sku.id, ProductMatch.status == MatchStatus.CONFIRMED)).all():
        obs = db.scalars(select(ExternalPriceObservation).where(ExternalPriceObservation.external_product_id == ext.id,
                                                               ExternalPriceObservation.observed_at >= since)
                         .order_by(ExternalPriceObservation.observed_at)).all()
        external.append({"source": src.name, "listing_title": ext.title, "pack_relation": m.pack_relation,
                         "observations": [{"price": o.price, "tax_included": o.tax_included, "delivery_fee": o.delivery_fee,
                                           "in_stock": o.in_stock, "region_code": o.region_code, "postal_code": o.postal_code or None,
                                           "observed_at": o.observed_at} for o in obs]})
    return {"sku_id": sku.id, "current_price": sku.price, "dealsmart": ours, "external": external}


# --- alerts -------------------------------------------------------------------------------------------------------------------

def _undercut_alerts(db: Session, org_id: int, ext_ids: set[int]) -> int:
    """Staff in-app alert when fresh, comparable evidence shows a source below our unit price by the configured margin."""
    if not ext_ids:
        return 0
    from app.services.alerts import _insert_notification
    n = 0
    pairs = db.execute(select(ProductMatch.sku_id, ExternalProduct.id).join(ExternalProduct, ExternalProduct.id == ProductMatch.external_product_id)
                       .where(ProductMatch.external_product_id.in_(ext_ids), ProductMatch.status == MatchStatus.CONFIRMED)).all()
    branches = db.scalars(commerce.sellable_branches(db, org_id)).all()
    users = [u for u in db.scalars(select(User).where(User.org_id == org_id, User.is_active.is_(True)))
             if has_permission(u.role, Perm.PRICING_MANAGE)]
    threshold = Decimal(str(settings.price_undercut_alert_pct))
    for sku_id, _ext_id in pairs:
        for loc in branches:
            try:
                c = compare(db, org_id, sku_id, loc.id, audience="staff")
            except TransferError:
                continue
            if c["verdict"] != "lower_price_elsewhere":
                continue
            best = min((o for o in c["offers"] if o["comparable"]), key=lambda o: o["unit_price"])
            gap = (c["dealsmart"]["unit_price"] - best["unit_price"]) / c["dealsmart"]["unit_price"] * 100
            if gap < threshold:
                continue
            for u in users:
                scope = accessible_location_ids(db, u)
                if scope is not None and loc.id not in scope:
                    continue
                _insert_notification(db, u.id, org_id=org_id, kind="pricing.undercut", severity="warning",
                                     title=f"Lower price at {best['source']}: {c['product_name']}"[:200],
                                     body=(f"{best['source']} lists {best['unit_price']} {best['unit_price_basis']} (observed "
                                           f"{best['observed_at']:%d %b %H:%M}); {loc.name} sells at {c['dealsmart']['unit_price']}.")[:1000],
                                     location_id=loc.id, alert_id=None,
                                     dedup_key=f"undercut:{sku_id}:{loc.id}:{best['source_code']}:{best['observed_at']:%Y%m%d%H%M}"[:200])
                n += 1
    return n


def watch(db: Session, c: Customer, sku_id: int) -> PriceWatch:
    row = db.execute(commerce.sellable_skus_stmt(c.org_id).where(Sku.id == sku_id)).first()
    if row is None:
        raise TransferError(404, "Product not found")
    w = db.scalar(select(PriceWatch).where(PriceWatch.customer_id == c.id, PriceWatch.sku_id == sku_id))
    if w is None:
        if db.scalar(select(func.count()).select_from(PriceWatch).where(PriceWatch.customer_id == c.id)) >= 100:
            raise TransferError(409, "You can watch up to 100 items")
        w = PriceWatch(org_id=c.org_id, customer_id=c.id, sku_id=sku_id, price_at_watch=row[0].price)
        db.add(w)
        db.flush()
    return w


def unwatch(db: Session, c: Customer, sku_id: int) -> None:
    w = db.scalar(select(PriceWatch).where(PriceWatch.customer_id == c.id, PriceWatch.sku_id == sku_id))
    if w is None:
        raise TransferError(404, "Not watching this item")
    db.delete(w)


def on_price_applied(db: Session, sku: Sku, old: Decimal | None, new: Decimal, change_id: int) -> int:
    """Called by catalog when a DealsMart price takes effect: tell watchers about a drop below what they last saw."""
    from app.services.customer_notifications import notify
    if old is None or new >= old:
        return 0
    product = db.get(Product, sku.product_id)
    n = 0
    for w in db.scalars(select(PriceWatch).where(PriceWatch.sku_id == sku.id, PriceWatch.price_at_watch > new).with_for_update()):
        notify(db, w.org_id, w.customer_id, "price.dropped", "Price drop",
               f"{product.name} ({sku.code}) is now {settings.catalog_currency} {money(new)} (was {money(w.price_at_watch)}).",
               {"sku_id": sku.id, "product_id": product.id, "price": str(money(new)), "previous": str(money(w.price_at_watch))},
               f"price-drop:{w.id}:{change_id}")
        w.price_at_watch = new
        n += 1
    return n
