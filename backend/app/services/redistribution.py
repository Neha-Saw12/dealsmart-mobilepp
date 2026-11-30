"""Phase 4: deterministic, explainable stock redistribution recommendations. No forecasting.

Inputs are only real data: balances, the shared capacity engine, and configured stock levels
(`stock_level_settings`: reorder point / max level per location and SKU).

For a source godown S (regenerated every time S is evaluated):
  * Surplus of a SKU at S = the larger of
      - excess over S's configured max_level (on_hand - max_level), and
      - when S is at/above its warning threshold, the units needed to bring projected occupancy
        back below that threshold,
    capped by *available* stock (on_hand - reserved). Reserved / in-transit stock is never offered.
  * A destination D qualifies when it is another active location of the same organization, its occupancy
    is known, the SKU is measurable in D's unit, and D stays strictly below ITS warning threshold after the move
    (never pushes a godown into WARNING / CRITICAL).
  * CONFIGURED_DEMAND: D's stock position (available + in transit + approved inbound) is below its reorder point.
    Quantity is limited by the deficit (up to max_level, or the reorder point).
  * CAPACITY_BASED: no demand signal exists; only offered when S is over its warning threshold, only to
    godowns, and labelled as capacity relief (not demand-optimised).
  * Excess-only surplus (S under threshold) is recommended only where configured demand exists.
Recommendations never move stock: accepting one creates a normal Phase 3 transfer *request*.
"""
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import accessible_location_ids
from app.models import (
    InventoryBalance, Location, LocationType, Region, RecommendationBasis, RecommendationStatus,
    RedistributionRecommendation, Sku, StockLevelSetting, StockTransfer, StockTransferItem, User,
)
from app.models.common import utcnow
from app.services import audit, capacity
from app.services import transfers as transfer_svc
from app.services.transfers import TransferError

MAX_PER_SOURCE = 20


