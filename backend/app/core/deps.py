from collections.abc import Callable

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.permissions import Perm, Role, has_permission
from app.core.security import decode_access_token
from app.models import Location, User

bearer = HTTPBearer(auto_error=False)


def mfa_required(user: User) -> bool:
    return user.role.value in settings.mfa_enforced_roles or user.mfa_enabled_at is not None


def get_session_user(
    request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)
) -> User:
    """Any valid staff session, including a password-only session of an account that still has to enroll in
    two-factor authentication. Used ONLY by /auth/me, /auth/mfa/* and sign-out; everything else uses get_current_user."""
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    if creds is None:
        raise unauthorized
    try:
        payload = decode_access_token(creds.credentials)
    except jwt.PyJWTError:
        raise unauthorized
    if payload.get("kind") is not None:  # customer (or any non-staff) tokens never authenticate staff APIs
        raise unauthorized
    user = db.get(User, int(payload["sub"]))
    if user is None or not user.is_active or user.org_id != payload.get("org"):
        raise unauthorized
    if payload.get("ver", 0) != user.token_version:  # sessions revoked after this token was issued
        raise unauthorized
    request.state.amr = payload.get("amr") or ["pwd"]

    return user


def session_has_mfa(request: Request) -> bool:
    return "mfa" in getattr(request.state, "amr", ())


def get_current_user(request: Request, user: User = Depends(get_session_user)) -> User:
    """A staff session allowed to use the API. Accounts that require two-factor authentication (enforced roles, or
    enrolled voluntarily) must have completed it in this session; a password-only session of an enforced role that
    has not enrolled yet is limited to enrollment (403 here)."""
    if mfa_required(user) and not session_has_mfa(request):
        if user.mfa_enabled_at is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Two-factor authentication enrollment required",
                                headers={"X-MFA-Required": "enroll"})
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return user


def require_permission(*perms: Perm) -> Callable[[User], User]:
    def checker(user: User = Depends(get_current_user)) -> User:
        if not any(has_permission(user.role, p) for p in perms):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions")
        return user
    return checker


def require_idempotency_key(idempotency_key: str = Header(..., min_length=8, max_length=100)) -> str:
    return idempotency_key


def accessible_location_ids(db: Session, user: User) -> set[int] | None:
    """None means unrestricted within the user's organization (super admin)."""
    if user.role == Role.SUPER_ADMIN:
        return None
    region_ids = [r.id for r in user.regions]
    direct_ids = [loc.id for loc in user.locations]
    stmt = select(Location.id).where(
        Location.org_id == user.org_id,
        or_(Location.region_id.in_(region_ids), Location.id.in_(direct_ids)),
    )
    return set(db.scalars(stmt))


def accessible_region_ids(user: User) -> set[int] | None:
    if user.role == Role.SUPER_ADMIN:
        return None
    return {r.id for r in user.regions}


def get_scoped_location(db: Session, user: User, location_id: int) -> Location:
    """Loads a location the user may access. Returns 404 (not 403) to avoid leaking existence."""
    loc = db.get(Location, location_id)
    allowed = accessible_location_ids(db, user)
    if loc is None or loc.org_id != user.org_id or (allowed is not None and loc.id not in allowed):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Location not found")
    return loc
