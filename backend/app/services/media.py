"""Catalog media: validated image processing + storage abstraction (local disk or S3-compatible object storage).

Upload pipeline (never trusts the client):
  size limit -> magic-byte sniffing (JPEG / PNG / WebP only) -> Pillow decode with a pixel-count bomb guard ->
  full decode (`load`) -> EXIF orientation applied -> re-encoded to WebP (drops EXIF / metadata / polyglot payloads)
  -> resized to IMAGE_MAX_SIDE + a thumbnail of IMAGE_THUMB_SIDE.
Keys are random; nothing user-supplied reaches a path or object key.
"""
import hashlib
import io
import secrets
import warnings
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.config import settings

MAGIC = {b"\xff\xd8\xff": "JPEG", b"\x89PNG\r\n\x1a\n": "PNG"}


class MediaError(Exception):
    pass


class ProcessedImage:
    def __init__(self, main: bytes, thumb: bytes, width: int, height: int, sha256: str):
        self.main, self.thumb, self.width, self.height, self.sha256 = main, thumb, width, height, sha256


def _sniff(data: bytes) -> str:
    for magic, fmt in MAGIC.items():
        if data.startswith(magic):
            return fmt
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    raise MediaError("Only JPEG, PNG or WebP images are accepted")


def process_image(data: bytes) -> ProcessedImage:
    if not data or len(data) > settings.max_image_bytes:
        raise MediaError(f"Image must be between 1 byte and {settings.max_image_bytes // 1_000_000} MB")
    declared = _sniff(data)
    Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
    warnings.simplefilter("error", Image.DecompressionBombWarning)   # between 1x and 2x the limit: refuse too
    try:
        with Image.open(io.BytesIO(data), formats=[declared]) as probe:   # only the sniffed decoder
            if probe.format != declared:
                raise MediaError("File content does not match an allowed image type")
            if probe.width * probe.height > settings.max_image_pixels:
                raise MediaError("Image dimensions are too large")
            probe.verify()                                   # structural check
        with Image.open(io.BytesIO(data), formats=[declared]) as img:
            img.load()                                       # full decode (truncated / corrupt files fail here)
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
            main = img.copy()
            main.thumbnail((settings.image_max_side, settings.image_max_side))
            thumb = img.copy()
            thumb.thumbnail((settings.image_thumb_side, settings.image_thumb_side))
    except MediaError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as e:
        raise MediaError("Image dimensions are too large") from e
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise MediaError("The file is not a valid image") from e
    out_main, out_thumb = io.BytesIO(), io.BytesIO()
    main.save(out_main, "WEBP", quality=82, method=4)       # no exif / icc passed through
    thumb.save(out_thumb, "WEBP", quality=78, method=4)
    body = out_main.getvalue()
    return ProcessedImage(body, out_thumb.getvalue(), main.width, main.height, hashlib.sha256(body).hexdigest())


# --- storage ---------------------------------------------------------------------------------------------------

class MediaStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalMediaStorage:
    def __init__(self, base: str | None = None):
        self.base = Path(base or settings.media_dir).resolve()

    def _path(self, key: str) -> Path:
        p = (self.base / key).resolve()
        if self.base not in p.parents:
            raise MediaError("Invalid media key")
        return p

    def put(self, key: str, data: bytes, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as e:
            raise MediaError("Not found") from e

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class S3MediaStorage:
    """S3-compatible storage (AWS S3, MinIO, Cloudflare R2, ...). boto3 is an optional dependency, imported only when
    STORAGE_BACKEND=s3; credentials come from the standard AWS environment / instance role, never from code."""

    def __init__(self, bucket: str, endpoint_url: str | None = None, region: str | None = None, client=None):
        if client is None:
            import boto3  # noqa: PLC0415 - optional dependency
            client = boto3.client("s3", endpoint_url=endpoint_url, region_name=region)
        self.client, self.bucket = client, bucket

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type,
                               CacheControl="public, max-age=31536000, immutable")

    def get(self, key: str) -> bytes:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except Exception as e:  # noqa: BLE001 - provider-specific not-found errors
            raise MediaError("Not found") from e

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


_override: MediaStorage | None = None


def set_storage(s: MediaStorage | None) -> None:
    global _override
    _override = s


def media_storage() -> MediaStorage:
    if _override is not None:
        return _override
    if settings.storage_backend == "s3":
        if not settings.s3_bucket:
            raise MediaError("S3_BUCKET is not configured")
        return S3MediaStorage(settings.s3_bucket, settings.s3_endpoint_url, settings.s3_region)
    return LocalMediaStorage()


def new_key(org_id: int, kind: str) -> str:
    return f"{kind}/{org_id}/{secrets.token_hex(2)}/{secrets.token_urlsafe(24)}.webp"


def public_url(key: str | None) -> str | None:
    """CDN / public-bucket URL when configured, otherwise the API media route (which re-checks visibility)."""
    if key is None:
        return None
    base = settings.public_media_base_url
    return f"{base.rstrip('/')}/{key}" if base else f"/api/v1/media/{key}"
