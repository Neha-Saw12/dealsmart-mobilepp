"""HTTP hardening and observability (pure ASGI, so streaming responses such as live tracking are not buffered).

* Security headers on every response (nosniff, no framing, no referrer, restrictive CSP for API responses,
  no-store unless the route set its own Cache-Control, HSTS in production).
* X-Request-ID: accepted from the caller when well-formed, otherwise generated; echoed on the response and in logs.
* One structured access-log line per request (method, path without query string, status, duration, request id).
"""
import json
import logging
import re
import sys
import time
import uuid

from app.core.config import settings

access = logging.getLogger("dealsmart.access")
_RID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")


class JsonFormatter(logging.Formatter):
    RESERVED = set(vars(logging.makeLogRecord({})))

    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        out.update({k: v for k, v in vars(record).items() if k not in self.RESERVED and not k.startswith("_")})
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging() -> None:
    root = logging.getLogger()
    if getattr(root, "_dealsmart_configured", False):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if settings.log_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.handlers = [handler]
    root.setLevel(settings.log_level.upper())
    root._dealsmart_configured = True  # type: ignore[attr-defined]


class SecurityHeadersMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers_in = dict(scope.get("headers") or [])
        rid = headers_in.get(b"x-request-id", b"").decode("latin-1")
        rid = rid if _RID.match(rid) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = rid
        path = scope.get("path", "")
        started = time.perf_counter()
        status = {"code": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                hdrs = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"server"]
                names = {k.lower() for k, _ in hdrs}
                add = [(b"x-request-id", rid.encode()), (b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                       (b"referrer-policy", b"no-referrer"), (b"cross-origin-opener-policy", b"same-origin")]
                if not path.startswith(DOCS_PATHS):
                    add.append((b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))
                if b"cache-control" not in names:
                    add.append((b"cache-control", b"no-store"))
                if settings.environment == "production":
                    add.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                message["headers"] = hdrs + [h for h in add if h[0] not in names]
            await send(message)
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            access.info("request", extra={"request_id": rid, "method": scope.get("method"), "path": path, "status": status["code"],
                                          "duration_ms": round((time.perf_counter() - started) * 1000, 1)})
