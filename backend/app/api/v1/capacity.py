"""Phase 4 endpoints: godown capacity, alerts, notifications, redistribution recommendations."""
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import accessible_location_ids, get_current_user, get_scoped_location, require_permission
from app.core.permissions import Perm
from app.models import (
    ACTIVE_ALERT_STATUSES, AlertSeverity, AlertStatus, AlertType, CapacityAlert, Location, LocationType,
    Notification, NotificationDeliveryException, RecommendationStatus, RedistributionRecommendation, Sku,
    StockLevelSetting, User,
)
from app.models.common import utcnow
from app.schemas import (
    AlertDetailOut, AlertOut, NotificationOut, RecommendationAcceptIn, RecommendationAcceptOut, RecommendationOut,
    StockLevelIn, StockLevelOut, TransferOut, WarehouseCapacityOut,
)
from app.services import alerts, audit, capacity, outbox, redistribution
from app.services.transfers import TransferError

router = APIRouter(tags=["capacity"])


@contextmanager
def _tx(db: Session):
    try:
        yield
        db.commit()
    except TransferError as e:
        db.rollback()
        raise HTTPException(e.status_code, e.detail)
    except Exception:
        db.rollback()
        raise


def _scope(stmt, column, db: Session, user: User):
    allowed = accessible_location_ids(db, user)
    return stmt if allowed is None else stmt.where(column.in_(allowed))


# --- capacity -------------------------------------------------------------------------------------

def _capacity_out(db: Session, loc: Location) -> WarehouseCapacityOut:
    occ = capacity.occupancy(db, loc)
    active = db.scalars(select(CapacityAlert).where(CapacityAlert.location_id == loc.id,
                                                    CapacityAlert.status.in_(ACTIVE_ALERT_STATUSES))
                        .order_by(CapacityAlert.id)).all()
    return WarehouseCapacityOut(code=loc.code, name=loc.name, region_id=loc.region_id,
                                active_alerts=[AlertOut.model_validate(a) for a in active],
                                **alerts.occupancy_dict(loc, occ))


@router.get("/warehouses/capacity-overview", response_model=list[WarehouseCapacityOut])
def capacity_overview(region_id: int | None = None, db: Session = Depends(get_db),
                      user: User = Depends(require_permission(Perm.CAPACITY_READ))):
    stmt = select(Location).where(Location.org_id == user.org_id, Location.type == LocationType.WAREHOUSE)
    if region_id is not None:
        stmt = stmt.where(Location.region_id == region_id)
    return [_capacity_out(db, loc) for loc in db.scalars(_scope(stmt, Location.id, db, user).order_by(Location.code))]


@router.get("/warehouses/{location_id}/capacity", response_model=WarehouseCapacityOut)
def warehouse_capacity(location_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_permission(Perm.CAPACITY_READ))):
    loc = get_scoped_location(db, user, location_id)
    if loc.type != LocationType.WAREHOUSE:
        raise HTTPException(404, "Warehouse not found")
    return _capacity_out(db, loc)


# --- alerts ---------------------------------------------------------------------------------------

def _alert(db: Session, user: User, alert_id: int, lock: bool = False) -> CapacityAlert:
    stmt = _scope(select(CapacityAlert).where(CapacityAlert.id == alert_id, CapacityAlert.org_id == user.org_id),
                  CapacityAlert.location_id, db, user)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    a = db.scalar(stmt)
    if a is None:
        raise HTTPException(404, "Alert not found")
    return a


@router.get("/alerts", response_model=list[AlertOut])
def list_alerts(
    status: AlertStatus | None = None, severity: AlertSeverity | None = None, alert_type: AlertType | None = None,
    location_id: int | None = None, active: bool | None = None, limit: int = Query(50, le=200), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.ALERTS_READ)),
):
    stmt = _scope(select(CapacityAlert).where(CapacityAlert.org_id == user.org_id), CapacityAlert.location_id, db, user)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(CapacityAlert.location_id == location_id)
    if status is not None:
        stmt = stmt.where(CapacityAlert.status == status)
    if active is not None:
        cond = CapacityAlert.status.in_(ACTIVE_ALERT_STATUSES)
        stmt = stmt.where(cond if active else ~cond)
    if severity is not None:
        stmt = stmt.where(CapacityAlert.severity == severity)
    if alert_type is not None:
        stmt = stmt.where(CapacityAlert.alert_type == alert_type)
    return db.scalars(stmt.order_by(CapacityAlert.id.desc()).limit(limit).offset(offset)).all()


@router.get("/alerts/{alert_id}", response_model=AlertDetailOut)
def get_alert(alert_id: int, db: Session = Depends(get_db),
              user: User = Depends(require_permission(Perm.ALERTS_READ))):
    a = _alert(db, user, alert_id)
    delivered = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.alert_id == a.id, Notification.kind != "delivery_exception"))
    exceptions = db.scalars(select(NotificationDeliveryException).where(
        NotificationDeliveryException.alert_id == a.id).order_by(NotificationDeliveryException.id)).all()
    return AlertDetailOut(**AlertOut.model_validate(a).model_dump(), notifications_delivered=delivered,
                          delivery_exceptions=exceptions)


@router.post("/alerts/{alert_id}/acknowledge", response_model=AlertOut)
def acknowledge_alert(alert_id: int, db: Session = Depends(get_db),
                      user: User = Depends(require_permission(Perm.ALERTS_ACKNOWLEDGE))):
    with _tx(db):
        a = _alert(db, user, alert_id, lock=True)
        if a.status != AlertStatus.OPEN:
            raise TransferError(409, f"Alert is already {a.status.value}")
        a.status, a.acknowledged_by, a.acknowledged_at = AlertStatus.ACKNOWLEDGED, user.id, utcnow()
        audit.record(db, user, user.org_id, "capacity_alert.acknowledge", "capacity_alert", a.id,
                     location_id=a.location_id, data={"severity": a.severity.value})
    return a


