"""Staff two-factor authentication: enrollment, verification, recovery codes, disable / reset.

A wrong password or code in these management calls is a 400 (not 401: the session itself is still valid, and a 401
would sign the user out through the web BFF). Every state change bumps users.token_version (all other sessions end) and is audited. Code checks are rate limited by
the API layer (shared limiter); the checks here are replay-safe under concurrency (compare-and-set updates).
"""
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core import mfa as totp
from app.core.config import settings
from app.core.deps import mfa_required
from app.core.security import verify_password
from app.models import User, UserRecoveryCode
from app.models.common import utcnow
from app.services import audit
from app.services.transfers import TransferError

ENROLLMENT_MINUTES = 15


def _bump(user: User) -> None:
    user.token_version = (user.token_version or 0) + 1


def recovery_remaining(db: Session, user: User) -> int:
    return len(db.scalars(select(UserRecoveryCode.id).where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.used_at.is_(None))).all())


def status(db: Session, user: User, session_mfa: bool) -> dict:
    enabled = user.mfa_enabled_at is not None
    return {"enabled": enabled, "required": user.role.value in settings.mfa_enforced_roles, "enrolled_at": user.mfa_enabled_at,
            "session_verified": session_mfa, "enrollment_required": mfa_required(user) and not enabled,
            "recovery_codes_remaining": recovery_remaining(db, user) if enabled else 0}


def _require_password(db: Session, user: User, password: str, action: str) -> None:
    if not verify_password(password or "", user.password_hash):
        audit.record(db, user, user.org_id, "mfa.reauth_failed", "user", user.id, data={"action": action})
        db.commit()
        raise TransferError(400, "Password is incorrect")


def check_totp(db: Session, user: User, secret: str, code: str) -> bool:
    """Valid code for a time step newer than the last accepted one; the step is claimed atomically (no replay, even
    by two concurrent requests with the same code)."""
    step = totp.match_step(secret, code)
    if step is None:
        return False
    claimed = db.execute(update(User).where(User.id == user.id, or_(User.mfa_last_step.is_(None), User.mfa_last_step < step))
                         .values(mfa_last_step=step).execution_options(synchronize_session=False)).rowcount
    if claimed == 1:
        user.mfa_last_step = step
    return claimed == 1


def use_recovery_code(db: Session, user: User, code: str) -> bool:
    for rc in db.scalars(select(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id, UserRecoveryCode.used_at.is_(None))):
        if totp.check_recovery_code(code, rc.code_hash):
            used = db.execute(update(UserRecoveryCode).where(UserRecoveryCode.id == rc.id, UserRecoveryCode.used_at.is_(None))
                              .values(used_at=utcnow()).execution_options(synchronize_session=False)).rowcount
            return used == 1
    return False


def verify_second_factor(db: Session, user: User, code: str | None, recovery_code: str | None) -> str | None:
    """'otp' | 'rcode' when accepted, None otherwise. Caller commits."""
    if user.mfa_enabled_at is None or not user.mfa_secret_enc:
        return None
    if code:
        return "otp" if check_totp(db, user, totp.decrypt_secret(user.mfa_secret_enc, user.id), code) else None
    if recovery_code:
        return "rcode" if use_recovery_code(db, user, recovery_code) else None
    return None


def _new_codes(db: Session, user: User) -> list[str]:
    db.execute(UserRecoveryCode.__table__.delete().where(UserRecoveryCode.user_id == user.id))
    codes = [totp.new_recovery_code() for _ in range(settings.mfa_recovery_code_count)]
    db.add_all([UserRecoveryCode(user_id=user.id, code_hash=totp.hash_recovery_code(c)) for c in codes])
    return codes


def start_enrollment(db: Session, user: User, password: str) -> dict:
    if user.mfa_enabled_at is not None:
        raise TransferError(409, "Two-factor authentication is already enabled")
    _require_password(db, user, password, "enroll")
    secret = totp.new_secret()
    user.mfa_pending_secret_enc = totp.encrypt_secret(secret, user.id)
    user.mfa_pending_at = utcnow()
    audit.record(db, user, user.org_id, "mfa.enrollment_started", "user", user.id)
    db.commit()
    # the secret is shown once, for the authenticator app; it is never returned again
    return {"secret": secret, "otpauth_uri": totp.otpauth_uri(secret, user.email), "digits": totp.DIGITS, "period": totp.STEP_SECONDS}


