"""File storage abstraction for delivery evidence. LocalStorage today; an S3-compatible class can implement the same
two methods. Keys are random; content never leaves storage except through an authorized, signed request."""
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from app.core.config import settings

ALLOWED = {"image/jpeg": (b"\xff\xd8\xff",), "image/png": (b"\x89PNG\r\n\x1a\n",), "image/webp": (b"RIFF",)}


class StorageError(Exception):
    pass


def sniff(data: bytes, declared: str) -> str:
    """Validates type by magic bytes (not by the declared header) and size."""
    if len(data) == 0 or len(data) > settings.max_upload_bytes:
        raise StorageError(f"File must be 1 byte to {settings.max_upload_bytes // 1_000_000} MB")
    if declared not in ALLOWED:
        raise StorageError("Only JPEG, PNG or WebP images are accepted")
    ok = any(data.startswith(m) for m in ALLOWED[declared])
    if declared == "image/webp":
        ok = ok and data[8:12] == b"WEBP"
    if not ok:
        raise StorageError("File content does not match its declared image type")
    return declared


class LocalStorage:
    def __init__(self, base: str | None = None):
        self.base = Path(base or settings.file_storage_dir).resolve()

    def put(self, data: bytes) -> str:
        key = f"{secrets.token_hex(2)}/{secrets.token_urlsafe(24)}"
        path = self.base / key
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return key

    def get(self, key: str) -> bytes:
        path = (self.base / key).resolve()
        if self.base not in path.parents:
            raise StorageError("Invalid storage key")
        return path.read_bytes()


def storage() -> LocalStorage:
    return LocalStorage()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- signed, short-lived, user-bound links ---------------------------------------------------------------

def _sig(file_id: int, user_id: int, exp: int) -> str:
    msg = f"delivery-file:{file_id}:{user_id}:{exp}".encode()
    return hmac.new(settings.jwt_secret.encode(), msg, hashlib.sha256).hexdigest()


def sign(file_id: int, user_id: int, ttl: int = 300) -> tuple[str, int]:
    exp = int(time.time()) + ttl
    return _sig(file_id, user_id, exp), exp


def verify(file_id: int, user_id: int, exp: int, sig: str) -> bool:
    return exp >= int(time.time()) and hmac.compare_digest(_sig(file_id, user_id, exp), sig)
