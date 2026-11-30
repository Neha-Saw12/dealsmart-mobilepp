"""Phase 7B payment reconciliation. Schedule (e.g. hourly) after the outbox worker:

    .venv/bin/python -m scripts.reconcile_payments --dry-run      # report only: provider lookups, no writes
    .venv/bin/python -m scripts.reconcile_payments                # open review records; apply provider-verified states
"""
import argparse
import json

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Organization
from app.services import reconciliation
from app.services.ops import main

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--grace-minutes", type=int, default=10)
    a = ap.parse_args()
    if a.dry_run:                                   # report only, never recorded as a job run
        with SessionLocal() as db:
            for org_id in db.scalars(select(Organization.id)).all():
                found = reconciliation.run(db, org_id, dry_run=True, grace_minutes=a.grace_minutes)
                db.rollback()
                print(json.dumps({"org_id": org_id, "dry_run": True, "findings": found}, default=str))
    else:
        def job(db):
            out = {}
            for org_id in db.scalars(select(Organization.id)).all():
                out[str(org_id)] = len(reconciliation.run(db, org_id, dry_run=False, grace_minutes=a.grace_minutes) or [])
                db.commit()
            return {"findings_per_org": out}
        main("reconcile_payments", job)