# --- notifications (always the caller's own) --------------------------------------------------------

def _my_notifications(db: Session, user: User):
    stmt = select(Notification).where(Notification.user_id == user.id, Notification.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is not None:  # access removed since delivery => hidden
        stmt = stmt.where(Notification.location_id.is_(None) | Notification.location_id.in_(allowed))
    return stmt


@router.get("/notifications", response_model=list[NotificationOut])
def list_notifications(unread: bool | None = None, limit: int = Query(50, le=200), offset: int = 0,
                       db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    stmt = _my_notifications(db, user)
    if unread is not None:
        stmt = stmt.where(Notification.read_at.is_(None) if unread else Notification.read_at.is_not(None))
    return db.scalars(stmt.order_by(Notification.id.desc()).limit(limit).offset(offset)).all()


@router.post("/notifications/{notification_id}/read", response_model=NotificationOut)
def read_notification(notification_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    n = db.scalar(_my_notifications(db, user).where(Notification.id == notification_id))
    if n is None:
        raise HTTPException(404, "Notification not found")
    if n.read_at is None:  # idempotent
        n.read_at = utcnow()
        db.commit()
    return n


# --- redistribution ------------------------------------------------------------------------------

def _rec(db: Session, user: User, rec_id: int) -> RedistributionRecommendation:  # scope check only
    r = db.scalar(redistribution.visible_stmt(db, user).where(RedistributionRecommendation.id == rec_id))
    if r is None:
        raise HTTPException(404, "Recommendation not found")
    return r


@router.get("/redistribution/recommendations", response_model=list[RecommendationOut])
def list_recommendations(
    status: RecommendationStatus | None = RecommendationStatus.OPEN, location_id: int | None = None,
    limit: int = Query(50, le=200), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.REDISTRIBUTION_READ)),
):
    stmt = redistribution.visible_stmt(db, user)
    if status is not None:
        stmt = stmt.where(RedistributionRecommendation.status == status)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where((RedistributionRecommendation.source_location_id == location_id)
                          | (RedistributionRecommendation.destination_location_id == location_id))
    recs = db.scalars(stmt.order_by(RedistributionRecommendation.id.desc()).limit(limit).offset(offset)).all()
    return redistribution.present(db, user, list(recs))


@router.get("/redistribution/recommendations/{rec_id}", response_model=RecommendationOut)
def get_recommendation(rec_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_permission(Perm.REDISTRIBUTION_READ))):
    return redistribution.present(db, user, [_rec(db, user, rec_id)])[0]


@router.post("/redistribution/recommendations/{rec_id}/create-transfer", response_model=RecommendationAcceptOut,
             status_code=201)
def accept_recommendation(rec_id: int, body: RecommendationAcceptIn, db: Session = Depends(get_db),
                          user: User = Depends(require_permission(Perm.TRANSFERS_REQUEST))):
    with _tx(db):
        rec, t = redistribution.accept(db, user, rec_id, body.quantity)
        db.flush()
        out = RecommendationAcceptOut(recommendation=RecommendationOut(**redistribution.present(db, user, [rec])[0]),
                                      transfer=TransferOut.model_validate(t))
    return out


@router.get("/redistribution/stock-levels", response_model=list[StockLevelOut])
def list_stock_levels(location_id: int | None = None, db: Session = Depends(get_db),
                      user: User = Depends(require_permission(Perm.REDISTRIBUTION_READ))):
    stmt = _scope(select(StockLevelSetting).where(StockLevelSetting.org_id == user.org_id),
                  StockLevelSetting.location_id, db, user)
    if location_id is not None:
        get_scoped_location(db, user, location_id)
        stmt = stmt.where(StockLevelSetting.location_id == location_id)
    return db.scalars(stmt.order_by(StockLevelSetting.location_id, StockLevelSetting.sku_id)).all()


@router.put("/redistribution/stock-levels", response_model=StockLevelOut)
def set_stock_level(body: StockLevelIn, db: Session = Depends(get_db),
                    user: User = Depends(require_permission(Perm.STOCK_LEVELS_WRITE))):
    loc = get_scoped_location(db, user, body.location_id)
    sku = db.scalar(select(Sku).where(Sku.id == body.sku_id, Sku.org_id == user.org_id))
    if sku is None:
        raise HTTPException(422, "Unknown SKU")
    if body.max_level is not None and body.max_level < body.reorder_point:
        raise HTTPException(422, "max_level must be >= reorder_point")
    values = {"reorder_point": body.reorder_point, "max_level": body.max_level, "updated_by": user.id,
              "updated_at": utcnow()}
    with _tx(db):
        db.execute(pg_insert(StockLevelSetting).values(
            org_id=user.org_id, location_id=loc.id, sku_id=sku.id, created_at=utcnow(), **values,
        ).on_conflict_do_update(index_elements=["location_id", "sku_id"], set_=values))
        audit.record(db, user, user.org_id, "stock_level.set", "stock_level_setting", f"{loc.id}:{sku.id}",
                     location_id=loc.id, data=body.model_dump())
        # demand signals changed: every godown re-generates its recommendations
        for wid in db.scalars(select(Location.id).where(Location.org_id == user.org_id,
                                                        Location.type == LocationType.WAREHOUSE)):
            outbox.enqueue_capacity(db, user.org_id, wid, {"type": "stock_level.set", "location_id": loc.id,
                                                           "sku_id": sku.id})
        row = db.scalar(select(StockLevelSetting).where(StockLevelSetting.location_id == loc.id,
                                                        StockLevelSetting.sku_id == sku.id)
                        .execution_options(populate_existing=True))
    return row