def confirm_enrollment(db: Session, user: User, code: str) -> list[str]:
    if user.mfa_enabled_at is not None:
        raise TransferError(409, "Two-factor authentication is already enabled")
    if not user.mfa_pending_secret_enc or user.mfa_pending_at is None or \
            (utcnow() - user.mfa_pending_at).total_seconds() > ENROLLMENT_MINUTES * 60:
        raise TransferError(409, "Start enrollment again: no pending setup, or it expired")
    secret = totp.decrypt_secret(user.mfa_pending_secret_enc, user.id)
    if not check_totp(db, user, secret, code):
        audit.record(db, user, user.org_id, "mfa.verify_failed", "user", user.id, data={"stage": "enroll"})
        db.commit()
        raise TransferError(400, "Invalid code")
    user.mfa_secret_enc, user.mfa_pending_secret_enc, user.mfa_pending_at = user.mfa_pending_secret_enc, None, None
    user.mfa_enabled_at = utcnow()
    codes = _new_codes(db, user)
    _bump(user)        # every session (including this password-only one) ends: sign in again with the second factor
    audit.record(db, user, user.org_id, "mfa.enabled", "user", user.id, data={"recovery_codes": len(codes)})
    db.commit()
    return codes


def _require_factor(db: Session, user: User, password: str, code: str | None, recovery_code: str | None, action: str) -> str:
    _require_password(db, user, password, action)
    method = verify_second_factor(db, user, code, recovery_code)
    if method is None:
        audit.record(db, user, user.org_id, "mfa.verify_failed", "user", user.id, data={"stage": action})
        db.commit()
        raise TransferError(400, "Invalid code")
    return method


def regenerate_codes(db: Session, user: User, password: str, code: str | None, recovery_code: str | None) -> list[str]:
    if user.mfa_enabled_at is None:
        raise TransferError(409, "Two-factor authentication is not enabled")
    method = _require_factor(db, user, password, code, recovery_code, "regenerate_codes")
    codes = _new_codes(db, user)
    _bump(user)
    audit.record(db, user, user.org_id, "mfa.recovery_codes_regenerated", "user", user.id, data={"method": method})
    db.commit()
    return codes


def _clear(db: Session, user: User) -> None:
    user.mfa_secret_enc = user.mfa_pending_secret_enc = None
    user.mfa_enabled_at = user.mfa_pending_at = None
    user.mfa_last_step = None
    db.execute(UserRecoveryCode.__table__.delete().where(UserRecoveryCode.user_id == user.id))
    _bump(user)


def disable(db: Session, user: User, password: str, code: str | None, recovery_code: str | None) -> None:
    if user.mfa_enabled_at is None:
        raise TransferError(409, "Two-factor authentication is not enabled")
    if user.role.value in settings.mfa_enforced_roles:
        raise TransferError(403, "Two-factor authentication is mandatory for your role; ask an administrator to reset it if you lost your device")
    method = _require_factor(db, user, password, code, recovery_code, "disable")
    _clear(db, user)
    audit.record(db, user, user.org_id, "mfa.disabled", "user", user.id, data={"method": method})
    db.commit()


def admin_reset(db: Session, actor: User | None, user: User, reason: str) -> None:
    """Lost device and no recovery codes: an administrator (or the break-glass CLI, actor=None) removes the factor. The
    user's sessions end; an enforced role must enroll again at the next sign-in."""
    _clear(db, user)
    audit.record(db, actor, user.org_id, "mfa.reset", "user", user.id, data={"reason": reason[:500], "by": "cli" if actor is None else "admin"})
    db.commit()


def reencrypt_all(db: Session) -> int:
    """Key rotation: re-encrypt every stored secret with the current MFA_ENCRYPTION_KEY (PREVIOUS still decrypts)."""
    n = 0
    for u in db.scalars(select(User).where(or_(User.mfa_secret_enc.is_not(None), User.mfa_pending_secret_enc.is_not(None)))):
        for col in ("mfa_secret_enc", "mfa_pending_secret_enc"):
            v = getattr(u, col)
            if v and totp.needs_reencryption(v):
                setattr(u, col, totp.encrypt_secret(totp.decrypt_secret(v, u.id), u.id))
                n += 1
    db.commit()
    return n
