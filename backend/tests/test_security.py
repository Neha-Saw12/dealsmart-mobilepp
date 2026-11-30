"""Security & production-readiness tests: JWT validation, password edge cases, login throttling, HTTP headers,
production config guards, readiness, job locking / monitoring, AI log retention and PII redaction, and automated
cross-tenant / permission-boundary / injection sweeps over every GET route. Real PostgreSQL, isolated database."""
import base64
import json
import re
import threading
from urllib.parse import quote
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import func, select, text

from app.core.config import Settings, settings
from app.core.permissions import Role
from app.core.ratelimit import limiter
from app.core.security import create_access_token, create_customer_token
from app.main import app
from app.models import AiAnalysisLog, JobRun
from app.models.common import utcnow
from app.services import assistant, ops

from .test_commerce import API, H, PW, customer, fill_cart, place, reset_auth_limiter, shop  # noqa: F401
from .test_transfers import env  # noqa: F401


@pytest.fixture(autouse=True)
def clean_limits():
    limiter.clear()
    yield
    limiter.clear()
    assistant.set_provider(None)


def staff_login(client, email, password="password-123", org="DM", headers=None):
    return client.post(f"{API}/auth/login", json={"org_code": org, "email": email, "password": password}, headers=headers or {})


# --- authentication -------------------------------------------------------------------------------------------------------

def test_jwt_validation_rejects_forged_expired_and_cross_kind_tokens(client, world, db):
    w = world
    me = f"{API}/auth/me"
    now = datetime.now(UTC)
    base = {"sub": str(w.super.id), "org": w.org.id, "ver": 0, "iat": now, "exp": now + timedelta(minutes=5)}
    bad = {
        "alg_none": jwt.encode(base, key=None, algorithm="none") if "none" in jwt.algorithms.get_default_algorithms() else
        ".".join([jwt.utils.base64url_encode(b'{"alg":"none","typ":"JWT"}').decode(), jwt.utils.base64url_encode(json.dumps({**base, "iat": 0, "exp": 9999999999}).encode()).decode(), ""]),
        "wrong_secret": jwt.encode(base, "another-secret-of-sufficient-length-123456", algorithm="HS256"),
        "expired": jwt.encode({**base, "exp": now - timedelta(seconds=1)}, settings.jwt_secret, algorithm="HS256"),
        "no_exp": jwt.encode({k: v for k, v in base.items() if k != "exp"}, settings.jwt_secret, algorithm="HS256"),
        "other_algorithm": jwt.encode(base, settings.jwt_secret, algorithm="HS512"),
        "other_org_claim": jwt.encode({**base, "org": w.other_org.id}, settings.jwt_secret, algorithm="HS256"),
        "customer_kind": create_customer_token(w.super.id, w.org.id),
        "garbage": "not.a.token",
    }
    for name, tok in bad.items():
        assert client.get(me, headers={"Authorization": f"Bearer {tok}"}).status_code == 401, name
    good = {"Authorization": f"Bearer {create_access_token(w.super.id, w.org.id)}"}
    assert client.get(me, headers=good).status_code == 200
    assert client.post(f"{API}/auth/sessions/revoke", headers=good).status_code == 204
    assert client.get(me, headers=good).status_code == 401                         # revoked
    # a staff token never acts as a customer
    assert client.get(f"{API}/customer/me", headers=w.h(w.pm)).status_code == 401


def test_long_passwords_fail_cleanly_and_new_passwords_respect_bcrypt_limit(client, world, db):
    w = world
    assert staff_login(client, w.super.email, "x" * 100).status_code == 401         # was a 500 (bcrypt>=5 ValueError)
    assert staff_login(client, w.super.email, "é" * 60).status_code == 401
    assert staff_login(client, w.super.email, "x" * 300).status_code == 422          # bounded input
    reg = lambda pw, e: client.post(f"{API}/customer/auth/register", json={"org_code": "DM", "full_name": "Long Pw", "email": e, "password": pw})  # noqa: E731
    assert reg("a" * 73, "long1@example.com").status_code == 422
    assert reg("é" * 40, "long2@example.com").status_code == 422                     # 80 bytes
    assert reg("a" * 72, "long3@example.com").status_code == 202
    assert client.post(f"{API}/customer/auth/login", json={"org_code": "DM", "email": "long3@example.com", "password": "a" * 90}).status_code == 401
    r = client.post(f"{API}/users", headers=w.h(w.super), json={"email": "newuser@example.com", "full_name": "New User", "password": "b" * 73,
                                                              "role": "product_manager"})
    assert r.status_code == 422


