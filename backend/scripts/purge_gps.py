"""GPS retention: delete location history of completed/cancelled trips older than GPS_RETENTION_DAYS.
Run daily from cron:  .venv/bin/python -m scripts.purge_gps"""
# Runs through services.ops.run_job: overlap lock, job_runs record, structured log, non-zero exit on failure.
from app.services import customer_delivery, tracking
from app.services.ops import main

if __name__ == "__main__":
    # trip history of finished trips, and driver positions recorded during customer deliveries
    main("purge_gps", lambda db: {"purged": tracking.purge(db), "driver_locations_purged": customer_delivery.purge_locations(db)})
