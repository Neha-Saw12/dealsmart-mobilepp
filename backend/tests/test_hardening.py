"""Final hardening: staff two-factor authentication (enrollment, enforcement, replay, recovery, reset, bypass sweep) and
the shared Redis rate limiter (atomicity, multi-process / multi-server consistency, key expiry, failure modes).

Redis tests use REDIS_TEST_URL (default redis://127.0.0.1:6379/15) under a unique key prefix and are skipped - and
reported as skipped - when no Redis server is reachable."""
import base64
import multiprocessing
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core import mfa as totp
from app.core.config import settings
from app.core.ratelimit import Limiter, LimiterUnavailable, MemoryStore, RedisStore, limiter
from app.core.security import create_access_token, create_customer_token
from app.main import app
from app.models import User, UserRecoveryCode
from app.services import mfa as mfa_svc

from .test_security import PUBLIC_PREFIXES, STREAMS, fill

API = "/api/v1"
PW = "password-123"
REDIS_URL = os.environ.get("REDIS_TEST_URL", "redis://127.0.0.1:6379/15")
BACKEND = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.t = 1_900_000_000.0

    def step(self, k: int = 0) -> int:
        return totp.current_step(self.t) + k

    def code(self, secret: str, k: int = 0) -> str:
        return totp.totp_at(secret, self.step(k))

    def advance(self, steps: int = 1) -> None:
        self.t += steps * totp.STEP_SECONDS


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(totp.time, "time", lambda: c.t)
    return c


def login(client, email, password=PW, org="DM"):
    return client.post(f"{API}/auth/login", json={"org_code": org, "email": email, "password": password})


