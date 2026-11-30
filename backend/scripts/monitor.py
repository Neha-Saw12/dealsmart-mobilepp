"""Operational monitor (app/services/monitoring.py): database, migrations, jobs, backups, payment webhooks, Redis.
Alerts go to the structured log and, if configured, ALERT_WEBHOOK_URL. Run every 5 minutes:
.venv/bin/python -m scripts.monitor        (--print shows the checks without sending anything)"""
import json
import sys

from app.services.monitoring import alert, run_checks
from app.services.ops import main

if __name__ == "__main__":
    if "--print" in sys.argv:
        from app.core.db import SessionLocal
        with SessionLocal() as db:
            print(json.dumps(run_checks(db), indent=2, default=str))
    else:
        main("monitor", lambda db: alert(run_checks(db)))
