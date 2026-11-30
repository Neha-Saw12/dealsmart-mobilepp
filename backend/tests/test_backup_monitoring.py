"""Backups (encryption, consistency manifest, retention, failure detection), restore into an isolated database with
validation and overwrite refusals, the restore drill, and operational monitoring / alert delivery.

Uses real pg_dump / pg_restore / gpg with a throw-away key pair in a temporary GNUPGHOME; restores go to uniquely named
scratch databases that are dropped afterwards."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.core.config import settings
from app.core.db import SessionLocal, engine
from app.core.ratelimit import limiter
from app.models import JobRun, PaymentWebhookEvent
from app.models.common import utcnow
from app.models.payments import WebhookStatus
from app.services import backup as bk
from app.services import monitoring, ops

pytestmark = pytest.mark.skipif(not (shutil.which("pg_dump") and shutil.which("pg_restore") and shutil.which("gpg")),
                                reason="pg_dump / pg_restore / gpg not installed")
RECIPIENT = "backup-test@example.invalid"
TRIGGERS = "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal"


@pytest.fixture(scope="module")
def gpg_home():
    home = tempfile.mkdtemp(prefix="dsg")          # short path: gpg-agent socket length limits
    os.chmod(home, 0o700)
    subprocess.run(["gpg", "--batch", "--homedir", home, "--passphrase", "", "--quick-gen-key",
                    f"DealsMart Backup Test <{RECIPIENT}>", "default", "default", "never"], check=True, capture_output=True)
    yield home
    subprocess.run(["gpgconf", "--homedir", home, "--kill", "all"], capture_output=True)
    shutil.rmtree(home, ignore_errors=True)


@pytest.fixture
def backups(gpg_home, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "backup_gpg_home", gpg_home)
    monkeypatch.setattr(settings, "backup_gpg_recipient", RECIPIENT)
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    return tmp_path / "backups"


@pytest.fixture
def scratch_db():
    name = f"dealsmart_test_restore_{uuid.uuid4().hex[:8]}"
    admin = create_engine(engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    yield engine.url.set(database=name).render_as_string(hide_password=False)
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


def test_encrypted_backup_restores_into_isolated_database_and_validates(world, db, backups, scratch_db):
    db.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(64) PRIMARY KEY)"))
    db.execute(text("INSERT INTO alembic_version VALUES ('0016_staff_mfa')"))
    db.commit()
    try:
        _backup_restore_validate(world, db, backups, scratch_db)
    finally:
        db.rollback()
        db.execute(text("DROP TABLE alembic_version"))       # other tests expect the create_all schema without it
        db.commit()


def _backup_restore_validate(world, db, backups, scratch_db):
    result = bk.backup(db)
    files = sorted(p.name for p in backups.iterdir())
    assert len(files) == 2 and files[0].endswith(".dump.gpg") and files[1].endswith(".json")
    assert oct(backups.stat().st_mode & 0o777) == "0o700" and oct((backups / files[0]).stat().st_mode & 0o777) == "0o600"
    blob = (backups / files[0]).read_bytes()
    assert b"PGDMP" not in blob and world.super.email.encode() not in blob          # encrypted, not a plain dump
    manifest = json.loads((backups / files[1]).read_text())
    assert manifest["alembic_revision"] == "0016_staff_mfa" and manifest["table_counts"]["users"] == 6
    assert "password" not in json.dumps(manifest).lower() and result["rows"] == sum(manifest["table_counts"].values())

    report = bk.restore(str(backups / files[1]), scratch_db)
    assert report["ok"] and report["alembic_revision"] == "0016_staff_mfa" and report["rows"] == result["rows"]
    restored = create_engine(scratch_db)
    with restored.connect() as c:
        assert c.execute(text("SELECT count(*) FROM users WHERE email = :e"), {"e": world.super.email}).scalar() == 1
        # triggers (append-only protections) came back with the data
        assert c.execute(text(TRIGGERS)).scalar() == db.execute(text(TRIGGERS)).scalar() > 0
    restored.dispose()

    # never overwrite: a non-empty target, and the application database itself, are refused
    with pytest.raises(bk.BackupError, match="already has"):
        bk.restore(str(backups / files[1]), scratch_db)
    with pytest.raises(bk.BackupError, match="application database"):
        bk.restore(str(backups / files[1]), settings.database_url)


def test_tampered_or_undecryptable_backups_are_rejected(world, db, backups, scratch_db, monkeypatch):
    bk.backup(db)
    b = bk.list_backups()[0]
    enc = Path(b["_path"])
    original = enc.read_bytes()
    enc.write_bytes(original[:-10] + bytes(10))
    with pytest.raises(bk.BackupError, match="checksum"):
        bk.restore(b["_manifest"], scratch_db)
    enc.write_bytes(original)
    empty_home = tempfile.mkdtemp(prefix="dsn")                                    # no private key
    monkeypatch.setattr(settings, "backup_gpg_home", empty_home)
    try:
        with pytest.raises(bk.BackupError, match="Decryption failed"):
            bk.restore(b["_manifest"], scratch_db)
    finally:
        subprocess.run(["gpgconf", "--homedir", empty_home, "--kill", "all"], capture_output=True)
        shutil.rmtree(empty_home, ignore_errors=True)


def test_retention_keeps_minimum_and_prunes_old(backups, monkeypatch):
    backups.mkdir(parents=True)
    now = utcnow()
    for days in (1, 5, 20, 30, 40):
        name = f"dealsmart-{days}"
        (backups / f"{name}.dump.gpg").write_bytes(b"x")
        (backups / f"{name}.json").write_text(json.dumps({"format": "dealsmart-backup-v1", "file": f"{name}.dump.gpg",
                                                          "created_at": (now - timedelta(days=days)).isoformat()}))
    monkeypatch.setattr(settings, "backup_retention_days", 14)
    monkeypatch.setattr(settings, "backup_keep_min", 3)
    assert bk.prune(backups) == 2
    assert sorted(p.name for p in backups.glob("*.json")) == ["dealsmart-1.json", "dealsmart-20.json", "dealsmart-5.json"]


def test_backup_failure_is_detected_recorded_and_alerted(world, db, backups, monkeypatch):
    monkeypatch.setattr(settings, "backup_gpg_recipient", "nobody-without-a-key@example.invalid")
    assert ops.run_job(SessionLocal, "backup_db", bk.backup) == 1                  # non-zero exit for cron
    run = db.query(JobRun).filter_by(job="backup_db").one()
    assert run.status == "failed" and "gpg" in run.error and not list(backups.glob("*.gpg*"))   # no partial file left
    checks = {c["check"]: c for c in monitoring.run_checks(db)}
    assert checks["jobs"]["status"] == "critical" and "backup_db" in checks["jobs"]["failed"]
    assert checks["backups"]["status"] == "critical"


def test_restore_drill_job(world, db, backups):
    assert ops.run_job(SessionLocal, "backup_db", bk.backup) == 0
    assert ops.run_job(SessionLocal, "verify_backup", lambda s: bk.verify_latest()) == 0
    drill = db.query(JobRun).filter_by(job="verify_backup").one()
    assert drill.status == "succeeded" and drill.result["ok"] and drill.result["rows"] > 0
    assert not db.execute(text("SELECT 1 FROM pg_database WHERE datname LIKE 'dealsmart_restore_check_%'")).first()
    checks = {c["check"]: c for c in monitoring.run_checks(db)}
    assert checks["backups"]["status"] == "ok", checks["backups"]


# --- monitoring and alerting --------------------------------------------------------------------------------------------

class Receiver:
    def __init__(self):
        self.posts: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                outer.posts.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"


def test_webhook_failures_and_rejected_signatures_raise_alerts(world, db, client, monkeypatch):
    from .fake_razorpay import FakeRazorpay
    from app.services import payment_provider
    payment_provider.set_provider(FakeRazorpay().provider())
    try:
        for _ in range(2):
            r = client.post("/api/v1/payments/webhooks/razorpay", content=b'{"event":"payment.captured"}',
                            headers={"x-razorpay-signature": "forged", "content-type": "application/json"})
            assert r.status_code == 400
    finally:
        payment_provider.set_provider(None)
    monkeypatch.setattr(settings, "monitor_invalid_signature_threshold", 2)
    hooks = {c["check"]: c for c in monitoring.run_checks(db)}["payment_webhooks"]
    assert hooks["status"] == "warning" and hooks["rejected"] == 2
    old = utcnow() - timedelta(minutes=30)
    db.add_all([PaymentWebhookEvent(provider="razorpay", event_id=f"evt_{i}", event_type="payment.captured", payload={},
                                    status=WebhookStatus.FAILED if i < 3 else WebhookStatus.PENDING, received_at=old) for i in range(5)])
    db.commit()
    hooks = {c["check"]: c for c in monitoring.run_checks(db)}["payment_webhooks"]
    assert hooks["status"] == "critical" and hooks["failed"] == 3 and hooks["stuck"] == 2

    rx = Receiver()
    monkeypatch.setattr(settings, "alert_webhook_url", rx.url)
    out = monitoring.alert(monitoring.run_checks(db))
    assert "payment_webhooks" in out["notified"] and len(rx.posts) == 1
    assert "[CRITICAL] payment_webhooks" in rx.posts[0]["text"] and rx.posts[0]["environment"] == settings.environment
    assert not any(k in json.dumps(rx.posts[0]) for k in ("password", settings.jwt_secret))
    assert monitoring.alert(monitoring.run_checks(db))["notified"] == [] and len(rx.posts) == 1   # de-duplicated
    rx.server.shutdown()
    limiter.clear()
    monkeypatch.setattr(settings, "alert_webhook_url", "http://127.0.0.1:1/unreachable")
    assert monitoring.alert(monitoring.run_checks(db))["notified"] == []                         # delivery failure never raises


def test_monitor_and_readiness_report_redis_state(client, monkeypatch, db):
    from app.core.ratelimit import Limiter, RedisStore
    dead = Limiter(RedisStore("redis://127.0.0.1:1/0", "dead", timeout=0.2), "closed")
    monkeypatch.setattr("app.core.ratelimit.limiter", dead)
    monkeypatch.setattr("app.services.monitoring.limiter", dead)
    assert {c["check"]: c for c in monitoring.run_checks(db)}["rate_limit_store"]["status"] == "critical"
    ready = client.get("/health/ready").json()
    assert ready["checks"]["rate_limit"] == "degraded" and ready["status"] == "not_ready"


def test_dead_deliveries_and_backlog_are_reported(db):
    from app.models import OutboxEvent, OutboxStatus, Organization
    org = Organization(code="MON", name="Monitor Org")
    db.add(org)
    db.flush()
    db.add(OutboxEvent(org_id=org.id, topic="customer.push", payload={}, status=OutboxStatus.DEAD, attempts=5))
    db.commit()
    c = {x["check"]: x for x in monitoring.run_checks(db)}["outbox_delivery"]
    assert c["status"] == "warning" and c["dead"] == {"customer.push": 1}
    db.add(OutboxEvent(org_id=org.id, topic="customer.auth_email", payload={"code_id": 1, "sealed": None}, status=OutboxStatus.DEAD, attempts=5))
    db.commit()
    c = {x["check"]: x for x in monitoring.run_checks(db)}["outbox_delivery"]
    assert c["status"] == "critical"                                   # customers cannot receive reset codes
    assert set(c) == {"check", "status", "detail", "dead", "backlog"}   # topics and counts only, never payloads


class FakeS3:
    def __init__(self, fail=False, short=False):
        self.objects, self.fail, self.short = {}, fail, short

    def upload_file(self, path, bucket, key, ExtraArgs=None):  # noqa: N803 - boto3 signature
        if self.fail:
            raise ConnectionError("endpoint unreachable")
        assert ExtraArgs == {"ServerSideEncryption": "AES256"}
        self.objects[(bucket, key)] = Path(path).read_bytes()

    def head_object(self, Bucket, Key):  # noqa: N803
        n = len(self.objects[(Bucket, Key)])
        return {"ContentLength": n - 1 if self.short else n}


def test_offsite_copy_uploads_encrypted_dump_then_manifest(world, db, backups, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(settings, "backup_s3_bucket", "dm-backups-test")
    monkeypatch.setattr(bk, "_s3_client", lambda: s3)
    result = bk.backup(db)
    keys = [k for _, k in s3.objects]
    assert keys == [f"dealsmart-backups/{result['file']}", f"dealsmart-backups/{result['file'].replace('.dump.gpg', '.json')}"]
    assert result["offsite"] == f"s3://dm-backups-test/dealsmart-backups/{result['file']}"
    assert b"PGDMP" not in s3.objects[("dm-backups-test", keys[0])]                 # only ciphertext leaves the host


def test_offsite_failure_fails_the_job_and_is_reported(world, db, backups, monkeypatch):
    monkeypatch.setattr(settings, "backup_s3_bucket", "dm-backups-test")
    monkeypatch.setattr(bk, "_s3_client", lambda: FakeS3(fail=True))
    assert ops.run_job(SessionLocal, "backup_db", bk.backup) == 1
    run = db.query(JobRun).filter_by(job="backup_db").one()
    assert run.status == "failed" and "off-site upload failed (ConnectionError)" in run.error
    assert list(backups.glob("*.dump.gpg"))                                      # the local backup itself was kept
    monkeypatch.setattr(bk, "_s3_client", lambda: FakeS3(short=True))
    with pytest.raises(bk.BackupError, match="wrong size"):
        bk.backup(db)
