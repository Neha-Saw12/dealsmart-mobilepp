"""Pull prices from every approved, licensed provider-API price source (Phase 5). Licensed feeds are pushed and are
skipped here. A source whose licence has expired is skipped and reported. Run hourly:

    .venv/bin/python -m scripts.sync_price_sources
"""
from sqlalchemy import select

from app.models import PriceSource, SourceKind, SourceStatus
from app.services import pricing
from app.services.ops import main
from app.services.transfers import TransferError


def run(db) -> dict:
    out = {"synced": 0, "accepted": 0, "failed": []}
    ids = db.execute(select(PriceSource.id, PriceSource.org_id).where(PriceSource.kind == SourceKind.PROVIDER_API,
                                                                      PriceSource.status == SourceStatus.APPROVED)).all()
    for sid, org_id in ids:
        try:
            with db.begin_nested():
                r = pricing.sync_source(db, None, org_id, sid)
            out["synced"] += 1
            out["accepted"] += r["accepted"]
        except TransferError as e:
            out["failed"].append({"source_id": sid, "error": e.detail})
    return out


if __name__ == "__main__":
    main("sync_price_sources", run)