def bearer(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def enroll(client, clock, email) -> tuple[str, list[str]]:
    """Signs in with the password, enrolls, returns (secret, recovery codes). The TOTP step used is consumed."""
    tok = login(client, email).json()["access_token"]
    r = client.post(f"{API}/auth/mfa/enroll", headers=bearer(tok), json={"password": PW})
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = client.post(f"{API}/auth/mfa/enroll/confirm", headers=bearer(tok), json={"code": clock.code(secret)})
    assert r.status_code == 200, r.text
    clock.advance()
    return secret, r.json()["recovery_codes"]


def mfa_login(client, email, code=None, recovery_code=None):
    r = login(client, email)
    assert r.status_code == 200 and r.json()["mfa_required"] is True and "access_token" not in r.json(), r.text
    body = {"mfa_token": r.json()["mfa_token"], **({"code": code} if code else {}), **({"recovery_code": recovery_code} if recovery_code else {})}
    return client.post(f"{API}/auth/login/mfa", json=body)


# --- TOTP primitives ----------------------------------------------------------------------------------------------------

def test_totp_matches_rfc6238_vectors_and_secrets_are_encrypted_bound_and_rotatable(monkeypatch):
    secret = base64.b32encode(b"12345678901234567890").decode()
    for t, code in [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")]:
        assert totp.totp_at(secret, t // 30) == code
        assert totp.match_step(secret, code, now=t) == t // 30
    assert totp.match_step(secret, "287082", now=59 + 90) is None          # outside the +-1 step window
    assert totp.match_step(secret, "28708a", now=59) is None and totp.match_step(secret, "", now=59) is None

    s = totp.new_secret()
    enc = totp.encrypt_secret(s, 7)
    assert s not in enc and enc.startswith("v1.") and totp.decrypt_secret(enc, 7) == s
    with pytest.raises(totp.MfaKeyError):
        totp.decrypt_secret(enc, 8)                                            # bound to the account
    with pytest.raises(totp.MfaKeyError):
        totp.decrypt_secret(enc[:-4] + ("AAAA" if not enc.endswith("AAAA") else "BBBB"), 7)
    # rotation: the old key still decrypts as PREVIOUS, the new key encrypts
    old, new = base64.b64encode(b"o" * 32).decode(), base64.b64encode(b"n" * 32).decode()
    monkeypatch.setattr(settings, "mfa_encryption_key", old)
    enc_old = totp.encrypt_secret(s, 7)
    monkeypatch.setattr(settings, "mfa_encryption_key", new)
    with pytest.raises(totp.MfaKeyError):
        totp.decrypt_secret(enc_old, 7)
    monkeypatch.setattr(settings, "mfa_encryption_key_previous", old)
    assert totp.decrypt_secret(enc_old, 7) == s and totp.needs_reencryption(enc_old)
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "mfa_encryption_key", None)
    monkeypatch.setattr(settings, "mfa_encryption_key_previous", None)
    with pytest.raises(totp.MfaKeyError):
        totp.encrypt_secret(s, 7)                                             # production never derives a key

    code = totp.new_recovery_code()
    h = totp.hash_recovery_code(code)
    assert code not in h and totp.check_recovery_code(code.lower().replace("-", " "), h) and not totp.check_recovery_code("AAAAA-BBBBB", h)


# --- enforcement --------------------------------------------------------------------------------------------------------

def test_privileged_password_only_session_is_limited_to_enrollment(client, world):
    w = world
    r = login(client, w.super.email)
    assert r.status_code == 200 and "access_token" in r.json()                 # contract unchanged for not-yet-enrolled users
    h = bearer(r.json()["access_token"])
    me = client.get(f"{API}/auth/me", headers=h).json()
    assert me["mfa"] == {"enabled": False, "required": True, "enrollment_required": True, "session_verified": False}
    assert me["permissions"] == []
    r = client.get(f"{API}/users", headers=h)
    assert r.status_code == 403 and r.headers["x-mfa-required"] == "enroll"
    assert client.get(f"{API}/auth/mfa", headers=h).status_code == 200
    # a role outside MFA_ENFORCED_ROLES keeps working with a password (it may enroll voluntarily)
    pm = bearer(login(client, w.pm.email).json()["access_token"])
    assert client.get(f"{API}/locations", headers=pm).status_code == 200
    assert client.get(f"{API}/auth/me", headers=pm).json()["mfa"]["required"] is False


def all_staff_routes():
    for path, ops_ in app.openapi()["paths"].items():
        if path.startswith("/api/v1/") and not path.startswith(PUBLIC_PREFIXES) and path not in STREAMS \
                and not path.startswith(("/api/v1/auth/", "/api/v1/customer/")):
            for method in ops_:
                yield method.upper(), path


def test_authentication_bypass_sweep_password_only_privileged_session(client, world, db):
    """Every staff route, every method: a super admin session without the second factor never succeeds."""
    w = world
    h = bearer(login(client, w.super.email).json()["access_token"])
    passed, errors, n = [], [], 0
    for method, path in all_staff_routes():
        url = fill(path, 1)
        r = client.request(method, url, headers=h, json={})
        n += 1
        if r.status_code < 400:
            passed.append((method, url, r.status_code))
        elif r.status_code >= 500:
            errors.append((method, url, r.status_code))
    assert n > 150 and not passed and not errors, (passed, errors)
    assert client.get(f"{API}/auth/me", headers=bearer(create_customer_token(w.super.id, w.org.id))).status_code == 401
    assert db.scalar(text("SELECT count(*) FROM audit_events WHERE action NOT LIKE 'auth.%'")) == 0   # nothing was changed


def test_enrollment_login_replay_and_session_revocation(client, world, db, clock):
    w = world
    tok = login(client, w.super.email).json()["access_token"]
    assert client.post(f"{API}/auth/mfa/enroll", headers=bearer(tok), json={"password": "wrong-password"}).status_code == 400
    r = client.post(f"{API}/auth/mfa/enroll", headers=bearer(tok), json={"password": PW})
    secret = r.json()["secret"]
    assert r.json()["otpauth_uri"].startswith("otpauth://totp/DealsMart:") and f"secret={secret}" in r.json()["otpauth_uri"]
    assert client.post(f"{API}/auth/mfa/enroll/confirm", headers=bearer(tok), json={"code": "000000" if clock.code(secret) != "000000" else "111111"}).status_code == 400
    r = client.post(f"{API}/auth/mfa/enroll/confirm", headers=bearer(tok), json={"code": clock.code(secret)})
    assert r.status_code == 200 and len(r.json()["recovery_codes"]) == settings.mfa_recovery_code_count
    codes = r.json()["recovery_codes"]
    assert client.get(f"{API}/auth/me", headers=bearer(tok)).status_code == 401           # enabling ended this session
    db.expire_all()
    u = db.get(User, w.super.id)
    assert u.mfa_enabled_at and secret not in u.mfa_secret_enc and u.mfa_pending_secret_enc is None
    stored = db.scalars(select(UserRecoveryCode.code_hash).where(UserRecoveryCode.user_id == u.id)).all()
    assert len(stored) == len(codes) and not any(c.replace("-", "") in "".join(stored) for c in codes)

    # the enrollment step is used: the same code cannot sign in (replay)
    assert mfa_login(client, w.super.email, code=clock.code(secret)).status_code == 401
    assert mfa_login(client, w.super.email, code=clock.code(secret, -1)).status_code == 401  # older steps too
    clock.advance()
    limiter.clear()                     # the failures above count towards the verification limit; start a fresh window
    # a challenge alone is not a session
    challenge = login(client, w.super.email).json()["mfa_token"]
    assert client.get(f"{API}/users", headers=bearer(challenge)).status_code == 401
    assert client.get(f"{API}/customer/me", headers=bearer(challenge)).status_code == 401
    r = client.post(f"{API}/auth/login/mfa", json={"mfa_token": challenge, "code": clock.code(secret)})
    assert r.status_code == 200
    h = bearer(r.json()["access_token"])
    assert client.get(f"{API}/users", headers=h).status_code == 200
    assert client.get(f"{API}/auth/me", headers=h).json()["mfa"] == {"enabled": True, "required": True, "enrollment_required": False, "session_verified": True}
    # replay: the same code (same step) with a new challenge, and the used challenge with the next code
    assert mfa_login(client, w.super.email, code=clock.code(secret)).status_code == 401
    assert client.post(f"{API}/auth/login/mfa", json={"mfa_token": challenge, "code": clock.code(secret, 1)}).status_code == 401
    # an already-enrolled account's password-only token (e.g. issued before enrollment) is refused
    assert client.get(f"{API}/users", headers=bearer(create_access_token(u.id, u.org_id, u.token_version))).status_code == 401
    # sign out everywhere still ends MFA sessions
    assert client.post(f"{API}/auth/sessions/revoke", headers=h).status_code == 204
    assert client.get(f"{API}/users", headers=h).status_code == 401
    actions = [a for (a,) in db.execute(text("SELECT action FROM audit_events WHERE entity_id = :i ORDER BY id"), {"i": str(u.id)})]
    for a in ("mfa.enrollment_started", "mfa.verify_failed", "mfa.enabled", "auth.mfa_challenge", "auth.login", "user.sessions_revoked"):
        assert a in actions, a
    assert codes


def test_concurrent_use_of_one_code_signs_in_once(client, world, clock):
    w = world
    secret, _ = enroll(client, clock, w.super.email)
    challenges = [login(client, w.super.email).json()["mfa_token"] for _ in range(6)]
    code = clock.code(secret)
    barrier = threading.Barrier(len(challenges))

    def go(ch):
        barrier.wait()
        return TestClient(app).post(f"{API}/auth/login/mfa", json={"mfa_token": ch, "code": code}).status_code
    with ThreadPoolExecutor(len(challenges)) as ex:
        results = list(ex.map(go, challenges))
    assert sorted(results) == [200] + [401] * (len(challenges) - 1), results


def test_recovery_codes_are_single_use_and_end_other_sessions(client, world, db, clock):
    w = world
    secret, codes = enroll(client, clock, w.super.email)
    first = bearer(mfa_login(client, w.super.email, code=clock.code(secret)).json()["access_token"])
    r = mfa_login(client, w.super.email, recovery_code=codes[0].lower())
    assert r.status_code == 200
    assert client.get(f"{API}/users", headers=first).status_code == 401                    # lost device: other sessions end
    assert mfa_login(client, w.super.email, recovery_code=codes[0]).status_code == 401      # single use
    h = bearer(r.json()["access_token"])
    assert client.get(f"{API}/auth/mfa", headers=h).json()["recovery_codes_remaining"] == len(codes) - 1
    # regenerate: needs the password and a factor; old codes stop working, sessions end
    assert client.post(f"{API}/auth/mfa/recovery-codes", headers=h, json={"password": PW}).status_code == 400
    clock.advance()
    r = client.post(f"{API}/auth/mfa/recovery-codes", headers=h, json={"password": PW, "code": clock.code(secret)})
    assert r.status_code == 200 and set(r.json()["recovery_codes"]).isdisjoint(codes)
    assert mfa_login(client, w.super.email, recovery_code=codes[1]).status_code == 401
    assert mfa_login(client, w.super.email, recovery_code=r.json()["recovery_codes"][0]).status_code == 200
    assert "mfa.recovery_code_used" in [a for (a,) in db.execute(text("SELECT action FROM audit_events"))]


def test_code_verification_is_rate_limited_and_audited(client, world, db, clock):
    w = world
    secret, _ = enroll(client, clock, w.super.email)
    good = clock.code(secret)
    bad = next(c for c in ("000000", "111111", "222222") if c != good)
    for _ in range(settings.mfa_failures_per_window):
        assert mfa_login(client, w.super.email, code=bad).status_code == 401
    assert mfa_login(client, w.super.email, code=good).status_code == 429                  # locked for the window, even with the right code
    n = db.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'mfa.verify_failed'"))
    assert n == settings.mfa_failures_per_window
    limiter.clear()
    assert mfa_login(client, w.super.email, code=good).status_code == 200


def test_disable_and_admin_reset_cannot_escalate(client, world, db, clock):
    w = world
    # voluntary enrollment by a non-enforced role, then disable (password + code, from an MFA session)
    secret, _ = enroll(client, clock, w.pm.email)
    assert login(client, w.pm.email).json()["mfa_required"] is True                     # now required for this account
    h = bearer(mfa_login(client, w.pm.email, code=clock.code(secret)).json()["access_token"])
    clock.advance()
    assert client.post(f"{API}/auth/mfa/disable", headers=h, json={"password": PW, "code": "999999" if clock.code(secret) != "999999" else "888888"}).status_code == 400
    assert client.post(f"{API}/auth/mfa/disable", headers=h, json={"password": PW, "code": clock.code(secret)}).status_code == 204
    assert "access_token" in login(client, w.pm.email).json()
    clock.advance()
    # enforced roles cannot switch it off themselves
    sec2, _ = enroll(client, clock, w.hyd_admin.email)
    ha = bearer(mfa_login(client, w.hyd_admin.email, code=clock.code(sec2)).json()["access_token"])
    clock.advance()
    assert client.post(f"{API}/auth/mfa/disable", headers=ha, json={"password": PW, "code": clock.code(sec2)}).status_code == 403

    # admin reset: not self, not a higher role, not another org, not without users:write, not from a password-only session
    reason = {"reason": "lost phone, ticket OPS-1"}
    assert client.post(f"{API}/users/{w.hyd_admin.id}/mfa/reset", headers=ha, json=reason).status_code == 422
    sec3, _ = enroll(client, clock, w.super.email)
    clock.advance()
    assert client.post(f"{API}/users/{w.super.id}/mfa/reset", headers=ha, json=reason).status_code in (403, 404)
    assert client.post(f"{API}/users/{w.hyd_admin.id}/mfa/reset", headers=w.h(w.hyd_wm), json=reason).status_code == 403
    assert client.post(f"{API}/users/{w.hyd_admin.id}/mfa/reset", headers=w.h(w.other_super), json=reason).status_code == 404
    pw_only_super = bearer(create_access_token(w.super.id, w.org.id, db.get(User, w.super.id).token_version))
    assert client.post(f"{API}/users/{w.hyd_admin.id}/mfa/reset", headers=pw_only_super, json=reason).status_code == 401
    hs = bearer(mfa_login(client, w.super.email, code=clock.code(sec3)).json()["access_token"])
    assert client.post(f"{API}/users/{w.hyd_admin.id}/mfa/reset", headers=hs, json=reason).status_code == 204
    assert client.get(f"{API}/users", headers=ha).status_code == 401                       # their sessions ended
    r = login(client, w.hyd_admin.email)
    assert "access_token" in r.json() and client.get(f"{API}/auth/me", headers=bearer(r.json()["access_token"])).json()["mfa"]["enrollment_required"]
    # break-glass CLI (shell access only), audited without an actor
    from scripts.reset_mfa import reset
    db.expire_all()
    reset(db, "DM", w.super.email, "only super admin lost device, INC-7")
    db.expire_all()
    assert db.get(User, w.super.id).mfa_enabled_at is None
    rows = db.execute(text("SELECT actor_id, data FROM audit_events WHERE action = 'mfa.reset' ORDER BY id")).all()
    assert [r[1]["by"] for r in rows] == ["admin", "cli"] and rows[1][0] is None


# --- shared Redis rate limiting -------------------------------------------------------------------------------------------

def _redis_available() -> bool:
    try:
        return RedisStore(REDIS_URL, "probe").ping()
    except Exception:  # noqa: BLE001
        return False


needs_redis = pytest.mark.skipif(not _redis_available(), reason=f"no Redis at {REDIS_URL}")


@pytest.fixture
def redis_store():
    store = RedisStore(REDIS_URL, f"dstest-{uuid.uuid4().hex[:8]}")
    yield store
    store.clear()


def _acquire_in_process(args):
    url, prefix, n = args
    store = RedisStore(url, prefix)
    return sum(store.acquire([("login:acct:shared", 10), ("login:ip:shared", 50)], 60) is not None for _ in range(n))


@needs_redis
def test_redis_limits_are_atomic_across_threads_and_processes(redis_store):
    barrier = threading.Barrier(40)

    def one(_):
        barrier.wait()
        return redis_store.acquire([("k:threads", 10)], 60)
    with ThreadPoolExecutor(40) as ex:
        tokens = [t for t in ex.map(one, range(40)) if t]
    assert len(tokens) == 10
    # four separate processes (as four API workers would) share one limit
    with multiprocessing.get_context("spawn").Pool(4) as pool:
        granted = pool.map(_acquire_in_process, [(REDIS_URL, redis_store.prefix, 10)] * 4)
    assert sum(granted) == 10, granted
    # release gives the slot back (successful sign-ins are not failures)
    redis_store.release(["k:threads"], tokens[0])
    assert redis_store.acquire([("k:threads", 10)], 60) is not None
    assert redis_store.acquire([("k:threads", 10)], 60) is None


@needs_redis
def test_redis_keys_are_hashed_and_expire_with_their_window(redis_store):
    redis_store.acquire([("login:acct:staff|dm|someone@example.com", 10)], 2)
    redis_store.add("metric:webhook_invalid_signature", 3600)
    keys = [k.decode() for k in redis_store.r.scan_iter(match=f"{{{redis_store.prefix}:rl}}:*")]
    assert len(keys) == 2 and not any("example.com" in k or "login" in k for k in keys)
    ttls = sorted(redis_store.r.pttl(k) for k in keys)
    assert 0 < ttls[0] <= 2000 and 2000 < ttls[1] <= 3_600_000
    time.sleep(2.2)
    assert redis_store.count("login:acct:staff|dm|someone@example.com", 2) == 0
    assert len(list(redis_store.r.scan_iter(match=f"{{{redis_store.prefix}:rl}}:*"))) == 1


def test_redis_failure_modes(monkeypatch, client, world):
    dead = RedisStore("redis://127.0.0.1:1/0", "dead", timeout=0.2)
    local = Limiter(dead, "local")
    assert [local.hit("k", 3) for _ in range(5)] == [True, True, True, False, False]   # still limited (per process)
    assert local.status() == "degraded"
    closed = Limiter(dead, "closed")
    with pytest.raises(LimiterUnavailable):
        closed.hit("k", 3)
    monkeypatch.setattr("app.api.v1.auth.limiter", closed)
    r = login(client, world.super.email)
    assert r.status_code == 503 and r.headers["retry-after"] == "5"
    assert Limiter(MemoryStore()).status() == "local"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _servers(n: int, env_extra: dict) -> tuple[list[subprocess.Popen], list[str]]:
    from app.core.db import engine
    env = {**os.environ, "DATABASE_URL": engine.url.render_as_string(hide_password=False), "JWT_SECRET": settings.jwt_secret,
           "LOG_LEVEL": "ERROR", **env_extra}
    if "REDIS_URL" not in env_extra:
        env.pop("REDIS_URL", None)
    procs, urls = [], []
    for _ in range(n):
        port = _free_port()
        procs.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
                                       "--log-level", "error"], cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        urls.append(f"http://127.0.0.1:{port}")
    deadline = time.time() + 30
    for u in urls:
        while True:
            try:
                if httpx.get(f"{u}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                raise RuntimeError("API server did not start")
            time.sleep(0.2)
    return procs, urls


def _failed_logins(urls: list[str], n: int) -> list[int]:
    body = {"org_code": "DM", "email": f"brute-{uuid.uuid4().hex[:6]}@example.com", "password": "wrong-password-1"}

    def one(i):
        return httpx.post(f"{urls[i % len(urls)]}{API}/auth/login", json=body, timeout=20).status_code
    with ThreadPoolExecutor(12) as ex:
        return list(ex.map(one, range(n)))


@needs_redis
def test_two_api_servers_share_login_limits_through_redis(world):
    """Two separate API processes (as two hosts behind a load balancer). With Redis the account limit holds across both;
    the per-process control shows what each worker would allow on its own."""
    limit = settings.staff_login_failures_per_minute
    procs, urls = _servers(2, {"REDIS_URL": REDIS_URL, "RATE_LIMIT_PREFIX": f"dstest-{uuid.uuid4().hex[:8]}"})
    try:
        codes = _failed_logins(urls, 3 * limit)
    finally:
        for p in procs:
            p.terminate()
    assert codes.count(401) == limit and codes.count(429) == 2 * limit, codes
    procs, urls = _servers(2, {})
    try:
        control = _failed_logins(urls, 3 * limit)
    finally:
        for p in procs:
            p.terminate()
    assert control.count(401) == 2 * limit, control                       # per-process memory: limit x servers

