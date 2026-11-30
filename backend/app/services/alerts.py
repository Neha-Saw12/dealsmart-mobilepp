"""Phase 4: capacity evaluation, alert lifecycle and in-app notification delivery (outbox handlers).

Severity is driven by *projected* occupancy (physical + inbound), the figure transfer approval also uses.

Stabilisation rule (hysteresis H = location.alert_hysteresis_pct, default 2 points):
  * open / escalate as soon as projected occupancy reaches a threshold (>= warning, >= critical);
  * a CRITICAL alert drops back to WARNING only below (critical - H);
  * an alert resolves only below (warning - H).
So occupancy wobbling around a threshold never produces a stream of new alerts.
"""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.deps import accessible_location_ids
from app.core.permissions import Role
from app.models import (
    ACTIVE_ALERT_STATUSES, AlertSeverity, AlertStatus, AlertType, CapacityAlert, CapacityLevel, CapacitySnapshot,
    Location, LocationType, Notification, NotificationDeliveryException, OccupancyStatus, User,
)
from app.models.common import utcnow
from app.services import audit, capacity, outbox

RECIPIENT_ROLES: dict[AlertSeverity, tuple[Role, ...]] = {
    AlertSeverity.WARNING: (Role.WAREHOUSE_MANAGER, Role.PRODUCT_MANAGER),
    AlertSeverity.CRITICAL: (Role.WAREHOUSE_MANAGER, Role.PRODUCT_MANAGER, Role.REGIONAL_ADMIN,
                             Role.LOGISTICS_MANAGER),
}


def classify(loc: Location, occ: capacity.Occupancy) -> CapacityLevel:
    """NORMAL < warning <= WARNING < critical <= CRITICAL, on exact (unrounded) projected occupancy."""
    if not occ.known:
        return CapacityLevel.UNKNOWN
    scaled = occ.projected * 100
    if scaled >= loc.critical_threshold_pct * occ.total:
        return CapacityLevel.CRITICAL
    if scaled >= loc.alert_threshold_pct * occ.total:
        return CapacityLevel.WARNING
    return CapacityLevel.NORMAL


def occupancy_dict(loc: Location, occ: capacity.Occupancy) -> dict:
    s = lambda v: None if v is None else str(v)  # noqa: E731
    return {
        "location_id": loc.id, "status": occ.status.value, "level": classify(loc, occ).value,
        "unit": occ.unit.value if occ.unit else None, "capacity_total": s(occ.total),
        "physical": s(occ.physical if occ.known else None),
        "inbound_in_transit": s(occ.inbound_in_transit if occ.known else None),
        "inbound_reserved": s(occ.inbound_reserved if occ.known else None),
        "projected": s(occ.projected), "physical_pct": s(occ.pct(occ.physical) if occ.known else None),
        "projected_pct": s(occ.pct(occ.projected)),
        "available_capacity": s(occ.total - occ.projected if occ.known else None),
        "warning_threshold_pct": loc.alert_threshold_pct, "critical_threshold_pct": loc.critical_threshold_pct,
        "hysteresis_pct": s(loc.alert_hysteresis_pct), "missing_sku_ids": list(occ.missing_sku_ids),
    }


def _active(db: Session, loc: Location, kind: AlertType) -> CapacityAlert | None:
    return db.scalar(select(CapacityAlert).where(
        CapacityAlert.location_id == loc.id, CapacityAlert.alert_type == kind,
        CapacityAlert.status.in_(ACTIVE_ALERT_STATUSES)))


def _notify(db: Session, a: CapacityAlert, event: str) -> None:
    key = f"alert:{a.id}:{event}:{a.severity.value}:{a.escalation_count}"
    outbox.enqueue_unique(db, a.org_id, outbox.TOPIC_NOTIFY, key,
                          {"alert_id": a.id, "severity": a.severity.value, "event": event, "dedup_key": key})


def _audit(db: Session, a: CapacityAlert, action: str, **data) -> None:
    audit.record(db, None, a.org_id, f"capacity_alert.{action}", "capacity_alert", a.id, location_id=a.location_id,
                 data={"alert_type": a.alert_type.value, "severity": a.severity.value,
                       "projected_pct": None if a.projected_pct is None else str(a.projected_pct), **data})


def _set_metrics(a: CapacityAlert, occ: capacity.Occupancy, trigger: dict) -> None:
    a.unit = occ.unit.value if occ.unit else None
    a.physical, a.projected = (occ.physical, occ.projected) if occ.known else (None, None)
    a.physical_pct, a.projected_pct = (occ.pct(occ.physical), occ.pct(occ.projected)) if occ.known else (None, None)
    a.trigger = trigger


