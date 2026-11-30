"""Outbox worker: godown capacity, in-app notifications (Phase 4) and verified payment webhooks (Phase 7B).

    .venv/bin/python -m scripts.outbox_worker            # run forever (poll every 2 s)
    .venv/bin/python -m scripts.outbox_worker --once     # drain ready events and exit (cron-friendly)
    .venv/bin/python -m scripts.outbox_worker --sweep    # also queue a re-evaluation of every godown first
"""
import argparse
import time

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Location, LocationType
from app.services import outbox


def sweep() -> int:
    with SessionLocal() as db:
        locs = db.execute(select(Location.org_id, Location.id).where(Location.type == LocationType.WAREHOUSE,
                                                                     Location.is_active)).all()
        for org_id, loc_id in locs:
            outbox.enqueue_capacity(db, org_id, loc_id, {"type": "sweep"})
        db.commit()
    return len(locs)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    p.add_argument("--sweep", action="store_true")
    p.add_argument("--interval", type=float, default=2.0)
    a = p.parse_args()
    if a.sweep:
        print(f"queued {sweep()} godown evaluations")
    while True:
        r = outbox.run_until_idle(SessionLocal) if a.once else outbox.run_once(SessionLocal)
        if a.once:
            print(r)
            return
        if not r["processed"] and not r["failed"]:
            time.sleep(a.interval)


if __name__ == "__main__":
    main()
