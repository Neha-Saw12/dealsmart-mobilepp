"""Scheduled-job runner and readiness checks.

run_job(): one cron invocation of a job. A PostgreSQL advisory lock (per job name) prevents overlapping runs across
hosts; a second concurrent invocation records `skipped_locked` and exits 0. Every run is recorded in `job_runs`
(separate session, so a failed job's rollback never loses its record). A failure logs a structured ERROR line and
exits non-zero, so cron / the scheduler / log alerting can page someone.
"""
import hashlib
import logging
import socket
import sys
import time
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.models import JobRun
from app.models.common import utcnow

log = logging.getLogger("dealsmart.jobs")

# expected maximum interval between successful runs (minutes); used by readiness / monitoring to flag stale jobs
JOBS: dict[str, int] = {
    "expire_orders": 15, "subscription_jobs": 30, "apply_price_changes": 30, "reconcile_payments": 180,
    "purge_exports": 180, "purge_gps": 2 * 1440, "purge_ai_logs": 2 * 1440,
    "purge_pending_customers": 2 * 1440,
    "backup_db": 1440 + 120, "verify_backup": 8 * 1440, "monitor": 15,
}


def _lock_key(name: str) -> int:
    return int.from_bytes(hashlib.sha256(f"dealsmart-job:{name}".encode()).digest()[:8], "big", signed=True)


def run_job(Session_: sessionmaker, name: str, fn: Callable[[Session], dict]) -> int:
    from app.core.http import configure_logging
    configure_logging()
    lock = Session_()
    try:
        if not lock.scalar(select(func.pg_try_advisory_lock(_lock_key(name)))):
            with Session_() as db:
                db.add(JobRun(job=name, status="skipped_locked", finished_at=utcnow(), duration_ms=0, host=socket.gethostname()[:120]))
                db.commit()
            log.warning("job skipped: previous run still holds the lock", extra={"job": name})
            return 0
        with Session_() as db:
            run = JobRun(job=name, status="running", host=socket.gethostname()[:120])
            db.add(run)
            db.commit()
            run_id = run.id
        started = time.perf_counter()
        status, result, error = "succeeded", None, None
        try:
            with Session_() as db:
                result = fn(db)
                db.commit()
        except Exception as e:  # noqa: BLE001 - recorded and re-signalled via exit code
            status, error = "failed", f"{type(e).__name__}: {e}"[:1000]
            log.exception("job failed", extra={"job": name, "job_run_id": run_id})
        with Session_() as db:
            r = db.get(JobRun, run_id)
            r.status, r.result, r.error = status, result, error
            r.finished_at, r.duration_ms = utcnow(), int((time.perf_counter() - started) * 1000)
            db.commit()
        log.info("job finished", extra={"job": name, "status": status, "job_run_id": run_id, "result": result})
        return 0 if status == "succeeded" else 1
    finally:
        try:
            lock.execute(select(func.pg_advisory_unlock(_lock_key(name))))
        finally:
            lock.close()


def main(name: str, fn: Callable[[Session], dict]) -> None:
    from app.core.db import SessionLocal
    sys.exit(run_job(SessionLocal, name, fn))


def job_status(db: Session) -> list[dict]:
    now = utcnow()
    out = []
    for name, every in JOBS.items():
        last_ok = db.scalar(select(func.max(JobRun.finished_at)).where(JobRun.job == name, JobRun.status == "succeeded"))
        last = db.scalar(select(JobRun).where(JobRun.job == name, JobRun.status.in_(["succeeded", "failed"])).order_by(JobRun.id.desc()).limit(1))
        out.append({"job": name, "expected_every_minutes": every, "last_success": last_ok,
                    "last_status": last.status if last else None,
                    "stale": last_ok is None or now - last_ok > timedelta(minutes=every)})
    return out


def readiness(Session_: sessionmaker) -> dict:
    checks: dict[str, object] = {}
    ok = True
    try:
        with Session_() as db:
            db.execute(text("SELECT 1"))
            checks["database"] = "ok"
            try:
                with db.begin_nested():
                    current = db.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))
            except Exception:  # noqa: BLE001 - schema not managed by Alembic (or not migrated at all)
                current = None
            head = _alembic_head()
            checks["migrations"] = {"current": current, "expected": head, "ok": current == head}
            ok = current == head
            jobs = job_status(db)
            checks["jobs"] = {"stale": [j["job"] for j in jobs if j["stale"]], "failed_last_run": [j["job"] for j in jobs if j["last_status"] == "failed"]}
        from app.core import ratelimit
        checks["rate_limit"] = ratelimit.limiter.status()   # ok | local (per process) | degraded (Redis unreachable)
        if checks["rate_limit"] == "degraded" and ratelimit.limiter.failure_mode == "closed":
            ok = False                                   # limited routes would answer 503: take the instance out of rotation
    except Exception as e:  # noqa: BLE001 - readiness must answer, not raise
        checks["database"] = f"unavailable ({type(e).__name__})"
        ok = False
    return {"status": "ready" if ok else "not_ready", "checks": checks}


_head: str | None = None


def _alembic_head() -> str | None:
    global _head
    if _head is None:
        from pathlib import Path

        from alembic.config import Config
        from alembic.script import ScriptDirectory
        root = Path(__file__).resolve().parents[2]
        _head = ScriptDirectory.from_config(Config(str(root / "alembic.ini"))).get_current_head()
    return _head
