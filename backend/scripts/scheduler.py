"""Job scheduler for container deployments (the `scheduler` service in deploy/docker-compose.yml). Runs each job as
its own process (`python -m scripts.<job>`) on the schedule below; every job takes a PostgreSQL advisory lock and is
recorded in job_runs (app/services/ops.py), so a second scheduler replica - or cron on another host - can never run
a job twice concurrently. Times are UTC. Equivalent crontab lines are in deploy/RUNBOOK.md.

    python -m scripts.scheduler            # run forever
    python -m scripts.scheduler --list     # print the schedule
"""
import argparse
import logging
import os
import subprocess
import sys
import time
from datetime import UTC, datetime

from app.core.http import configure_logging

log = logging.getLogger("dealsmart.scheduler")

# name -> ("every", minutes) | ("daily", "HH:MM")
SCHEDULE: dict[str, tuple[str, object]] = {
    "monitor": ("every", 5),
    "expire_orders": ("every", 5),
    "subscription_jobs": ("every", 15),
    "apply_price_changes": ("every", 15),
    "reconcile_payments": ("every", 60),
    "purge_exports": ("every", 60),
    "backup_db": ("daily", os.environ.get("BACKUP_TIME_UTC", "20:30")),     # 02:00 IST
    "purge_gps": ("daily", "21:00"),
    "purge_ai_logs": ("daily", "21:15"),
    "purge_pending_customers": ("daily", "21:30"),
}
if os.environ.get("SCHEDULE_VERIFY_BACKUP", "").lower() in ("1", "true", "yes"):    # needs the backup private key
    SCHEDULE["verify_backup"] = ("daily", os.environ.get("VERIFY_BACKUP_TIME_UTC", "23:00"))


def due(kind: str, spec, last: datetime | None, now: datetime) -> bool:
    if kind == "every":
        return last is None or (now - last).total_seconds() >= int(spec) * 60
    hh, mm = (int(x) for x in str(spec).split(":"))
    at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return now >= at and (last is None or last < at)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--list", action="store_true")
    p.add_argument("--tick", type=float, default=20.0)
    a = p.parse_args()
    if a.list:
        for name, (kind, spec) in SCHEDULE.items():
            print(f"{name:22} {kind} {spec}")
        return
    configure_logging()
    started = datetime.now(UTC)
    # daily jobs are not fired retroactively at start-up; interval jobs start immediately
    last: dict[str, datetime | None] = {n: (started if k == "daily" and due(k, s, None, started) else None) for n, (k, s) in SCHEDULE.items()}
    running: dict[str, subprocess.Popen] = {}
    log.info("scheduler started", extra={"jobs": list(SCHEDULE)})
    while True:
        now = datetime.now(UTC)
        for name, proc in list(running.items()):
            if proc.poll() is not None:
                (log.info if proc.returncode == 0 else log.error)("job exited", extra={"job": name, "exit_code": proc.returncode})
                del running[name]
        for name, (kind, spec) in SCHEDULE.items():
            if name not in running and due(kind, spec, last[name], now):
                last[name] = now
                running[name] = subprocess.Popen([sys.executable, "-m", f"scripts.{name}"])
        time.sleep(a.tick)


if __name__ == "__main__":
    main()
