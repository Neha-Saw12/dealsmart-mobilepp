"""Driver app endpoints (/driver/*). Only driver accounts; every trip is the caller's own (404 otherwise).

Reused unchanged from the staff API (they already authorize the assigned driver): POST /trips/{id}/start, /arrive,
/delivery (Idempotency-Key), /exceptions (optional Idempotency-Key), POST /tracking/driver-events, GET /notifications,
POST /notifications/{id}/read, POST /auth/login (+ /auth/login/mfa).
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.v1.tracking import _tx
from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.permissions import Role
from app.models import Trip, User
from app.schemas.driver import DriverDeliveryOut, DriverMeOut, DriverTripDetailOut, DriverTripOut, PauseIn, PickupIn
from app.services import driver as svc
from app.services import tracking

router = APIRouter(prefix="/driver", tags=["driver"])


def current_driver(user: User = Depends(get_current_user)) -> User:
    if user.role != Role.DRIVER:
        raise HTTPException(403, "The driver app is for driver accounts only")
    return user


def _detail(db: Session, user: User, trip_id: int) -> DriverTripDetailOut:
    d = svc.trip_detail(db, user, trip_id)
    p = d.pop("delivery")
    return DriverTripDetailOut(**d, delivery=DriverDeliveryOut.of(p) if p else None)


@router.get("/me", response_model=DriverMeOut)
def me(db: Session = Depends(get_db), user: User = Depends(current_driver)):
    return svc.profile(db, user)


@router.get("/trips", response_model=list[DriverTripOut])
def my_trips(scope: str = Query("active", pattern="^(active|history)$"), limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
             db: Session = Depends(get_db), user: User = Depends(current_driver)):
    """active: planned / ready / in progress / arrived / exception, oldest first (work order). history: newest first."""
    stmt = tracking.visible_trips_stmt(db, user)
    if scope == "active":
        stmt = stmt.where(Trip.status.in_(tracking.ACTIVE)).order_by(Trip.planned_departure.asc().nulls_last(), Trip.id)
    else:
        stmt = stmt.where(Trip.status.not_in(tracking.ACTIVE)).order_by(Trip.updated_at.desc(), Trip.id.desc())
    return svc.trips_out(db, list(db.scalars(stmt.limit(limit).offset(offset))))


@router.get("/trips/{trip_id}", response_model=DriverTripDetailOut)
def trip(trip_id: int, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    with _tx(db):
        out = _detail(db, user, trip_id)
    return out


@router.post("/trips/{trip_id}/pickup", response_model=DriverTripDetailOut)
def pickup(trip_id: int, body: PickupIn, db: Session = Depends(get_db), user: User = Depends(current_driver)):
    with _tx(db):
        svc.confirm_pickup(db, user, trip_id, body.note)
    return _detail(db, user, trip_id)


@router.post("/trips/{trip_id}/pause", response_model=DriverTripDetailOut)
def pause(trip_id: int, body: PauseIn, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
          db: Session = Depends(get_db), user: User = Depends(current_driver)):
    with _tx(db):
        svc.pause(db, user, trip_id, body.reason, key)
    return _detail(db, user, trip_id)


@router.post("/trips/{trip_id}/resume", response_model=DriverTripDetailOut)
def resume(trip_id: int, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
           db: Session = Depends(get_db), user: User = Depends(current_driver)):
    with _tx(db):
        svc.resume(db, user, trip_id, key)
    return _detail(db, user, trip_id)
