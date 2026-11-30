"""Deployment configuration validation: compose manifest structure and `docker compose config`, Dockerfiles, environment
examples, secret generation, and a production-mode API started from file-based secrets against a freshly migrated,
isolated database (readiness, docs off, HSTS, Redis shared limits, refusal of unsafe configuration)."""
import base64
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import create_engine, text

from app.core.config import Settings
from app.core.db import engine

from .test_hardening import REDIS_URL, needs_redis

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
BACKEND = ROOT / "backend"
COMPOSE = yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())
LONG_RUNNING = ("postgres", "redis", "api", "worker", "scheduler", "web")


def test_compose_services_have_health_checks_restart_policies_and_order():
    svc = COMPOSE["services"]
    assert set(svc) == {"postgres", "redis", "migrate", "api", "worker", "scheduler", "web"}
    for name in LONG_RUNNING:
        s = svc[name]
        assert s.get("restart") == "unless-stopped", name
        assert "healthcheck" in s or name == "web" or "healthcheck" in COMPOSE["x-api"], name
    assert svc["web"]["depends_on"]["api"]["condition"] == "service_healthy"
    assert "/health/ready" in " ".join(svc["api"]["healthcheck"]["test"])
    for name in ("api", "worker", "scheduler"):
        assert svc[name]["depends_on"]["migrate"]["condition"] == "service_completed_successfully", name
    assert svc["migrate"]["restart"] == "no" and "alembic upgrade head" in " ".join(svc["migrate"]["command"])
    assert "check_config" in " ".join(svc["migrate"]["command"])


def test_compose_injects_secrets_as_files_and_exposes_nothing_internal():
    svc, api = COMPOSE["services"], COMPOSE["x-api"]
    assert api["environment"]["SECRETS_DIR"] == "/run/secrets"
    assert set(api["secrets"]) >= {"database_url", "redis_url", "jwt_secret", "mfa_encryption_key"}
    assert all(v["file"].startswith("./secrets/") for v in COMPOSE["secrets"].values())
    secret_words = ("SECRET", "PASSWORD", "TOKEN", "API_KEY", "DATABASE_URL", "REDIS_URL", "ENCRYPTION_KEY")
    for name, s in [*svc.items(), ("x-api", api)]:
        for k, v in (s.get("environment") or {}).items():
            assert not any(w in k for w in secret_words) or str(v).startswith("/run/secrets"), (name, k)
        for p in s.get("ports", []):
            assert str(p).startswith("127.0.0.1:"), (name, p)                     # only web, only on localhost (TLS proxy in front)
    assert [n for n, s in svc.items() if s.get("ports")] == ["web"]
    assert COMPOSE["networks"]["backend"]["internal"] is True
    assert set(svc["postgres"]["networks"]) == {"backend"} and set(svc["redis"]["networks"]) == {"backend"}
    assert api["read_only"] is True and api["cap_drop"] == ["ALL"]
    assert "noeviction" in " ".join(svc["redis"]["command"]) and "requirepass" in " ".join(svc["redis"]["command"])
    images = [s["image"] for s in svc.values() if "image" in s]
    assert not any(i.endswith(":latest") or ":" not in i for i in images), images
    env = (DEPLOY / "env/api.env.example").read_text()
    web_ip = svc["web"]["networks"]["edge"]["ipv4_address"]
    assert f'TRUSTED_PROXIES=["{web_ip}","172.30.10.20"]' in env                # web BFF + TLS proxy only
    overlay = yaml.safe_load((DEPLOY / "docker-compose.tls-local.yml").read_text())
    assert overlay["services"]["proxy"]["networks"]["edge"]["ipv4_address"] == "172.30.10.20"
    assert "handle /api/v1/*" in (DEPLOY / "tls-local/Caddyfile").read_text()             # mobile API + webhooks routed


def test_env_example_contains_only_real_non_secret_settings():
    fields = set(Settings.model_fields)
    for line in (DEPLOY / "env/api.env.example").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            key = line.split("=", 1)[0].strip()
            assert key.lower() in fields or key == "WEB_CONCURRENCY", key
            assert not any(w in key for w in ("SECRET", "PASSWORD", "DATABASE_URL", "REDIS_URL", "ENCRYPTION_KEY", "API_KEY")), key
    assert (DEPLOY / ".gitignore").read_text().split() == ["secrets/", "env/*.env"]


def test_dockerfiles_run_as_non_root_with_health_checks_and_no_secrets():
    for df, ignore in ((BACKEND / "Dockerfile", BACKEND / ".dockerignore"), (ROOT / "frontend/Dockerfile", ROOT / "frontend/.dockerignore")):
        text_ = df.read_text()
        assert "\nUSER " in text_ and "USER root" not in text_ and "HEALTHCHECK" in text_, df
        assert not any(w in text_.upper() for w in ("JWT_SECRET=", "PASSWORD=", "API_KEY=")), df
        ignored = ignore.read_text().split()
        assert ".env" in ignored and ".env.*" in ignored, ignore
    assert "postgresql-client" in (BACKEND / "Dockerfile").read_text() and "gnupg" in (BACKEND / "Dockerfile").read_text()


