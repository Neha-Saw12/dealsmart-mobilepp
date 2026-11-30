"""Apply scheduled SKU price changes whose effective date has passed. Cron every few minutes:
    .venv/bin/python -m scripts.apply_price_changes"""
# Runs through services.ops.run_job: overlap lock, job_runs record, structured log, non-zero exit on failure.
from app.services import catalog
from app.services.ops import main

if __name__ == "__main__":
    main("apply_price_changes", lambda db: {"applied": catalog.apply_due_price_changes(db)})
