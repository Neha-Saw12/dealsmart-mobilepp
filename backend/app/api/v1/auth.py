"""Staff authentication.

POST /auth/login           password. Accounts with two-factor authentication get an MFA challenge (200, mfa_required)
                           instead of a token; enforced roles that have not enrolled get a password-only session that
                           can only reach /auth/me, /auth/mfa/* and sign-out (enrollment).
POST /auth/login/mfa       challenge + TOTP code (or one recovery code) -> access token
GET  /auth/mfa             two-factor status;  POST /auth/mfa/enroll, /enroll/confirm, /recovery-codes, /disable
Failed passwords and failed codes are rate limited in the shared limiter (all workers) and audited.
"""
import ipaddress
import logging

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_session_user, session_has_mfa
from app.core.permissions import ROLE_PERMISSIONS
from app.core.ratelimit import limiter
from app.core.security import (
    burn_password_check, create_access_token, create_mfa_challenge, decode_access_token, verify_password,
)
from app.models import Organization, User
from app.schemas import (
    LoginIn, MfaChallengeOut, MfaCodeIn, MfaFactorIn, MfaLoginIn, MfaPasswordIn, TokenOut, user_out,
)
from app.services import audit
from app.services import mfa as mfa_svc

router = APIRouter(prefix="/auth", tags=["auth"])


log = logging.getLogger("dealsmart.auth")


def _trusted(peer: str) -> bool:
    """TRUSTED_PROXIES entries are addresses or CIDR ranges (e.g. the private network of the web container)."""
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for entry in settings.trusted_proxies:
        try:
            if addr in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def client_ip(request: Request) -> str:
    """Peer address; behind a trusted proxy (the admin BFF / load balancer) the last X-Forwarded-For hop, which that
    proxy appended itself. Earlier, client-supplied hops are ignored."""
    peer = request.client.host if request.client else "?"
    xff = request.headers.get("x-forwarded-for")
    if xff and _trusted(peer):
        last = xff.split(",")[-1].strip()
        return last[:64] or peer
    return peer


def login_limits(ip: str, account_key: str) -> list[tuple[str, int]]:
    """Brute-force protection: per account (rotating addresses must not help) and per client address (any account)."""
    return [(f"login:acct:{account_key}", settings.staff_login_failures_per_minute),
            (f"login:ip:{ip}", settings.login_failures_per_ip_per_minute)]


def mfa_limits(user_id: int) -> list[tuple[str, int]]:
    return [(f"mfa:user:{user_id}", settings.mfa_failures_per_window)]


def _acquire(limits, window: float, what: str) -> str:
    """Reserve one attempt atomically in every window; it is released again when the attempt succeeds, so only
    failures count - and N concurrent guesses on N workers can never exceed the limit."""
    token = limiter.acquire(limits, window)
    if token is None:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, f"Too many failed {what}; try again later")
    return token


def _release(limits, token: str) -> None:
    limiter.release([k for k, _ in limits], token)


