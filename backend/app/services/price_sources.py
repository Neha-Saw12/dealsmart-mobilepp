"""Price source adapters. Each one only *transports* rows. Validation, licence checks and storage happen in
services.pricing.ingest.

* licensed_feed: the licensor (or our integration) pushes rows to POST /pricing/sources/{id}/feed. Nothing is pulled.
* provider_json_api: GET {base_url}{path} over HTTPS from an authorized provider API, with the bearer key read from the
  environment variable named in the source config (never stored in the database). The response is
  {"items": [FeedRow, ...]}.

There is no scraping adapter, and none may be added: data must come from an API or feed we are licensed to use.
No real provider is configured in this repository.
"""
import os
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.models import PriceSource, SourceKind
from app.services.transfers import TransferError

TRANSPORT: httpx.BaseTransport | None = None   # tests inject an httpx.MockTransport; production uses the network


def _pull_json_api(s: PriceSource) -> list[dict]:
    cfg = s.config or {}
    key = os.environ.get(cfg["api_key_env"], "")
    if not key:
        raise TransferError(409, f"Provider credential {cfg['api_key_env']} is not configured")
    url = cfg["base_url"].rstrip("/") + cfg.get("path", "/prices")
    try:
        with httpx.Client(transport=TRANSPORT, timeout=settings.price_source_timeout_seconds) as client:
            r = client.get(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    except httpx.HTTPError as e:
        raise TransferError(502, f"Provider unreachable: {type(e).__name__}")
    if r.status_code != 200:
        raise TransferError(502, f"Provider returned HTTP {r.status_code}")
    try:
        items = r.json().get("items")
    except ValueError:
        raise TransferError(502, "Provider returned invalid JSON")
    if not isinstance(items, list):
        raise TransferError(502, "Provider response has no items list")
    return items[:5000]


def _validate_json_api(cfg: dict) -> None:
    u = urlparse(cfg.get("base_url") or "")
    if u.scheme != "https" or not u.netloc:
        raise TransferError(422, "config.base_url must be an https:// URL of the provider API")
    env = cfg.get("api_key_env") or ""
    if not env.isidentifier() or not env.startswith("PRICE_SOURCE_"):
        raise TransferError(422, "config.api_key_env must name an environment variable starting with PRICE_SOURCE_")
    if set(cfg) - {"base_url", "api_key_env", "path"}:
        raise TransferError(422, "Unknown config keys (secrets are never stored in config)")


def _validate_feed(cfg: dict) -> None:
    if cfg:
        raise TransferError(422, "A licensed feed takes no config")


ADAPTERS = {
    "licensed_feed": {"kind": SourceKind.LICENSED_FEED, "pull": None, "validate": _validate_feed},
    "provider_json_api": {"kind": SourceKind.PROVIDER_API, "pull": _pull_json_api, "validate": _validate_json_api},
}


def validate_config(adapter: str, cfg: dict) -> None:
    ADAPTERS[adapter]["validate"](cfg)