def _staged_deploy(tmp_path) -> Path:
    stage = tmp_path / "deploy"
    shutil.copytree(DEPLOY, stage, ignore=shutil.ignore_patterns("secrets", "*.env"))
    (tmp_path / "backend").mkdir()
    (tmp_path / "frontend").mkdir()
    return stage


def test_make_secrets_generates_private_files_and_never_overwrites(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")
    stage = _staged_deploy(tmp_path)
    subprocess.run(["bash", str(stage / "make-secrets.sh")], check=True, capture_output=True)
    sec = stage / "secrets"
    files = {p.name: p for p in sec.iterdir()}
    assert {"postgres_password", "redis_password", "database_url", "redis_url", "jwt_secret", "mfa_encryption_key"} <= set(files)
    assert all(oct(p.stat().st_mode & 0o777) == "0o600" for p in files.values())
    assert len(base64.b64decode(files["mfa_encryption_key"].read_text())) == 32
    assert files["postgres_password"].read_text() in files["database_url"].read_text()
    before = {n: p.read_text() for n, p in files.items()}
    subprocess.run(["bash", str(stage / "make-secrets.sh")], check=True, capture_output=True)
    assert {n: p.read_text() for n, p in files.items()} == before


def test_docker_compose_config_validates(tmp_path):
    if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode != 0:
        pytest.skip("docker compose CLI not installed")
    stage = _staged_deploy(tmp_path)
    subprocess.run(["bash", str(stage / "make-secrets.sh")], check=True, capture_output=True)
    (stage / "secrets/backup_public_key.asc").write_text("placeholder")
    shutil.copy(stage / "env/api.env.example", stage / "env/api.env")
    r = subprocess.run(["docker", "compose", "config", "--quiet"], cwd=stage, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


# --- production-mode API from file secrets ------------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def migrated_db():
    name = f"dealsmart_test_deploy_{uuid.uuid4().hex[:8]}"
    admin = create_engine(engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = engine.url.set(database=name).render_as_string(hide_password=False)
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, capture_output=True, text=True,
                       env={**os.environ, "DATABASE_URL": url})
    assert r.returncode == 0, r.stderr[-2000:]
    yield url
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


def _secrets_dir(tmp_path, db_url: str) -> Path:
    d = tmp_path / "run-secrets"
    d.mkdir()
    for k, v in {"jwt_secret": base64.b64encode(os.urandom(48)).decode(), "mfa_encryption_key": base64.b64encode(os.urandom(32)).decode(),
                 "database_url": db_url, "redis_url": REDIS_URL}.items():
        (d / k).write_text(v)
        (d / k).chmod(0o600)
    return d


def _prod_env(secrets: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("JWT_SECRET", "DATABASE_URL", "REDIS_URL", "MFA_ENCRYPTION_KEY")}
    return {**env, "ENVIRONMENT": "production", "SECRETS_DIR": str(secrets), "RATE_LIMIT_PREFIX": f"dsdeploy-{uuid.uuid4().hex[:6]}",
            "LOG_LEVEL": "ERROR", "BACKUP_GPG_RECIPIENT": "backups@example.invalid", "PYTHONPATH": str(BACKEND)}


@needs_redis
def test_production_api_starts_from_file_secrets_and_refuses_unsafe_config(tmp_path, migrated_db):
    secrets = _secrets_dir(tmp_path, migrated_db)
    env = _prod_env(secrets)
    cwd = tmp_path            # like the container: no developer .env file (it would take precedence over secret files)
    r = subprocess.run([sys.executable, "-m", "scripts.check_config"], cwd=cwd, env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "migrations at" in r.stdout and "rate-limit store: ok" in r.stdout, r.stdout + r.stderr
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
                             "--no-proxy-headers", "--no-server-header", "--workers", "2"], cwd=cwd, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                ready = httpx.get(f"{base}/health/ready", timeout=2)
                break
            except httpx.HTTPError:
                time.sleep(0.2)
        assert ready.status_code == 200, ready.text
        body = ready.json()
        assert body["checks"]["migrations"]["ok"] and body["checks"]["rate_limit"] == "ok"
        assert "strict-transport-security" in ready.headers and "server" not in ready.headers
        assert httpx.get(f"{base}/docs").status_code == 404 and httpx.get(f"{base}/openapi.json").status_code == 404
    finally:
        proc.terminate()
        proc.wait(10)

    # unsafe production settings stop the process before it serves anything, without echoing secret values
    (secrets / "mfa_encryption_key").unlink()
    (secrets / "jwt_secret").write_text("short-secret-value")
    r = subprocess.run([sys.executable, "-c", "import app.main"], cwd=cwd, env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "MFA_ENCRYPTION_KEY" in r.stderr and "JWT_SECRET" in r.stderr
    assert "short-secret-value" not in r.stderr