@router.post("/login", response_model=TokenOut | MfaChallengeOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    limits = login_limits(ip, f"staff|{body.org_code.lower()}|{body.email.lower()}")
    attempt = _acquire(limits, 60, "sign-in attempts")
    user = db.scalar(select(User).join(Organization, Organization.id == User.org_id).where(
        Organization.code == body.org_code, User.email == body.email.lower()
    ))
    if user is None:
        burn_password_check(body.password)
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        log.warning("staff login failed", extra={"event": "auth.login_failed", "org_code": body.org_code, "known_account": user is not None})
        if user is not None:
            audit.record(db, None, user.org_id, "auth.login_failed", "user", user.id, data={"ip": ip})
            db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    _release(limits, attempt)          # a correct password is not a failed attempt
    if user.mfa_enabled_at is not None:
        audit.record(db, None, user.org_id, "auth.mfa_challenge", "user", user.id, data={"ip": ip})
        db.commit()
        return MfaChallengeOut(mfa_token=create_mfa_challenge(user.id, user.org_id, user.token_version),
                               expires_in=settings.mfa_challenge_minutes * 60)
    audit.record(db, user, user.org_id, "auth.login", "user", user.id,
                 data={"ip": ip, "amr": ["pwd"], "mfa_enrollment_required": user.role.value in settings.mfa_enforced_roles})
    db.commit()
    return TokenOut(access_token=create_access_token(user.id, user.org_id, user.token_version))


@router.post("/login/mfa", response_model=TokenOut)
def login_mfa(body: MfaLoginIn, request: Request, db: Session = Depends(get_db)):
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired sign-in; start again")
    try:
        claims = decode_access_token(body.mfa_token)
    except jwt.PyJWTError:
        raise unauthorized
    if claims.get("kind") != "mfa_challenge" or not claims.get("jti"):
        raise unauthorized
    user = db.get(User, int(claims["sub"]))
    if user is None or not user.is_active or user.org_id != claims.get("org") or claims.get("ver") != user.token_version \
            or user.mfa_enabled_at is None:
        raise unauthorized
    if bool(body.code) == bool(body.recovery_code):
        raise HTTPException(422, "Send exactly one of code or recovery_code")
    ip = client_ip(request)
    limits = mfa_limits(user.id)
    attempt = _acquire(limits, settings.mfa_failure_window_seconds, "verification codes")
    method = mfa_svc.verify_second_factor(db, user, body.code, body.recovery_code)
    if method is None:
        db.rollback()
        audit.record(db, None, user.org_id, "mfa.verify_failed", "user", user.id, data={"stage": "login", "ip": ip})
        db.commit()
        log.warning("staff mfa failed", extra={"event": "mfa.verify_failed", "user_id": user.id})
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid code")
    # a challenge completes once: a second use (even with another valid code) is refused, on every worker
    if not limiter.hit(f"mfa:jti:{claims['jti']}", 1, settings.mfa_challenge_minutes * 60 + 60):
        db.rollback()
        raise unauthorized
    _release(limits, attempt)
    if method == "rcode":
        user.token_version = (user.token_version or 0) + 1    # recovery code = lost device: end every other session
        audit.record(db, user, user.org_id, "mfa.recovery_code_used", "user", user.id,
                     data={"remaining": mfa_svc.recovery_remaining(db, user)})
    audit.record(db, user, user.org_id, "auth.login", "user", user.id, data={"ip": ip, "amr": ["pwd", method, "mfa"]})
    db.commit()
    return TokenOut(access_token=create_access_token(user.id, user.org_id, user.token_version, amr=("pwd", method, "mfa")))


@router.get("/me")
def me(request: Request, user: User = Depends(get_session_user), db: Session = Depends(get_db)):
    org = db.get(Organization, user.org_id)
    st = mfa_svc.status(db, user, session_has_mfa(request))
    limited = st["enrollment_required"] or (st["enabled"] and not st["session_verified"])
    return {**user_out(user).model_dump(),
            # a session limited to enrollment carries no permissions (the API refuses them anyway)
            "permissions": [] if limited else sorted(p.value for p in ROLE_PERMISSIONS[user.role]),
            "organization": {"id": org.id, "code": org.code, "name": org.name},
            "mfa": {k: st[k] for k in ("enabled", "required", "enrollment_required", "session_verified")}}


@router.post("/sessions/revoke", status_code=204)
def revoke_my_sessions(user: User = Depends(get_session_user), db: Session = Depends(get_db)):
    """'Sign out everywhere': invalidates every token of the caller, including the current one."""
    user.token_version = (user.token_version or 0) + 1
    audit.record(db, user, user.org_id, "user.sessions_revoked", "user", user.id, data={"self": True})
    db.commit()


# --- two-factor management (own account) --------------------------------------------------------------------------

def _verified_session(request: Request, user: User) -> None:
    """Changing an existing factor needs a session that passed it (only first enrollment works from a password session)."""
    if user.mfa_enabled_at is not None and not session_has_mfa(request):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")


@router.get("/mfa")
def mfa_status(request: Request, user: User = Depends(get_session_user), db: Session = Depends(get_db)):
    return mfa_svc.status(db, user, session_has_mfa(request))


@router.post("/mfa/enroll")
def mfa_enroll(body: MfaPasswordIn, user: User = Depends(get_session_user), db: Session = Depends(get_db)):
    """Starts enrollment (password re-entered). Returns the secret ONCE, for the authenticator app."""
    limits = mfa_limits(user.id)
    attempt = _acquire(limits, settings.mfa_failure_window_seconds, "verification attempts")
    out = mfa_svc.start_enrollment(db, user, body.password)
    _release(limits, attempt)
    return out


@router.post("/mfa/enroll/confirm")
def mfa_enroll_confirm(body: MfaCodeIn, user: User = Depends(get_session_user), db: Session = Depends(get_db)):
    """Enables two-factor authentication and returns the recovery codes ONCE. Every session ends (including this one)."""
    limits = mfa_limits(user.id)
    attempt = _acquire(limits, settings.mfa_failure_window_seconds, "verification codes")
    codes = mfa_svc.confirm_enrollment(db, user, body.code)
    _release(limits, attempt)
    return {"enabled": True, "recovery_codes": codes, "sessions_revoked": True}


@router.post("/mfa/recovery-codes")
def mfa_recovery_codes(body: MfaFactorIn, request: Request, user: User = Depends(get_session_user), db: Session = Depends(get_db)):
    _verified_session(request, user)
    limits = mfa_limits(user.id)
    attempt = _acquire(limits, settings.mfa_failure_window_seconds, "verification codes")
    codes = mfa_svc.regenerate_codes(db, user, body.password, body.code, body.recovery_code)
    _release(limits, attempt)
    return {"recovery_codes": codes, "sessions_revoked": True}


@router.post("/mfa/disable", status_code=204)
def mfa_disable(body: MfaFactorIn, request: Request, user: User = Depends(get_session_user), db: Session = Depends(get_db)):
    _verified_session(request, user)
    limits = mfa_limits(user.id)
    attempt = _acquire(limits, settings.mfa_failure_window_seconds, "verification codes")
    mfa_svc.disable(db, user, body.password, body.code, body.recovery_code)
    _release(limits, attempt)
