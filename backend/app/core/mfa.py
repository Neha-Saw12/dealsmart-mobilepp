"""TOTP (RFC 6238: HMAC-SHA1, 6 digits, 30 s) primitives, secret encryption and recovery codes.

* TOTP secrets are stored AES-256-GCM encrypted (MFA_ENCRYPTION_KEY), bound to the user id as associated data (a
  ciphertext copied onto another account does not decrypt). Format: v1.<key id>.<base64(nonce | ciphertext)>; the key id
  lets MFA_ENCRYPTION_KEY_PREVIOUS decrypt during a rotation.
* Recovery codes have 50 bits of randomness and are stored only as salted SHA-256 hashes (a slow hash is unnecessary at
  that entropy; each check is constant-time).
* Replay: a TOTP time step is accepted at most once per account (users.mfa_last_step, compare-and-set in the service).
"""
import base64
import hashlib
import hmac
import logging
import os
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

log = logging.getLogger("dealsmart.mfa")

STEP_SECONDS = 30
DIGITS = 6
SKEW_STEPS = 1               # accept the previous / next step (device clock drift)
_RC_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O/1/I/L


class MfaKeyError(Exception):
    pass


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key_bytes(secret_b32: str) -> bytes:
    return base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8), casefold=True)


def totp_at(secret_b32: str, step: int) -> str:
    digest = hmac.new(_key_bytes(secret_b32), struct.pack(">Q", step), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS
    return str(code).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def match_step(secret_b32: str, code: str, now: float | None = None) -> int | None:
    """The time step the code belongs to (within the allowed skew), or None. Every candidate is compared in constant time."""
    code = (code or "").strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    base = current_step(now)
    found = None
    for step in range(base - SKEW_STEPS, base + SKEW_STEPS + 1):
        if hmac.compare_digest(totp_at(secret_b32, step), code):
            found = step
    return found


def otpauth_uri(secret_b32: str, account: str, issuer: str | None = None) -> str:
    issuer = issuer or settings.mfa_issuer
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret_b32}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}")


# --- secret encryption ----------------------------------------------------------------------------------------------

def _keys() -> list[bytes]:
    keys = []
    for v in (settings.mfa_encryption_key, settings.mfa_encryption_key_previous):
        if v:
            k = base64.b64decode(v)
            if len(k) != 32:
                raise MfaKeyError("MFA encryption keys must be 32 bytes")
            keys.append(k)
    if not keys:
        if settings.environment == "production":
            raise MfaKeyError("MFA_ENCRYPTION_KEY is not configured")
        # development / test only: derived from the JWT secret (production refuses to start without a real key)
        keys.append(hashlib.sha256(b"dealsmart-mfa-dev|" + settings.jwt_secret.encode()).digest())
    return keys


def _kid(key: bytes) -> str:
    return hashlib.sha256(b"kid|" + key).hexdigest()[:8]


def seal(text: str, context: str) -> str:
    """AES-256-GCM with MFA_ENCRYPTION_KEY; `context` is authenticated (a sealed value only opens in its own context)."""
    key = _keys()[0]
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, text.encode(), context.encode())
    return f"v1.{_kid(key)}.{base64.b64encode(nonce + ct).decode()}"


def unseal(token: str, context: str) -> str:
    try:
        version, kid, blob = token.split(".", 2)
    except ValueError:
        raise MfaKeyError("malformed sealed value") from None
    if version != "v1":
        raise MfaKeyError("unknown sealed value version")
    key = next((k for k in _keys() if _kid(k) == kid), None)
    if key is None:
        raise MfaKeyError("value was sealed with a key that is not configured")
    raw = base64.b64decode(blob)
    try:
        return AESGCM(key).decrypt(raw[:12], raw[12:], context.encode()).decode()
    except Exception:  # noqa: BLE001 - InvalidTag: wrong key / tampered / other context
        raise MfaKeyError("sealed value failed authentication") from None


def encrypt_secret(secret_b32: str, user_id: int) -> str:
    return seal(secret_b32, f"user:{user_id}")


def decrypt_secret(token: str, user_id: int) -> str:
    return unseal(token, f"user:{user_id}")


def needs_reencryption(token: str) -> bool:
    return token.split(".", 2)[1] != _kid(_keys()[0])


# --- recovery codes -------------------------------------------------------------------------------------------------

def new_recovery_code() -> str:
    raw = "".join(secrets.choice(_RC_ALPHABET) for _ in range(10))
    return f"{raw[:5]}-{raw[5:]}"


def normalize_recovery_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def hash_recovery_code(code: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    return f"{salt}${hashlib.sha256(f'{salt}|{normalize_recovery_code(code)}'.encode()).hexdigest()}"


def check_recovery_code(code: str, stored: str) -> bool:
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(hash_recovery_code(code, salt), stored)
