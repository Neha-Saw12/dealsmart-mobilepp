"""Encrypted PostgreSQL backups, retention, restore and restore validation.

backup()   One consistent snapshot: a REPEATABLE READ transaction exports its snapshot, row counts and the Alembic
           revision are read inside it, and `pg_dump --snapshot` dumps exactly that state. The custom-format dump is
           streamed straight into `gpg --encrypt` for BACKUP_GPG_RECIPIENT (public key only on the database host; the
           private key stays offline with the restore operators), so no plaintext dump touches the disk. A manifest
           (<name>.json: checksums, sizes, revision, per-table row counts - no data, no credentials) sits next to it.
           Files are written as *.partial and renamed only when complete.
prune()    Deletes backups older than BACKUP_RETENTION_DAYS, always keeping the newest BACKUP_KEEP_MIN.
restore()  Into an EMPTY database that is not the application database (refused otherwise - a restore never
           overwrites data): verifies the ciphertext checksum, decrypts (needs the private key), verifies the plaintext
           checksum, pg_restore --single-transaction --exit-on-error, then validate().
validate() Alembic revision and every table's row count must equal the manifest.
Passwords reach pg_dump / pg_restore through PGPASSWORD (never argv); URLs are never logged.
"""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.common import utcnow

CHUNK = 1 << 20


class BackupError(Exception):
    pass


def _libpq(url: str | URL) -> tuple[list[str], dict]:
    """pg_dump / pg_restore connection arguments and environment for a SQLAlchemy URL (password via PGPASSWORD)."""
    u = make_url(url) if isinstance(url, str) else url
    args = ["--dbname", u.database or ""]
    if u.host:
        args += ["--host", u.host]
    if u.port:
        args += ["--port", str(u.port)]
    if u.username:
        args += ["--username", u.username]
    env = {**os.environ}
    if u.password:
        env["PGPASSWORD"] = u.password
    return args, env


def _gpg(*args: str) -> list[str]:
    cmd = ["gpg", "--batch", "--yes", "--quiet"]
    if settings.backup_gpg_home:
        cmd += ["--homedir", settings.backup_gpg_home]
    return [*cmd, *args]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _table_counts(conn) -> dict[str, int]:
    names = conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")).scalars().all()
    return {n: conn.execute(text(f'SELECT count(*) FROM "{n}"')).scalar_one() for n in names}


def _revision(conn) -> str | None:
    if conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar() is None:
        return None
    return conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()


