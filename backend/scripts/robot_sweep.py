"""Robot safety sweep (Phase 7, simulation-first): heartbeat loss -> OFFLINE + incident, unacknowledged e-stops, command
expiry, customer no-shows -> return-to-base, then dispatch of queued missions (services.robotics.run_safety_sweep).

    .venv/bin/python -m scripts.robot_sweep                 # run forever (every 5 s); one worker at a time (advisory lock)
    .venv/bin/python -m scripts.robot_sweep --once          # one sweep, recorded in job_runs (cron-friendly)
    .venv/bin/python -m scripts.robot_sweep --purge         # telemetry retention purge (ROBOT_TELEMETRY_RETENTION_DAYS)

The sweep only issues signed commands and records incidents; it never drives a robot. Safety on the robot itself (on-board
e-stop, obstacle stop, stop-on-link-loss) must not depend on this process.
"""
import argparse
import hashlib
import logging
import time

from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.services import robotics
from app.services.ops import main as run_job_main

log = logging.getLogger("robot_sweep")
LOCK = int.from_bytes(hashlib.sha256(b"dealsmart-job:robot_sweep_loop").digest()[:8], "big", signed=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    p.add_argument("--purge", action="store_true")
    p.add_argument("--interval", type=float, default=5.0)
    a = p.parse_args()
    if a.purge:
        run_job_main("purge_robot_telemetry", lambda db: {"deleted": robotics.purge_telemetry(db)})
    if a.once:
        run_job_main("robot_sweep", robotics.run_safety_sweep)
    lock = SessionLocal()
    if not lock.scalar(select(func.pg_try_advisory_lock(LOCK))):
        raise SystemExit("another robot_sweep worker is running")
    try:
        while True:
            with SessionLocal() as db:
                try:
                    r = robotics.run_safety_sweep(db)
                    db.commit()
                    if any(r.values()):
                        log.info("robot sweep %s", r)
                except Exception:   # keep sweeping; a failed pass is rolled back and retried next tick
                    db.rollback()
                    log.exception("robot sweep failed")
            time.sleep(a.interval)
    finally:
        lock.close()


if __name__ == "__main__":
    main()