def test_failed_logins_are_throttled_audited_and_do_not_reveal_accounts(client, world, db, monkeypatch):
    w = world
    burned = []
    monkeypatch.setattr("app.api.v1.auth.burn_password_check", lambda pw: burned.append(1))
    assert staff_login(client, "nobody@example.com", "wrong-password-1").status_code == 401
    assert burned == [1]                                                             # same bcrypt cost for unknown accounts
    assert staff_login(client, w.super.email).status_code == 200                     # successes are not throttled
    for _ in range(settings.staff_login_failures_per_minute):
        assert staff_login(client, w.super.email, "wrong-password-1").status_code == 401
    assert staff_login(client, w.super.email).status_code == 429                     # even the right password, for a minute
    assert staff_login(client, w.pm.email).status_code == 200                        # other accounts unaffected
    events = [a for (a,) in db.execute(text("SELECT action FROM audit_events WHERE action LIKE 'auth.%' ORDER BY id"))]
    assert events.count("auth.login_failed") == settings.staff_login_failures_per_minute and events.count("auth.login") == 2
    # rotating a forged X-Forwarded-For does not reset the per-account counter
    assert staff_login(client, w.super.email, headers={"x-forwarded-for": "203.0.113.9"}).status_code == 429


def test_client_ip_trusts_forwarded_header_only_from_trusted_proxies(monkeypatch):
    from starlette.requests import Request

    from app.api.v1.auth import client_ip

    def req(peer, xff):
        return Request({"type": "http", "client": (peer, 1), "headers": [(b"x-forwarded-for", xff.encode())] if xff else []})
    assert client_ip(req("127.0.0.1", "1.1.1.1, 198.51.100.7")) == "198.51.100.7"     # last hop, appended by our proxy
    assert client_ip(req("203.0.113.5", "198.51.100.7")) == "203.0.113.5"             # untrusted peer: header ignored
    assert client_ip(req("127.0.0.1", None)) == "127.0.0.1"


# --- HTTP hardening and configuration ---------------------------------------------------------------------------------------

def test_security_headers_request_id_and_no_store(client, world):
    r = client.get(f"{API}/auth/me", headers=world.h(world.super))
    h = r.headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY" and h["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in h["content-security-policy"] and h["cache-control"] == "no-store"
    assert re.fullmatch(r"[0-9a-f]{32}", h["x-request-id"]) and "server" not in h
    assert client.get("/health", headers={"x-request-id": "trace-abc-123"}).headers["x-request-id"] == "trace-abc-123"
    assert client.get("/health", headers={"x-request-id": "bad id\r\nx: y"}).headers["x-request-id"] != "bad id"
    assert "strict-transport-security" not in h                                      # only when ENVIRONMENT=production


def test_production_configuration_is_refused_when_unsafe():
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(environment="production", jwt_secret="short", database_url="postgresql+psycopg://app:pw@db/dm")
    with pytest.raises(ValueError, match="default development credentials"):
        Settings(environment="production", jwt_secret="z" * 48, database_url="postgresql+psycopg://dealsmart:dealsmart@localhost:5432/dealsmart")
    prod = {"environment": "production", "jwt_secret": "z" * 48, "database_url": "postgresql+psycopg://app:pw@db/dm",
            "redis_url": "redis://redis:6379/0", "mfa_encryption_key": base64.b64encode(b"k" * 32).decode()}
    ok = Settings(**prod)
    assert ok.docs_enabled is False and Settings(jwt_secret="dev").docs_enabled is True
    for override, message in [({"redis_url": None}, "REDIS_URL"), ({"mfa_encryption_key": None}, "MFA_ENCRYPTION_KEY"),
                              ({"mfa_encryption_key": "c2hvcnQ="}, "MFA_ENCRYPTION_KEY"), ({"mfa_enforced_roles": ["regional_admin"]}, "super_admin"),
                              ({"enable_api_docs": True}, "ENABLE_API_DOCS"), ({"rate_limit_failure_mode": "open"}, "RATE_LIMIT_FAILURE_MODE")]:
        with pytest.raises(ValueError, match=message):
            Settings(**{**prod, **override})


