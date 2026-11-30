from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import (
    accessible_location_ids, accessible_region_ids, get_scoped_location, require_permission,
)
from app.core.permissions import Perm, Role
from app.models import Location, LocationType, Region, User
from app.schemas import LocationCreate, LocationOut, LocationUpdate, RegionCreate, RegionOut
from app.services import audit, outbox

router = APIRouter(tags=["locations"])


def _flush_or_conflict(db: Session, detail: str) -> None:
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail)


def _check_thresholds(warning: int, critical: int, hysteresis) -> None:
    if not 0 < warning < critical <= 100:
        raise HTTPException(422, "Thresholds must satisfy 0 < alert_threshold_pct < critical_threshold_pct <= 100")
    if not 0 <= hysteresis < warning:
        raise HTTPException(422, "alert_hysteresis_pct must be >= 0 and below alert_threshold_pct")


@router.get("/regions", response_model=list[RegionOut])
def list_regions(db: Session = Depends(get_db),
                 user: User = Depends(require_permission(Perm.LOCATIONS_READ))):
    stmt = select(Region).where(Region.org_id == user.org_id).order_by(Region.code)
    loc_ids = accessible_location_ids(db, user)
    if loc_ids is not None:
        visible = select(Location.region_id).where(Location.id.in_(loc_ids))
        stmt = stmt.where(Region.id.in_(visible) | Region.id.in_(accessible_region_ids(user) or set()))
    return db.scalars(stmt).all()


@router.post("/regions", response_model=RegionOut, status_code=201)
def create_region(body: RegionCreate, db: Session = Depends(get_db),
                  user: User = Depends(require_permission(Perm.LOCATIONS_WRITE))):
    if user.role != Role.SUPER_ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only super admins create regions")
    region = Region(org_id=user.org_id, **body.model_dump())
    db.add(region)
    _flush_or_conflict(db, "Region code already exists")
    audit.record(db, user, user.org_id, "region.create", "region", region.id, data=body.model_dump())
    db.commit()
    return region


@router.get("/locations", response_model=list[LocationOut])
def list_locations(
    region_id: int | None = None, type: LocationType | None = None,
    limit: int = Query(100, le=500), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.LOCATIONS_READ)),
):
    stmt = select(Location).where(Location.org_id == user.org_id)
    loc_ids = accessible_location_ids(db, user)
    if loc_ids is not None:
        stmt = stmt.where(Location.id.in_(loc_ids))
    if region_id is not None:
        stmt = stmt.where(Location.region_id == region_id)
    if type is not None:
        stmt = stmt.where(Location.type == type)
    return db.scalars(stmt.order_by(Location.code).limit(limit).offset(offset)).all()


@router.get("/locations/{location_id}", response_model=LocationOut)
def get_location(location_id: int, db: Session = Depends(get_db),
                 user: User = Depends(require_permission(Perm.LOCATIONS_READ))):
    return get_scoped_location(db, user, location_id)


@router.post("/locations", response_model=LocationOut, status_code=201)
def create_location(body: LocationCreate, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.LOCATIONS_WRITE))):
    region = db.get(Region, body.region_id)
    allowed = accessible_region_ids(user)
    if region is None or region.org_id != user.org_id or (allowed is not None and region.id not in allowed):
        raise HTTPException(422, "Invalid region")
    _check_thresholds(body.alert_threshold_pct, body.critical_threshold_pct, body.alert_hysteresis_pct)
    if body.type == LocationType.WAREHOUSE and (body.capacity_unit is None) != (body.capacity_total is None):
        raise HTTPException(422, "capacity_unit and capacity_total must be set together")
    loc = Location(org_id=user.org_id, **body.model_dump())
    db.add(loc)
    _flush_or_conflict(db, "Location code already exists")
    audit.record(db, user, user.org_id, "location.create", "location", loc.id, location_id=loc.id,
                 data=body.model_dump(mode="json"))
    db.commit()
    return loc


@router.patch("/locations/{location_id}", response_model=LocationOut)
def update_location(location_id: int, body: LocationUpdate, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.LOCATIONS_WRITE))):
    loc = get_scoped_location(db, user, location_id)
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(loc, field, value)
    try:
        _check_thresholds(loc.alert_threshold_pct, loc.critical_threshold_pct, loc.alert_hysteresis_pct)
    except HTTPException:
        db.rollback()
        raise
    audit.record(db, user, user.org_id, "location.update", "location", loc.id, location_id=loc.id,
                 data=body.model_dump(mode="json", exclude_unset=True))
    if loc.type == LocationType.WAREHOUSE:  # capacity config or thresholds may have changed
        outbox.enqueue_capacity(db, loc.org_id, loc.id, {"type": "location.update", "fields": sorted(changes)})
    db.commit()
    return loc