def _resolve(db: Session, a: CapacityAlert, why: str) -> None:
    a.status, a.resolved_at = AlertStatus.RESOLVED, utcnow()
    _audit(db, a, "resolve", reason=why)


def _threshold_alert(db: Session, loc: Location, occ: capacity.Occupancy, level: CapacityLevel,
                     trigger: dict) -> None:
    a = _active(db, loc, AlertType.CAPACITY_THRESHOLD)
    if not occ.known:
        return  # never clear (or raise) a threshold alert on an unknown figure; the data-quality alert covers it
    scaled, h = occ.projected * 100, Decimal(loc.alert_hysteresis_pct)
    below_warning = scaled < (loc.alert_threshold_pct - h) * occ.total
    below_critical = scaled < (loc.critical_threshold_pct - h) * occ.total
    if a is None:
        if level in (CapacityLevel.WARNING, CapacityLevel.CRITICAL):
            a = CapacityAlert(org_id=loc.org_id, location_id=loc.id, alert_type=AlertType.CAPACITY_THRESHOLD,
                              severity=AlertSeverity(level.value), status=AlertStatus.OPEN, details={},
                              escalation_count=0)
            _set_metrics(a, occ, trigger)
            db.add(a)
            db.flush()
            _audit(db, a, "create", trigger=trigger)
            _notify(db, a, "created")
        return
    _set_metrics(a, occ, trigger)
    if below_warning:
        _resolve(db, a, "projected occupancy below warning threshold minus hysteresis")
    elif level == CapacityLevel.CRITICAL and a.severity == AlertSeverity.WARNING:
        previous_status = a.status
        a.severity, a.escalation_count, a.escalated_at = AlertSeverity.CRITICAL, a.escalation_count + 1, utcnow()
        # an acknowledgement of the warning does not cover the critical condition
        a.status, a.acknowledged_by, a.acknowledged_at = AlertStatus.OPEN, None, None
        _audit(db, a, "escalate", previous_status=previous_status.value, trigger=trigger)
        _notify(db, a, "escalated")
    elif a.severity == AlertSeverity.CRITICAL and below_critical:
        a.severity = AlertSeverity.WARNING
        _audit(db, a, "deescalate", trigger=trigger)


def _data_quality_alert(db: Session, loc: Location, occ: capacity.Occupancy, trigger: dict) -> None:
    a = _active(db, loc, AlertType.CAPACITY_DATA_QUALITY)
    if occ.known:
        if a is not None:
            _set_metrics(a, occ, trigger)
            _resolve(db, a, "occupancy is measurable again")
        return
    details = {"reason": occ.status.value, "missing_sku_ids": list(occ.missing_sku_ids),
               "message": ("Godown capacity_unit / capacity_total is not configured"
                           if occ.status == OccupancyStatus.UNCONFIGURED else
                           "Some SKUs held or inbound lack the measurement for this godown's unit")}
    if a is None:
        a = CapacityAlert(org_id=loc.org_id, location_id=loc.id, alert_type=AlertType.CAPACITY_DATA_QUALITY,
                          severity=AlertSeverity.WARNING, status=AlertStatus.OPEN, details=details,
                          escalation_count=0)
        _set_metrics(a, occ, trigger)
        db.add(a)
        db.flush()
        _audit(db, a, "create", details=details, trigger=trigger)
        _notify(db, a, "created")
    elif a.details != details:
        a.details = details
        _set_metrics(a, occ, trigger)