def test_readiness_reports_database_migrations_and_jobs(client, db):
    from app.core.db import SessionLocal
    r = client.get("/health/ready")
    assert r.status_code == 503 and r.json()["checks"]["database"] == "ok"           # test schema has no alembic_version
    db.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(64) PRIMARY KEY)"))
    db.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": ops._alembic_head()})
    db.commit()
    try:
        d = client.get("/health/ready").json()
        assert d["status"] == "ready" and d["checks"]["migrations"]["ok"] and "subscription_jobs" in d["checks"]["jobs"]["stale"]
        assert ops.run_job(SessionLocal, "subscription_jobs", lambda s: {"ok": True}) == 0
        assert "subscription_jobs" not in client.get("/health/ready").json()["checks"]["jobs"]["stale"]
        assert client.get("/health").json() == {"status": "ok"}
    finally:
        db.execute(text("DROP TABLE alembic_version"))
        db.commit()


def test_job_runner_records_failures_and_prevents_overlap(db):
    from app.core.db import SessionLocal

    def boom(s):
        raise RuntimeError("provider timeout")
    assert ops.run_job(SessionLocal, "expire_orders", lambda s: {"expired": 0}) == 0
    assert ops.run_job(SessionLocal, "expire_orders", boom) == 1
    started, release = threading.Event(), threading.Event()

    def slow(s):
        started.set()
        release.wait(10)
        return {"slow": True}
    t = threading.Thread(target=lambda: ops.run_job(SessionLocal, "purge_exports", slow))
    t.start()
    started.wait(10)
    assert ops.run_job(SessionLocal, "purge_exports", lambda s: {"never": True}) == 0   # overlapping run is skipped
    release.set()
    t.join(10)
    rows = [(r.job, r.status, r.error) for r in db.scalars(select(JobRun).order_by(JobRun.id))]
    assert ("expire_orders", "succeeded", None) in rows and ("expire_orders", "failed", "RuntimeError: provider timeout") in rows
    assert sorted(s for j, s, _ in rows if j == "purge_exports") == ["skipped_locked", "succeeded"]
    st = {j["job"]: j for j in ops.job_status(db)}
    assert st["expire_orders"]["last_status"] == "failed"


# --- AI governance ---------------------------------------------------------------------------------------------------------

def test_ai_log_retention_purge_and_append_only(db, world):
    w = world
    for days in (400, 10):
        db.add(AiAnalysisLog(org_id=w.org.id, user_id=w.super.id, focus="overview", filters={}, evidence={"items": []}, prompt_version="t",
                             provider="none", status="unconfigured", created_at=utcnow() - timedelta(days=days)))
    db.commit()
    with pytest.raises(Exception):
        db.execute(text("DELETE FROM ai_analysis_logs"))                             # outside a purge: refused
    db.rollback()
    with pytest.raises(Exception):
        db.execute(text("SET LOCAL dealsmart.retention_purge = 'on'"))
        db.execute(text("UPDATE ai_analysis_logs SET status = 'ok'"))                  # updates always refused
    db.rollback()
    assert assistant.purge_logs(db) == 1
    db.commit()
    assert db.scalar(select(func.count(AiAnalysisLog.id))) == 1
    with pytest.raises(Exception):
        db.execute(text("DELETE FROM ai_analysis_logs"))                             # SET LOCAL ended with the purge transaction
    db.rollback()