def _max_q(limit: int, ok) -> int:
    """Largest q in [0, limit] with ok(q) true, for monotone ok (ok(0) is true)."""
    lo, hi = 0, limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if ok(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def _min_q(limit: int, ok) -> int | None:
    """Smallest q in [1, limit] with ok(q) true, for monotone ok; None if none."""
    if limit < 1 or not ok(limit):
        return None
    lo, hi = 1, limit
    while lo < hi:
        mid = (lo + hi) // 2
        if ok(mid):
            hi = mid
        else:
            lo = mid + 1
    return lo


def warning_room(loc: Location, occ: capacity.Occupancy) -> Decimal | None:
    """Capacity a location can still take while staying strictly below its warning threshold."""
    if not occ.known:
        return None
    return occ.total * loc.alert_threshold_pct / 100 - occ.projected


def fits_below_warning(req: Decimal | None, room: Decimal | None) -> bool:
    return req is not None and room is not None and req < room


@dataclass
class _Dest:
    loc: Location
    occ: capacity.Occupancy
    room: Decimal


def _inbound_approved(db: Session, loc_id: int, sku_id: int) -> int:
    rows = db.scalars(select(StockTransferItem.approved_quantity).join(StockTransfer).where(
        StockTransfer.destination_location_id == loc_id, StockTransferItem.sku_id == sku_id,
        StockTransfer.status.in_(capacity.CAPACITY_HOLDING_STATUSES))).all()
    return sum(q or 0 for q in rows)


def _position(db: Session, loc_id: int, sku_id: int) -> int:
    bal = db.scalar(select(InventoryBalance).where(InventoryBalance.location_id == loc_id,
                                                   InventoryBalance.sku_id == sku_id))
    have = (bal.on_hand - bal.reserved + bal.in_transit) if bal else 0
    return have + _inbound_approved(db, loc_id, sku_id)


def _dest_pool(db: Session, src: Location) -> list[_Dest]:
    out = []
    for loc in db.scalars(select(Location).where(Location.org_id == src.org_id, Location.id != src.id,
                                                 Location.is_active).order_by(Location.id)):
        occ = capacity.occupancy(db, loc)
        room = warning_room(loc, occ)
        if room is not None and room > 0:
            out.append(_Dest(loc, occ, room))
    return out


def _candidates(db: Session, src: Location, occ: capacity.Occupancy) -> list[dict]:
    if not occ.known:
        return []
    warn_level = occ.total * src.alert_threshold_pct / 100
    relief_needed = occ.projected - warn_level  # > 0 ... need projected strictly below the warning line
    over = relief_needed >= 0
    levels = {s.sku_id: s for s in db.scalars(select(StockLevelSetting).where(StockLevelSetting.location_id == src.id))}
    balances = db.execute(select(Sku, InventoryBalance).join(InventoryBalance, InventoryBalance.sku_id == Sku.id)
                          .where(InventoryBalance.location_id == src.id, Sku.is_active,
                                 InventoryBalance.on_hand > InventoryBalance.reserved)).all()
    if not balances:
        return []
    dests = _dest_pool(db, src)
    dest_levels: dict[tuple[int, int], StockLevelSetting] = {
        (s.location_id, s.sku_id): s for s in db.scalars(select(StockLevelSetting).where(
            StockLevelSetting.org_id == src.org_id, StockLevelSetting.location_id != src.id))}

    def src_req(sku: Sku, qty: int) -> Decimal:
        return capacity.requirement(sku, occ.unit, qty)

    def relief(sku: Sku, bal: InventoryBalance, q: int) -> Decimal:
        held = bal.on_hand + bal.in_transit
        return src_req(sku, held) - src_req(sku, held - q)

    # biggest space users first, so capacity relief needs the fewest SKUs / transfers
    balances.sort(key=lambda r: (-(src_req(r[0], r[1].on_hand - r[1].reserved) or 0), r[0].id))
    remaining = relief_needed
    out: list[dict] = []
    for sku, bal in balances:
        available = bal.on_hand - bal.reserved
        lvl = levels.get(sku.id)
        excess = min(available, bal.on_hand - lvl.max_level) if lvl and lvl.max_level is not None else 0
        relief_q = 0
        if over and remaining >= 0:
            q = _min_q(available, lambda x: relief(sku, bal, x) > remaining)  # noqa: B023 (called within this iteration)
            relief_q = q if q is not None else available
        surplus = max(excess, relief_q)
        if surplus <= 0:
            continue

        best = None
        for d in dests:
            if (d.loc.id, sku.id) not in dest_levels and d.loc.type != LocationType.WAREHOUSE:
                continue
            per = capacity.requirement(sku, d.occ.unit, 1)
            if per is None:
                continue  # SKU not measurable in the destination's unit: never guess
            fit = _max_q(surplus, lambda x: fits_below_warning(capacity.requirement(sku, d.occ.unit, x), d.room))  # noqa: B023
            if fit <= 0:
                continue
            dl = dest_levels.get((d.loc.id, sku.id))
            evidence, qty, basis = None, None, None
            if dl is not None:
                pos = _position(db, d.loc.id, sku.id)
                if pos < dl.reorder_point:
                    target = dl.max_level if dl.max_level is not None else dl.reorder_point
                    deficit = target - pos
                    qty, basis = min(surplus, fit, deficit), RecommendationBasis.CONFIGURED_DEMAND
                    evidence = {"type": "configured_reorder_point", "reorder_point": dl.reorder_point,
                                "max_level": dl.max_level, "stock_position": pos, "deficit": deficit,
                                "position_formula": "available + in_transit + approved inbound"}
            if basis is None:
                if relief_q <= 0 or d.loc.type != LocationType.WAREHOUSE:
                    continue  # excess alone is not pushed without demand
                qty, basis = min(relief_q, fit), RecommendationBasis.CAPACITY_BASED
            if qty <= 0:
                continue
            rank = (0 if basis == RecommendationBasis.CONFIGURED_DEMAND else 1,
                    -(evidence or {}).get("deficit", 0), d.occ.pct(d.occ.projected), d.loc.id)
            if best is None or rank < best[0]:
                best = (rank, d, qty, basis, evidence)
        if best is None:
            continue
        _, d, qty, basis, evidence = best
        dest_req = capacity.requirement(sku, d.occ.unit, qty)
        src_rel = relief(sku, bal, qty)
        d.room -= dest_req
        if over:
            remaining -= src_rel
        pct = lambda o, amt: str(o.pct(amt))  # noqa: E731
        # each side has a detailed and a restricted wording; viewers without access to a side get the latter
        capacity_reason = over and relief_q
        explanation = {
            "source": (f"{src.code} projected occupancy {occ.pct(occ.projected)}% is at/above its "
                       f"{src.alert_threshold_pct}% warning threshold" if capacity_reason
                       else f"{src.code} holds {bal.on_hand} of SKU {sku.code}, above its configured max level"),
            "source_restricted": (f"{src.code} is above its capacity warning threshold" if capacity_reason
                                  else f"{src.code} holds stock of SKU {sku.code} above its configured max level"),
        }
        if basis == RecommendationBasis.CONFIGURED_DEMAND:
            explanation["destination"] = (f"{d.loc.code} is below its configured reorder point "
                                          f"({evidence['stock_position']} < {evidence['reorder_point']})")
            explanation["destination_restricted"] = f"{d.loc.code} is below its configured reorder point"
        else:
            explanation["destination"] = (f"capacity-based redistribution (no demand data): {d.loc.code} can take "
                                          f"it and stay below its {d.loc.alert_threshold_pct}% warning threshold")
            explanation["destination_restricted"] = (f"capacity-based redistribution (no demand data): "
                                                     f"{d.loc.code} has room for it")
        why = f"{explanation['source']}; {explanation['destination']}"
        out.append({
            "destination_location_id": d.loc.id, "sku_id": sku.id, "suggested_quantity": qty,
            "source_available": available, "destination_available_capacity": d.room + dest_req,
            "destination_unit": d.occ.unit.value, "basis": basis, "reason": why, "demand_evidence": evidence,
            "capacity_impact": {
                "source": {"unit": occ.unit.value, "released": str(src_rel),
                           "projected_pct_before": pct(occ, occ.projected),
                           "projected_pct_after": pct(occ, occ.projected - src_rel)},
                "destination": {"unit": d.occ.unit.value, "required": str(dest_req),
                                "projected_pct_before": pct(d.occ, d.occ.projected),
                                "projected_pct_after": pct(d.occ, d.occ.projected + dest_req)},
                "note": "Destination impact uses the same per-transfer requirement as transfer approval.",
                "explanation": explanation,
            },
        })
        if len(out) >= MAX_PER_SOURCE:
            break
    return out


def regenerate_for_source(db: Session, src: Location, occ: capacity.Occupancy) -> None:
    """Upserts this source's open recommendations; anything no longer valid is superseded. Caller holds src lock."""
    fresh = {(c["destination_location_id"], c["sku_id"]): c for c in _candidates(db, src, occ)}
    existing = db.scalars(select(RedistributionRecommendation).where(
        RedistributionRecommendation.source_location_id == src.id,
        RedistributionRecommendation.status == RecommendationStatus.OPEN)
        # lock: a concurrent accept either finishes first (row then no longer OPEN, skipped) or waits
        .with_for_update().execution_options(populate_existing=True)).all()
    for r in existing:
        c = fresh.pop((r.destination_location_id, r.sku_id), None)
        if c is None:
            r.status = RecommendationStatus.SUPERSEDED
            continue
        for k, v in c.items():
            setattr(r, k, v)
    for c in fresh.values():
        db.add(RedistributionRecommendation(org_id=src.org_id, source_location_id=src.id,
                                            status=RecommendationStatus.OPEN, **c))
    db.flush()


def sources_targeting(db: Session, dest_id: int) -> list[int]:
    return list(db.scalars(select(RedistributionRecommendation.source_location_id).where(
        RedistributionRecommendation.destination_location_id == dest_id,
        RedistributionRecommendation.status == RecommendationStatus.OPEN).distinct()))


# --- read / accept -------------------------------------------------------------------------------

def visible_stmt(db: Session, user: User):
    stmt = select(RedistributionRecommendation).where(RedistributionRecommendation.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:
        stmt = stmt.where(RedistributionRecommendation.source_location_id.in_(allowed)
                          | RedistributionRecommendation.destination_location_id.in_(allowed))
    return stmt


# Fields that describe one side of a recommendation. A viewer only receives them for locations in their scope.
SOURCE_FIELDS = ("source_available",)
DESTINATION_FIELDS = ("destination_available_capacity", "destination_unit", "demand_evidence")


def location_summaries(db: Session, org_id: int, ids: set[int]) -> dict[int, dict]:
    """Minimal, non-operational description of locations (safe for any user of the organization)."""
    rows = db.execute(select(Location, Region.name).join(Region, Region.id == Location.region_id)
                      .where(Location.org_id == org_id, Location.id.in_(ids))).all()
    return {loc.id: {"id": loc.id, "code": loc.code, "name": loc.name, "type": loc.type.value,
                     "region_id": loc.region_id, "region_name": region} for loc, region in rows}


def present(db: Session, user: User, recs: list[RedistributionRecommendation]) -> list[dict]:
    """Serializes recommendations for one viewer. Authorization is applied here, before the response model:
    stock, capacity and demand figures of a location are only included if the viewer may access that location."""
    allowed = accessible_location_ids(db, user)
    summaries = location_summaries(db, user.org_id, {i for r in recs
                                                     for i in (r.source_location_id, r.destination_location_id)})
    out = []
    for r in recs:
        full = {"source": allowed is None or r.source_location_id in allowed,
                "destination": allowed is None or r.destination_location_id in allowed}
        impact = dict(r.capacity_impact or {})
        explanation = impact.pop("explanation", None)
        d = {c: getattr(r, c) for c in (
            "id", "source_location_id", "destination_location_id", "sku_id", "suggested_quantity", "basis", "status",
            "transfer_id", "accepted_by", "accepted_at", "created_at", "updated_at",
            *SOURCE_FIELDS, *DESTINATION_FIELDS)}
        d["source"], d["destination"] = summaries[r.source_location_id], summaries[r.destination_location_id]
        d["access"] = {side: "full" if ok else "summary" for side, ok in full.items()}
        redacted: list[str] = []
        for side, fields in (("source", SOURCE_FIELDS), ("destination", DESTINATION_FIELDS)):
            if not full[side]:
                for f in fields:
                    d[f] = None
                impact.pop(side, None)
                redacted += [*fields, f"capacity_impact.{side}"]
        d["capacity_impact"] = impact
        if explanation:
            d["reason"] = "; ".join(explanation[side if full[side] else f"{side}_restricted"]
                                    for side in ("source", "destination"))
        elif all(full.values()):
            d["reason"] = r.reason
        else:  # row written before explanations were stored: never fall back to the detailed text
            d["reason"] = "Redistribution suggested between these locations (details restricted to your scope)"
        d["redacted_fields"] = redacted
        out.append(d)
    return out


def accept(db: Session, user: User, rec_id: int, quantity: int | None) -> tuple[RedistributionRecommendation,
                                                                                StockTransfer]:
    rec = db.scalar(visible_stmt(db, user).where(RedistributionRecommendation.id == rec_id)
                    .with_for_update().execution_options(populate_existing=True))
    if rec is None:
        raise TransferError(404, "Recommendation not found")
    if rec.status != RecommendationStatus.OPEN:
        raise TransferError(409, {"message": f"Recommendation is {rec.status.value}", "transfer_id": rec.transfer_id})
    qty = quantity or rec.suggested_quantity
    if not 1 <= qty <= rec.suggested_quantity:
        raise TransferError(422, f"quantity must be 1..{rec.suggested_quantity}")

    # revalidate against current data: recommendations can be stale
    bal = db.scalar(select(InventoryBalance).where(InventoryBalance.location_id == rec.source_location_id,
                                                   InventoryBalance.sku_id == rec.sku_id))
    available = (bal.on_hand - bal.reserved) if bal else 0
    if available < qty:
        raise TransferError(409, {"message": "Stale recommendation: source no longer has enough available stock",
                                  "available": available})
    dest = db.get(Location, rec.destination_location_id)
    sku = db.get(Sku, rec.sku_id)
    occ = capacity.occupancy(db, dest)
    need = capacity.requirement(sku, occ.unit, qty) if occ.unit else None
    if not dest.is_active or not fits_below_warning(need, warning_room(dest, occ)):
        raise TransferError(409, {"message": "Stale recommendation: destination can no longer take this quantity "
                                             "below its warning threshold"})

    t = transfer_svc.create(db, user, rec.source_location_id, rec.destination_location_id, [(rec.sku_id, qty)],
                            f"Created from redistribution recommendation #{rec.id} ({rec.basis.value})", True)
    rec.status, rec.transfer_id, rec.accepted_by, rec.accepted_at = (
        RecommendationStatus.ACCEPTED, t.id, user.id, utcnow())
    audit.record(db, user, user.org_id, "redistribution.accept", "redistribution_recommendation", rec.id,
                 location_id=rec.source_location_id,
                 data={"transfer_id": t.id, "quantity": qty, "suggested_quantity": rec.suggested_quantity,
                       "basis": rec.basis.value, "destination_location_id": rec.destination_location_id,
                       "sku_id": rec.sku_id})
    return rec, t
