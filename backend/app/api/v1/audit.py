from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import accessible_location_ids, require_permission
from app.core.permissions import Perm
from app.models import AuditEvent, User
from app.schemas import AuditOut

router = APIRouter(prefix="/audit-events", tags=["audit"])


@router.get("", response_model=list[AuditOut])
def list_audit_events(
    action: str | None = None, entity_type: str | None = None, location_id: int | None = None,
    limit: int = Query(100, le=500), offset: int = 0,
    db: Session = Depends(get_db), user: User = Depends(require_permission(Perm.AUDIT_READ)),
):
    stmt = select(AuditEvent).where(AuditEvent.org_id == user.org_id)
    loc_ids = accessible_location_ids(db, user)
    if loc_ids is not None:  # non-super-admins see only location-bound events in scope
        stmt = stmt.where(AuditEvent.location_id.in_(loc_ids))
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    if entity_type:
        stmt = stmt.where(AuditEvent.entity_type == entity_type)
    if location_id is not None:
        stmt = stmt.where(AuditEvent.location_id == location_id)
    return db.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit).offset(offset)).all()