class Capture:
    name, model = "capture", "capture-1"

    def __init__(self):
        self.prompts = []

    def complete(self, system, user):
        self.prompts.append(user)
        return json.dumps({"summary": "ok", "insights": []})


def test_ai_requests_redact_personal_data_and_respect_permissions(client, shop, db):  # noqa: F811
    w = shop
    cap = Capture()
    assistant.set_provider(cap)
    q = "Why did asha@example.com and +91 98765 43210 order less? Payment pay_ABCdef123456"
    r = client.post(f"{API}/intelligence/assistant/analyze", headers=w.h(w.super), json={"focus": "overview", "question": q})
    assert r.status_code == 200, r.text
    sent = cap.prompts[0]
    assert "asha@example.com" not in sent and "98765" not in sent and "pay_ABCdef123456" not in sent
    assert "[email]" in sent and "[number]" in sent and "[provider-id]" in sent
    log = db.scalar(select(AiAnalysisLog).order_by(AiAnalysisLog.id.desc()))
    assert "asha@example.com" not in json.dumps(log.question) and "@example.com" not in json.dumps(log.evidence)
    assistant.set_provider(None)
    off = client.post(f"{API}/intelligence/assistant/analyze", headers=w.h(w.super), json={"focus": "overview"}).json()
    assert off["status"] == "unconfigured" and settings.ai_provider == "none"        # disabled unless configured
    assert client.get(f"{API}/intelligence/assistant/logs", headers=w.h(w.pm)).status_code == 403


# --- automated sweeps ------------------------------------------------------------------------------------------------------

PUBLIC_PREFIXES = ("/api/v1/shop/", "/api/v1/customer/auth/", "/api/v1/media/", "/api/v1/payments/webhooks/", "/api/v1/whatsapp/webhook", "/api/v1/pharmacy/catalog")
STREAMS = ("/api/v1/tracking/stream",)   # long-lived SSE; scope of the stream is covered in test_tracking


def get_routes():
    out = []
    for path, ops_ in app.openapi()["paths"].items():
        if "get" in ops_ and path.startswith("/api/v1/") and not path.startswith(PUBLIC_PREFIXES) and path not in STREAMS:
            out.append(path)
    return out


def fill(path: str, ident: int) -> str:
    def sub(m):
        name = m.group(1)
        if name == "level":
            return "sku"
        if name in ("key", "path"):
            return "x" if name == "path" else str(ident)
        return str(ident)
    return re.sub(r"\{([^}:]+)(?::[^}]*)?\}", sub, path)


@pytest.fixture
def populated(shop, client, db):  # noqa: F811
    """Org A data in many tables: a paid, delivered order with a review, return and complaint."""
    w = shop
    fill_cart(client, w, w.c1, [(w.s1, 1)])
    o = place(client, w.c1).json()
    for to, kw in (("confirmed", {}), ("picking", {}), ("packed", {"picks": [{"sku_id": w.s1, "quantity": 1}]}), ("ready_for_dispatch", {})):
        client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.super), json={"to": to, **kw})
    client.post(f"{API}/orders/{o['id']}/payment", headers=w.h(w.super), json={"amount": o["grand_total"], "reference": "C-1"})
    client.post(f"{API}/orders/{o['id']}/advance", headers=w.h(w.super), json={"to": "delivered"})
    client.put(f"{API}/returns/policies", headers=w.h(w.super), json={"returnable": True, "window_days": 7})
    pid = db.scalar(text("SELECT product_id FROM skus WHERE id = :s"), {"s": w.s1})
    client.post(f"{API}/customer/reviews", headers=H(w.c1), json={"product_id": pid, "rating": 4, "title": "Fresh"})
    client.post(f"{API}/customer/orders/{o['id']}/returns", headers=H(w.c1, "sec-ret-0001"),
                json={"items": [{"order_item_id": o["items"][0]["id"], "quantity": 1}], "reason": "damaged"})
    client.post(f"{API}/customer/orders/{o['id']}/feedback", headers=H(w.c1), json={"kind": "complaint", "category": "staff", "comment": "Slow counter"})
    client.post(f"{API}/intelligence/recommendations/generate", headers=w.h(w.super))
    w.order = o
    return w


