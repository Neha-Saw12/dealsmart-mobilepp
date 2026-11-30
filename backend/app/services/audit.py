from sqlalchemy.orm import Session

from app.models import AuditEvent, User


def record(
    db: Session, actor: User | None, org_id: int, action: str, entity_type: str, entity_id: object,
    location_id: int | None = None, data: dict | None = None,
) -> None:
    db.add(AuditEvent(
        org_id=org_id, actor_id=actor.id if actor else None, action=action,
        entity_type=entity_type, entity_id=str(entity_id), location_id=location_id, data=data or {},
    ))
