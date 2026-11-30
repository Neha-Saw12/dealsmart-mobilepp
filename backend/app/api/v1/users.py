"""Staff users: create, edit, role change, region / branch / godown reassignment, activation, session revocation, history.

Rules enforced here (the UI only mirrors them):
  * organization isolation and scope: an actor only sees users assigned inside their own scope;
  * no privilege escalation: the actor must be allowed to assign both the user's current role and the new role
    (ASSIGNABLE_ROLES), and non-super-admins may only manage users whose assignments lie entirely within their scope;
  * nobody changes their own role, scope or active state;
  * the organization always keeps at least one active super admin;
  * deactivation, role / scope changes and explicit revocation bump users.token_version, so every existing session
    of that user stops working immediately;
  * every change is written to the append-only audit log with before / after values.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import accessible_location_ids, accessible_region_ids, require_permission
from app.core.permissions import ASSIGNABLE_ROLES, Perm, Role
from app.core.security import hash_password
from app.models import AuditEvent, Location, Region, User
from app.models.org import user_locations, user_regions
from app.schemas import AuditOut, MfaResetIn, UserAssignmentsIn, UserCreate, UserOut, UserRoleIn, UserUpdate, user_out
from app.services import audit
from app.services import mfa as mfa_svc

router = APIRouter(prefix="/users", tags=["users"])


def _visible_users_stmt(db: Session, actor: User):
    stmt = select(User).where(User.org_id == actor.org_id)
    loc_ids = accessible_location_ids(db, actor)
    if loc_ids is None:
        return stmt
    region_ids = accessible_region_ids(actor) or set()
    in_regions = select(user_regions.c.user_id).where(user_regions.c.region_id.in_(region_ids))
    in_locs = select(user_locations.c.user_id).where(user_locations.c.location_id.in_(loc_ids))
    return stmt.where(User.id.in_(in_regions) | User.id.in_(in_locs))


def _get_visible_user(db: Session, actor: User, user_id: int, lock: bool = False) -> User:
    stmt = _visible_users_stmt(db, actor).where(User.id == user_id)
    if lock:
        stmt = stmt.with_for_update(of=User).execution_options(populate_existing=True)
    user = db.scalar(stmt)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return user


def _resolve_assignment(db: Session, actor: User, role: Role, region_ids: list[int], location_ids: list[int]):
    """Validates a role's assignments against the org and the actor's own scope (same rules as creation)."""
    if role != Role.SUPER_ADMIN and not (region_ids or location_ids):
        raise HTTPException(422, "Non-super-admin users must be assigned regions or locations")
    if role != Role.REGIONAL_ADMIN and region_ids:
        raise HTTPException(422, "Only regional admins are assigned whole regions")
    if role == Role.SUPER_ADMIN and (region_ids or location_ids):
        raise HTTPException(422, "Super admins cover the whole organization; do not assign regions or locations")
    regions = list(db.scalars(select(Region).where(Region.org_id == actor.org_id, Region.id.in_(region_ids))))
    locations = list(db.scalars(select(Location).where(Location.org_id == actor.org_id, Location.id.in_(location_ids))))
    allowed_regions = accessible_region_ids(actor)
    allowed_locs = accessible_location_ids(db, actor)
    if len(regions) != len(set(region_ids)) or (allowed_regions is not None and any(r.id not in allowed_regions for r in regions)):
        raise HTTPException(422, "Invalid region assignment")
    if len(locations) != len(set(location_ids)) or (allowed_locs is not None and any(loc.id not in allowed_locs for loc in locations)):
        raise HTTPException(422, "Invalid location assignment")
    return regions, locations


def _check_manageable(db: Session, actor: User, user: User, *, self_ok: bool = False) -> None:
    if user.id == actor.id and not self_ok:
        raise HTTPException(422, "You cannot change your own role, assignments or status")
    if user.id != actor.id and user.role not in ASSIGNABLE_ROLES.get(actor.role, frozenset()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cannot modify this user")
    allowed_regions = accessible_region_ids(actor)
    allowed_locs = accessible_location_ids(db, actor)
    if user.id != actor.id and allowed_locs is not None and (
            any(r.id not in (allowed_regions or set()) for r in user.regions) or any(loc.id not in allowed_locs for loc in user.locations)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This user also has assignments outside your scope")


def _keep_a_super_admin(db: Session, user: User) -> None:
    others = db.scalar(select(func.count(User.id)).where(User.org_id == user.org_id, User.role == Role.SUPER_ADMIN,
                                                         User.is_active, User.id != user.id))
    if not others:
        raise HTTPException(409, "The organization must keep at least one active super admin")


def _snapshot(u: User) -> dict:
    return {"role": u.role.value, "is_active": u.is_active, "region_ids": sorted(r.id for r in u.regions),
            "location_ids": sorted(loc.id for loc in u.locations)}


def _revoke(user: User) -> None:
    user.token_version = (user.token_version or 0) + 1


@router.get("", response_model=list[UserOut])
def list_users(
    limit: int = Query(50, le=200), offset: int = 0, q: str | None = Query(None, max_length=100), role: Role | None = None,
    is_active: bool | None = None, db: Session = Depends(get_db), actor: User = Depends(require_permission(Perm.USERS_READ)),
):
    stmt = _visible_users_stmt(db, actor)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(User.full_name.ilike(like) | User.email.ilike(like))
    if role is not None:
        stmt = stmt.where(User.role == role)
    if is_active is not None:
        stmt = stmt.where(User.is_active.is_(is_active))
    users = db.scalars(stmt.order_by(User.id).limit(limit).offset(offset))
    return [user_out(u) for u in users]


@router.post("", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, db: Session = Depends(get_db),
                actor: User = Depends(require_permission(Perm.USERS_WRITE))):
    if body.role not in ASSIGNABLE_ROLES.get(actor.role, frozenset()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Cannot assign role {body.role}")
    regions, locations = _resolve_assignment(db, actor, body.role, body.region_ids, body.location_ids)
    user = User(org_id=actor.org_id, email=body.email.lower(), full_name=body.full_name,
                phone=body.phone, password_hash=hash_password(body.password), role=body.role,
                regions=regions, locations=locations)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    audit.record(db, actor, actor.org_id, "user.create", "user", user.id,
                 data={"role": body.role.value, "region_ids": body.region_ids,
                       "location_ids": body.location_ids})
    db.commit()
    return user_out(user)


@router.get("/{user_id}", response_model=UserOut)
def get_user(user_id: int, db: Session = Depends(get_db), actor: User = Depends(require_permission(Perm.USERS_READ))):
    return user_out(_get_visible_user(db, actor, user_id))


@router.patch("/{user_id}", response_model=UserOut)
def update_user(user_id: int, body: UserUpdate, db: Session = Depends(get_db),
                actor: User = Depends(require_permission(Perm.USERS_WRITE))):
    user = _get_visible_user(db, actor, user_id, lock=True)
    changes = body.model_dump(exclude_unset=True)
    status_change = "is_active" in changes and changes["is_active"] != user.is_active
    _check_manageable(db, actor, user, self_ok=not status_change)
    if status_change and not changes["is_active"] and user.role == Role.SUPER_ADMIN:
        _keep_a_super_admin(db, user)
    before = {k: getattr(user, k) for k in changes}
    for field, value in changes.items():
        setattr(user, field, value)
    if status_change and not changes["is_active"]:
        _revoke(user)  # sessions end now, not when the token would expire
    audit.record(db, actor, actor.org_id, "user.update", "user", user.id, data={"before": before, "after": changes})
    db.commit()
    return user_out(user)


@router.put("/{user_id}/role", response_model=UserOut)
def change_role(user_id: int, body: UserRoleIn, db: Session = Depends(get_db),
                actor: User = Depends(require_permission(Perm.USERS_WRITE))):
    user = _get_visible_user(db, actor, user_id, lock=True)
    _check_manageable(db, actor, user)
    if body.role not in ASSIGNABLE_ROLES.get(actor.role, frozenset()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Cannot assign role {body.role}")
    if user.role == Role.SUPER_ADMIN and body.role != Role.SUPER_ADMIN:
        _keep_a_super_admin(db, user)
    regions, locations = _resolve_assignment(db, actor, body.role, body.region_ids, body.location_ids)
    before = _snapshot(user)
    user.role, user.regions, user.locations = body.role, regions, locations
    _revoke(user)  # permissions changed: the user signs in again with the new role
    audit.record(db, actor, actor.org_id, "user.role_change", "user", user.id,
                 data={"before": before, "after": _snapshot(user), "reason": body.reason})
    db.commit()
    return user_out(user)


@router.put("/{user_id}/assignments", response_model=UserOut)
def change_assignments(user_id: int, body: UserAssignmentsIn, db: Session = Depends(get_db),
                       actor: User = Depends(require_permission(Perm.USERS_WRITE))):
    """Reassigns regions (regional admins) and branches / godowns (location-scoped roles)."""
    user = _get_visible_user(db, actor, user_id, lock=True)
    _check_manageable(db, actor, user)
    regions, locations = _resolve_assignment(db, actor, user.role, body.region_ids, body.location_ids)
    before = _snapshot(user)
    user.regions, user.locations = regions, locations
    _revoke(user)  # scope changed: open sessions must not keep the old scope
    audit.record(db, actor, actor.org_id, "user.reassign", "user", user.id,
                 data={"before": before, "after": _snapshot(user), "reason": body.reason})
    db.commit()
    return user_out(user)


@router.post("/{user_id}/revoke-sessions", status_code=204)
def revoke_sessions(user_id: int, db: Session = Depends(get_db), actor: User = Depends(require_permission(Perm.USERS_WRITE))):
    user = _get_visible_user(db, actor, user_id, lock=True)
    _check_manageable(db, actor, user, self_ok=True)
    _revoke(user)
    audit.record(db, actor, actor.org_id, "user.sessions_revoked", "user", user.id, data={})
    db.commit()


@router.get("/{user_id}/history", response_model=list[AuditOut])
def user_history(user_id: int, limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db),
                 actor: User = Depends(require_permission(Perm.USERS_READ))):
    """Audit trail of changes made TO this user (create, edits, role / scope changes, activation, revocations)."""
    user = _get_visible_user(db, actor, user_id)
    return db.scalars(select(AuditEvent).where(AuditEvent.org_id == actor.org_id, AuditEvent.entity_type == "user",
                                               AuditEvent.entity_id == str(user.id))
                      .order_by(AuditEvent.id.desc()).limit(limit).offset(offset)).all()


@router.post("/{user_id}/mfa/reset", status_code=204)
def reset_user_mfa(user_id: int, body: MfaResetIn, db: Session = Depends(get_db),
                   actor: User = Depends(require_permission(Perm.USERS_WRITE))):
    """Lost authenticator and no recovery codes: removes the user's second factor and ends their sessions (they enroll
    again at the next sign-in). Only for users the actor may manage, never the actor's own account (use a recovery
    code, or another administrator). The actor's own session must have passed two-factor authentication."""
    user = _get_visible_user(db, actor, user_id, lock=True)
    if user.id == actor.id:
        raise HTTPException(422, "You cannot reset your own two-factor authentication")
    _check_manageable(db, actor, user)
    if user.mfa_enabled_at is None and user.mfa_pending_secret_enc is None:
        raise HTTPException(409, "Two-factor authentication is not enabled for this user")
    mfa_svc.admin_reset(db, actor, user, body.reason)