MARKERS = ("HYD-BR1", "HYD-WH1", "asha@example.com", "Asha", "\"A1\"", "Atta", "Slow counter", "DealsMart")


def test_cross_tenant_sweep_every_get_route(client, populated, db):
    """Another organization's super admin probes every authenticated GET route with this org's ids."""
    w = populated
    other = w.h(w.other_super)
    leaks, errors = [], []
    for path in get_routes():
        if path.startswith("/api/v1/customer/"):
            continue
        for ident in (1, 2, 3):
            url = fill(path, ident)
            r = client.get(url, headers=other)
            if r.status_code >= 500:
                errors.append((url, r.status_code))
            elif r.status_code == 200 and any(m in r.text for m in MARKERS):
                leaks.append(url)
    assert errors == [] and leaks == [], (errors, leaks)


def test_customer_routes_are_owner_scoped(client, populated):
    """Another customer of the same organization probes every customer GET route with the first customer's ids."""
    intruder = customer(client, "intruder@example.com")
    leaks = []
    for path in get_routes():
        if not path.startswith("/api/v1/customer/"):
            continue
        for ident in (1, 2, 3):
            r = client.get(fill(path, ident), headers=H(intruder))
            if r.status_code >= 500 or (r.status_code == 200 and any(m in r.text for m in ("Asha", "asha@example.com", "Slow counter", "RET-"))):
                leaks.append((fill(path, ident), r.status_code))
    assert leaks == []


# routes a role with NO permissions (driver) may read: its own identity and its own driver work
# the driver's own surfaces: their profile (incl. their organization's name) and their own trips (tests/test_driver_app.py)
DRIVER_ALLOWED = {"/api/v1/auth/me", "/api/v1/notifications", "/api/v1/notifications/unread-count", "/api/v1/driver/me", "/api/v1/driver/trips", "/api/v1/driver/deliveries",
                  "/api/v1/tracking/trips"}


def test_permission_boundary_sweep_for_a_role_without_permissions(client, populated, db):
    w = populated
    driver = w.user(Role.DRIVER, locations=[w.hyd_wh])
    db.commit()
    hdr = w.h(driver)
    opened = []
    for path in get_routes():
        if path.startswith("/api/v1/customer/"):
            continue
        r = client.get(fill(path, 1), headers=hdr)
        assert r.status_code < 500, (path, r.status_code)
        if r.status_code == 200 and fill(path, 1) not in DRIVER_ALLOWED:
            body = r.text
            if body not in ("[]", "{}", "null") and any(m in body for m in MARKERS):
                opened.append(path)
    assert opened == [], opened


INJECTIONS = ["' OR '1'='1", "1; DROP TABLE orders; --", "%' UNION SELECT password_hash FROM users --", "<script>alert(1)</script>",
              "../../etc/passwd", "\u0000", "x" * 5000]


def test_injection_inputs_never_cause_errors_or_leaks(client, populated, db):
    w = populated
    hdr = w.h(w.super)
    searchable = [p for p in get_routes() if "{" not in p and not p.startswith("/api/v1/customer/")]
    for path in searchable:
        for payload in INJECTIONS[:4]:
            r = client.get(path, params={"q": payload, "search": payload}, headers=hdr)
            assert r.status_code < 500, (path, payload, r.status_code)
            assert "password_hash" not in r.text and "$2b$" not in r.text
    for payload in INJECTIONS:
        assert client.get(f"{API}/media/{quote(payload, safe='/')}").status_code in (404, 422)   # traversal / NUL as sent on the wire
        r = client.post(f"{API}/auth/login", json={"org_code": payload[:50], "email": "a@example.com", "password": payload[:200]})
        assert r.status_code in (401, 422, 429)
    assert db.scalar(text("SELECT count(*) FROM orders")) == 1                       # nothing was dropped
