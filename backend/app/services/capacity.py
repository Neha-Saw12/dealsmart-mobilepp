"""Destination capacity checks. Measurements are never guessed: missing data => unverifiable."""
import math
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    CapacityStatus, CapacityUnit, InventoryBalance, Location, OccupancyStatus, Sku, StockTransfer, TransferStatus,
)

CAPACITY_HOLDING_STATUSES = (TransferStatus.APPROVED, TransferStatus.READY_FOR_DISPATCH)


@dataclass
class CapacityCheck:
    status: CapacityStatus
    unit: CapacityUnit | None = None
    total: Decimal | None = None
    occupied: Decimal | None = None
    reserved_inbound: Decimal | None = None
    required: Decimal | None = None
    missing_sku_ids: tuple[int, ...] = ()

    @property
    def utilization_after_pct(self) -> Decimal | None:
        if self.status != CapacityStatus.OK or not self.total:
            return None
        return round((self.occupied + self.reserved_inbound + self.required) / self.total * 100, 2)


def requirement(sku: Sku, unit: CapacityUnit, qty: int) -> Decimal | None:
    """Storage needed for `qty` units of `sku`, or None when the SKU lacks the needed measurement."""
    if qty <= 0:
        return Decimal(0)
    if unit == CapacityUnit.KILOGRAMS:
        return None if sku.weight_kg is None else sku.weight_kg * qty
    if unit == CapacityUnit.CUBIC_METERS:
        return None if sku.volume_m3 is None else sku.volume_m3 * qty
    if unit == CapacityUnit.PALLET_SLOTS:
        # Assumes SKUs are not mixed on a pallet; partial pallets occupy a full slot.
        return None if not sku.units_per_pallet else Decimal(math.ceil(qty / sku.units_per_pallet))
    return None


@dataclass
class Occupancy:
    """Godown occupancy in its own capacity unit. Shared by transfer approval and Phase 4 alerts.

    physical          = stock physically stored (on_hand)
    inbound_in_transit = dispatched stock on its way here (already moved off the source's on_hand)
    inbound_reserved  = capacity held by approved / ready-for-dispatch inbound transfers
    projected         = physical + inbound_in_transit + inbound_reserved
    A transfer holds `inbound_reserved` only until dispatch; afterwards its goods count as in transit and,
    once received, as physical, so no unit is ever counted twice.
    """
    status: OccupancyStatus
    unit: CapacityUnit | None = None
    total: Decimal | None = None
    physical: Decimal | None = None
    inbound_in_transit: Decimal | None = None
    inbound_reserved: Decimal | None = None
    missing_sku_ids: tuple[int, ...] = ()
    stock: dict[int, tuple[int, int]] = field(default_factory=dict)  # sku_id -> (on_hand, in_transit)

    @property
    def known(self) -> bool:
        return self.status == OccupancyStatus.KNOWN

    @property
    def projected(self) -> Decimal | None:
        if not self.known:
            return None
        return self.physical + self.inbound_in_transit + self.inbound_reserved

    def pct(self, amount: Decimal | None) -> Decimal | None:
        if amount is None or not self.total:
            return None
        return round(amount / self.total * 100, 2)


def occupancy(db: Session, loc: Location, exclude_transfer_id: int | None = None) -> Occupancy:
    unit = loc.capacity_unit
    if unit is None or loc.capacity_total is None:
        return Occupancy(OccupancyStatus.UNCONFIGURED)
    missing: set[int] = set()
    physical = in_transit = reserved_inbound = Decimal(0)
    stock: dict[int, tuple[int, int]] = {}
    rows = db.execute(
        select(Sku, InventoryBalance.on_hand, InventoryBalance.in_transit)
        .join(InventoryBalance, InventoryBalance.sku_id == Sku.id)
        .where(InventoryBalance.location_id == loc.id,
               InventoryBalance.on_hand + InventoryBalance.in_transit > 0)
    ).all()
    for sku, on_hand, transit in rows:
        stock[sku.id] = (on_hand, transit)
        here, combined = requirement(sku, unit, on_hand), requirement(sku, unit, on_hand + transit)
        if here is None or combined is None:
            missing.add(sku.id)
        else:
            # in-transit share = combined - physical, so whole-pallet rounding matches the approval check
            physical += here
            in_transit += combined - here

    stmt = select(StockTransfer).where(
        StockTransfer.destination_location_id == loc.id,
        StockTransfer.status.in_(CAPACITY_HOLDING_STATUSES))
    if exclude_transfer_id is not None:
        stmt = stmt.where(StockTransfer.id != exclude_transfer_id)
    for t in db.scalars(stmt).all():
        if t.capacity_required is None or t.capacity_unit != unit.value:
            # An approved inbound transfer with unmeasured goods makes occupancy unknowable.
            missing.update(i.sku_id for i in t.items)
        else:
            reserved_inbound += t.capacity_required

    return Occupancy(OccupancyStatus.MISSING_SKU_DATA if missing else OccupancyStatus.KNOWN, unit,
                     Decimal(loc.capacity_total), physical, in_transit, reserved_inbound,
                     tuple(sorted(missing)), stock)


def evaluate(db: Session, dest: Location, items: list[tuple[Sku, int]], exclude_transfer_id: int) -> CapacityCheck:
    occ = occupancy(db, dest, exclude_transfer_id)
    if occ.status == OccupancyStatus.UNCONFIGURED:
        return CapacityCheck(CapacityStatus.UNCONFIGURED)
    missing = set(occ.missing_sku_ids)
    required = Decimal(0)
    for sku, qty in items:
        need = requirement(sku, occ.unit, qty)
        if need is None:
            missing.add(sku.id)
        else:
            required += need

    check = CapacityCheck(CapacityStatus.OK, occ.unit, occ.total, occ.physical + occ.inbound_in_transit,
                          occ.inbound_reserved, required, tuple(sorted(missing)))
    if missing:
        check.status = CapacityStatus.MISSING_SKU_DATA
    elif check.occupied + check.reserved_inbound + required > check.total:
        check.status = CapacityStatus.INSUFFICIENT
    return check
