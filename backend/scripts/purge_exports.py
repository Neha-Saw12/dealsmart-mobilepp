"""Delete expired report export files (EXPORT_TTL_HOURS). Run hourly from cron: .venv/bin/python -m scripts.purge_exports"""
# Runs through services.ops.run_job: overlap lock, job_runs record, structured log, non-zero exit on failure.
from app.services import exports
from app.services.ops import main

if __name__ == "__main__":
    main("purge_exports", lambda db: {"expired": exports.purge_expired(db)})