def backup(db: Session, out_dir: str | None = None, recipient: str | None = None) -> dict:
    recipient = recipient or settings.backup_gpg_recipient
    if not recipient:
        raise BackupError("BACKUP_GPG_RECIPIENT is not configured (backups are always encrypted)")
    out = Path(out_dir or settings.backup_dir)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    url = db.get_bind().url
    name = f"{url.database}-{stamp}"
    final, partial = out / f"{name}.dump.gpg", out / f"{name}.dump.gpg.partial"

    # a dedicated REPEATABLE READ transaction: its exported snapshot is what pg_dump dumps and what the counts describe
    with db.get_bind().connect().execution_options(isolation_level="REPEATABLE READ") as conn, conn.begin():
        snapshot = conn.execute(text("SELECT pg_export_snapshot()")).scalar_one()
        counts, revision = _table_counts(conn), _revision(conn)
        args, env = _libpq(url)
        dump = subprocess.Popen(["pg_dump", "--format=custom", "--no-owner", "--no-privileges", f"--snapshot={snapshot}", *args],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        enc = subprocess.Popen(_gpg("--trust-model", "always", "--encrypt", "--recipient", recipient, "--output", str(partial)),
                               stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        plain_sha, plain_size = hashlib.sha256(), 0
        try:
            while chunk := dump.stdout.read(CHUNK):
                plain_sha.update(chunk)
                plain_size += len(chunk)
                enc.stdin.write(chunk)
        except BrokenPipeError:
            pass
        finally:
            enc.stdin.close()
        dump_err, enc_rc, dump_rc = dump.stderr.read().decode(errors="replace"), enc.wait(), dump.wait()
        enc_err = enc.stderr.read().decode(errors="replace")
    if dump_rc != 0 or enc_rc != 0 or plain_size == 0:
        partial.unlink(missing_ok=True)
        raise BackupError(f"backup failed (pg_dump rc={dump_rc}: {dump_err.strip()[:300]}; gpg rc={enc_rc}: {enc_err.strip()[:300]})")
    os.chmod(partial, 0o600)
    manifest = {
        "format": "dealsmart-backup-v1", "file": final.name, "created_at": utcnow().isoformat(), "database": url.database,
        "alembic_revision": revision, "table_counts": counts, "plaintext_sha256": plain_sha.hexdigest(), "plaintext_bytes": plain_size,
        "encrypted_sha256": _sha256_file(partial), "encrypted_bytes": partial.stat().st_size, "encryption": {"tool": "gpg", "recipient": recipient},
        "pg_dump": subprocess.run(["pg_dump", "--version"], capture_output=True, text=True).stdout.strip(),
    }
    mpath = out / f"{name}.json"
    mpath.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    os.chmod(mpath, 0o600)
    with partial.open("rb") as f:
        os.fsync(f.fileno())
    partial.rename(final)
    pruned = prune(out)
    offsite = upload_offsite(final, mpath)          # raises BackupError: the job fails and the monitor alerts
    return {"file": final.name, "encrypted_bytes": manifest["encrypted_bytes"], "alembic_revision": revision,
            "tables": len(counts), "rows": sum(counts.values()), "pruned": pruned, "offsite": offsite}


def _s3_client():
    import boto3  # noqa: PLC0415 - only needed when BACKUP_S3_BUCKET is set
    return boto3.client("s3", endpoint_url=settings.backup_s3_endpoint_url, region_name=settings.backup_s3_region)


def upload_offsite(encrypted: Path, manifest: Path) -> str:
    """Copies the (already GPG-encrypted) dump and its manifest to S3, with server-side encryption as a second layer.
    The dump is uploaded first and the manifest last, so a remote manifest always points at a complete dump."""
    if not settings.backup_s3_bucket:
        return "not_configured"
    s3 = _s3_client()
    try:
        for f in (encrypted, manifest):
            key = f"{settings.backup_s3_prefix}{f.name}"
            s3.upload_file(str(f), settings.backup_s3_bucket, key, ExtraArgs={"ServerSideEncryption": "AES256"})
            head = s3.head_object(Bucket=settings.backup_s3_bucket, Key=key)
            if int(head.get("ContentLength", -1)) != f.stat().st_size:
                raise BackupError(f"off-site copy of {f.name} has the wrong size")
    except BackupError:
        raise
    except Exception as e:  # noqa: BLE001 - botocore / network errors: reported without credentials or URLs
        raise BackupError(f"off-site upload failed ({type(e).__name__})") from None
    return f"s3://{settings.backup_s3_bucket}/{settings.backup_s3_prefix}{encrypted.name}"


def list_backups(out_dir: str | Path | None = None) -> list[dict]:
    """Complete backups (manifest + encrypted file), newest first."""
    out = Path(out_dir or settings.backup_dir)
    found = []
    for m in out.glob("*.json") if out.exists() else []:
        try:
            data = json.loads(m.read_text())
        except (OSError, ValueError):
            continue
        if data.get("format") == "dealsmart-backup-v1" and (out / data["file"]).exists():
            found.append({**data, "_manifest": str(m), "_path": str(out / data["file"])})
    return sorted(found, key=lambda d: d["created_at"], reverse=True)


def prune(out_dir: str | Path | None = None, now=None) -> int:
    now = now or utcnow()
    removed = 0
    for i, b in enumerate(list_backups(out_dir)):
        if i < settings.backup_keep_min:
            continue
        if now - datetime.fromisoformat(b["created_at"]) > timedelta(days=settings.backup_retention_days):
            Path(b["_path"]).unlink(missing_ok=True)
            Path(b["_manifest"]).unlink(missing_ok=True)
            removed += 1
    for stale in Path(out_dir or settings.backup_dir).glob("*.partial"):   # interrupted runs
        if now.timestamp() - stale.stat().st_mtime > 86400:
            stale.unlink(missing_ok=True)
    return removed


def _same_database(a: URL, b: URL) -> bool:
    norm = lambda u: ((u.host or "localhost").lower(), u.port or 5432, u.database)  # noqa: E731
    return norm(a) == norm(b)


def restore(manifest_path: str, target_url: str) -> dict:
    manifest = json.loads(Path(manifest_path).read_text())
    enc_path = Path(manifest_path).with_name(manifest["file"])
    target = make_url(target_url)
    if _same_database(target, make_url(settings.database_url)):
        raise BackupError("Refusing to restore into the application database; restore into a new, empty database")
    engine = create_engine(target)
    try:
        with engine.connect() as conn:
            tables = conn.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")).scalar_one()
        if tables:
            raise BackupError(f"Refusing to restore into a database that already has {tables} table(s); a restore never overwrites data")
        if _sha256_file(enc_path) != manifest["encrypted_sha256"]:
            raise BackupError("Encrypted backup checksum mismatch (corrupted or tampered file)")
        work = Path(tempfile.mkdtemp(prefix="dsrestore-"))
        os.chmod(work, 0o700)
        try:
            plain = work / "db.dump"
            r = subprocess.run(_gpg("--decrypt", "--output", str(plain), str(enc_path)), capture_output=True, text=True)
            if r.returncode != 0:
                raise BackupError(f"Decryption failed (is the private key available?): {r.stderr.strip()[:300]}")
            if _sha256_file(plain) != manifest["plaintext_sha256"]:
                raise BackupError("Decrypted dump checksum mismatch")
            args, env = _libpq(target)
            r = subprocess.run(["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction", *args, str(plain)],
                               capture_output=True, text=True, env=env)
            if r.returncode != 0:
                raise BackupError(f"pg_restore failed: {r.stderr.strip()[:500]}")
        finally:
            shutil.rmtree(work, ignore_errors=True)       # plaintext never outlives the restore
        return validate(manifest, engine)
    finally:
        engine.dispose()


def validate(manifest: dict, engine) -> dict:
    with engine.connect() as conn:
        counts, revision = _table_counts(conn), _revision(conn)
    mismatched = {t: {"expected": n, "restored": counts.get(t)} for t, n in manifest["table_counts"].items() if counts.get(t) != n}
    extra = sorted(set(counts) - set(manifest["table_counts"]))
    ok = not mismatched and not extra and revision == manifest["alembic_revision"]
    report = {"ok": ok, "file": manifest["file"], "alembic_revision": revision, "tables": len(counts), "rows": sum(counts.values()),
              "mismatched": mismatched, "unexpected_tables": extra}
    if not ok:
        raise BackupError(f"Restore validation failed: {json.dumps(report, default=str)[:800]}")
    return report


def verify_latest(maintenance_url: str | None = None, out_dir: str | None = None) -> dict:
    """Restore drill: newest backup -> fresh scratch database -> validate -> drop. Run where the private key is available."""
    backups = list_backups(out_dir)
    if not backups:
        raise BackupError("No complete backup found")
    latest = backups[0]
    admin = make_url(maintenance_url or settings.database_url).set(database="postgres")
    scratch = f"dealsmart_restore_check_{utcnow().strftime('%Y%m%d%H%M%S')}"
    eng = create_engine(admin, isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            c.execute(text(f'CREATE DATABASE "{scratch}"'))
        try:
            report = restore(latest["_manifest"], admin.set(database=scratch).render_as_string(hide_password=False))
        finally:
            with eng.connect() as c:
                c.execute(text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
    finally:
        eng.dispose()
    age_h = round((utcnow() - datetime.fromisoformat(latest["created_at"])).total_seconds() / 3600, 1)
    return {**report, "backup_age_hours": age_h}
