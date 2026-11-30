import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt

from app.core.config import settings

MAX_PASSWORD_BYTES = 72   # bcrypt only uses the first 72 bytes; bcrypt>=5 raises on longer input
_DUMMY_HASH = bcrypt.hashpw(b"timing-equaliser-not-a-password", bcrypt.gensalt()).decode()


def hash_password(password: str) -> str:
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Passwords are limited to {MAX_PASSWORD_BYTES} bytes")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    """Never raises: over-long input or a malformed hash is simply a failed check (no 500, same cost)."""
    raw = password.encode()
    if len(raw) > MAX_PASSWORD_BYTES:
        bcrypt.checkpw(b"x", _DUMMY_HASH.encode())
        return False
    try:
        return bcrypt.checkpw(raw, hashed.encode())
    except ValueError:
        return False


def burn_password_check(password: str) -> None:
    """Spend the same bcrypt work when the account does not exist, so response time does not reveal valid e-mails."""
    verify_password(password[:MAX_PASSWORD_BYTES], _DUMMY_HASH)


def create_access_token(user_id: int, org_id: int, version: int = 0, amr: Sequence[str] = ("pwd",)) -> str:
    """amr (RFC 8176) records how the session was authenticated: ["pwd"] = password only, ["pwd", "otp" | "rcode",
    "mfa"] = password plus a second factor. Roles in MFA_ENFORCED_ROLES need "mfa" (see deps.get_current_user)."""
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "org": org_id,
        "ver": version,  # must equal users.token_version (session invalidation)
        "amr": list(amr),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_mfa_challenge(user_id: int, org_id: int, version: int) -> str:
    """Issued after a correct password when the account has two-factor authentication. kind=mfa_challenge is rejected
    by every staff and customer dependency; it is only accepted by POST /auth/login/mfa, once (jti)."""
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "org": org_id, "ver": version, "kind": "mfa_challenge", "jti": uuid.uuid4().hex,
               "iat": now, "exp": now + timedelta(minutes=settings.mfa_challenge_minutes)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_customer_token(customer_id: int, org_id: int, version: int = 0) -> str:
    """Customer tokens carry kind=customer and are rejected by every staff endpoint (see deps.get_current_user).
    `ver` must equal customers.token_version (password reset / change and sign-out-everywhere invalidate tokens).
    Customer sessions remain valid for customer_token_days (default 180 days) until the customer signs out."""
    now = datetime.now(UTC)
    payload = {"sub": str(customer_id), "org": org_id, "kind": "customer", "ver": version, "iat": now,
               "exp": now + timedelta(days=settings.customer_token_days)}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    """Signature, algorithm (pinned, so 'none' / key-confusion tokens fail) and the presence of exp / iat / sub are enforced."""
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm], options={"require": ["exp", "iat", "sub"]})