def evaluate_location(db: Session, org_id: int, location_id: int, trigger: dict) -> capacity.Occupancy | None:
    """Re-evaluates one godown under its row lock (serialises with approvals and other evaluations)."""
    loc = db.scalar(select(Location).where(Location.id == location_id, Location.org_id == org_id)
                    .with_for_update().execution_options(populate_existing=True))
    if loc is None or loc.type != LocationType.WAREHOUSE:
        return None
    occ = capacity.occupancy(db, loc)
    level = classify(loc, occ)
    db.add(CapacitySnapshot(
        org_id=org_id, location_id=loc.id, status=occ.status, level=level,
        unit=occ.unit.value if occ.unit else None, capacity_total=occ.total,
        physical=occ.physical if occ.known else None,
        inbound_in_transit=occ.inbound_in_transit if occ.known else None,
        inbound_reserved=occ.inbound_reserved if occ.known else None, projected=occ.projected,
        physical_pct=occ.pct(occ.physical) if occ.known else None, projected_pct=occ.pct(occ.projected),
        missing_sku_ids=list(occ.missing_sku_ids), trigger=trigger))
    _threshold_alert(db, loc, occ, level, trigger)
    _data_quality_alert(db, loc, occ, trigger)
    from app.services import redistribution  # local import: redistribution depends on this module

    redistribution.regenerate_for_source(db, loc, occ)
    if trigger.get("type") != "destination_changed":
        # sources recommending stock INTO this godown must re-check it (one level deep: no event loops)
        for src_id in redistribution.sources_targeting(db, loc.id):
            outbox.enqueue_capacity(db, org_id, src_id, {"type": "destination_changed", "destination_id": loc.id})
    return occ


# --- outbox handlers ------------------------------------------------------------------------------

def handle_capacity_event(db: Session, org_id: int, payload: dict) -> None:
    evaluate_location(db, org_id, payload["location_id"], payload.get("trigger") or {})


def recipients(db: Session, loc: Location, severity: AlertSeverity) -> list[User]:
    """Active users of the godown's organization in the required roles whose scope covers the godown."""
    candidates = db.scalars(select(User).where(
        User.org_id == loc.org_id, User.is_active, User.role.in_(RECIPIENT_ROLES[severity])).order_by(User.id)).all()
    out = []
    for u in candidates:
        allowed = accessible_location_ids(db, u)
        if allowed is None or loc.id in allowed:
            out.append(u)
    return out


def _insert_notification(db: Session, user_id: int, **values) -> None:
    db.execute(pg_insert(Notification).values(user_id=user_id, created_at=utcnow(), **values)
               .on_conflict_do_nothing(constraint="uq_notifications_user_dedup"))


def handle_notification_event(db: Session, org_id: int, payload: dict) -> None:
    a = db.scalar(select(CapacityAlert).where(CapacityAlert.id == payload["alert_id"],
                                              CapacityAlert.org_id == org_id))
    if a is None:
        return
    loc = db.get(Location, a.location_id)
    severity = AlertSeverity(payload["severity"])
    key = payload["dedup_key"]
    pct = "unknown" if a.projected_pct is None else f"{a.projected_pct}%"
    if a.alert_type == AlertType.CAPACITY_DATA_QUALITY:
        title = f"{loc.code}: capacity cannot be determined"
        body = f"{loc.name}: {a.details.get('message', 'capacity data missing')}. Fix the data to resume monitoring."
    else:
        verb = "escalated to CRITICAL" if payload.get("event") == "escalated" else severity.value.upper()
        title = f"{loc.code}: capacity {verb} ({pct} projected)"
        body = (f"{loc.name} projected occupancy is {pct} of {a.unit} capacity "
                f"(warning {loc.alert_threshold_pct}%, critical {loc.critical_threshold_pct}%).")
    users = recipients(db, loc, severity)
    common = {"org_id": org_id, "severity": severity.value, "location_id": loc.id, "alert_id": a.id,
              "dedup_key": key}
    for u in users:
        _insert_notification(db, u.id, kind=a.alert_type.value, title=title, body=body, **common)
    if users:
        return
    # nobody eligible: record it and tell the organization's administrators instead
    roles = [r.value for r in RECIPIENT_ROLES[severity]]
    inserted = db.execute(pg_insert(NotificationDeliveryException).values(
        org_id=org_id, alert_id=a.id, location_id=loc.id, required_roles=roles, dedup_key=key, created_at=utcnow(),
        reason=f"No active user in roles {', '.join(roles)} is assigned to {loc.code}",
    ).on_conflict_do_nothing(constraint="uq_delivery_exceptions_dedup").returning(NotificationDeliveryException.id)
    ).scalar()
    if inserted is not None:
        audit.record(db, None, org_id, "notification.delivery_exception", "capacity_alert", a.id,
                     location_id=loc.id, data={"required_roles": roles, "dedup_key": key})
    admins = db.scalars(select(User).where(User.org_id == org_id, User.is_active,
                                           User.role == Role.SUPER_ADMIN)).all()
    for u in admins:
        _insert_notification(db, u.id, kind="delivery_exception", title=f"Undelivered alert: {title}",
                             body=f"No eligible recipient for this alert ({', '.join(roles)} at {loc.code}). "
                                  f"Assign staff to the godown. {body}", **common)
