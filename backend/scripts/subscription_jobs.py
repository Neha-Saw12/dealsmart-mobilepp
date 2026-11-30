"""Membership lifecycle job (idempotent): expires unpaid checkouts, moves ended terms to past-due / expired / cancelled
(end-of-term cancellations) and records expiry reminders. Cron every 15 minutes:
    .venv/bin/python -m scripts.subscription_jobs"""
# Runs through services.ops.run_job: overlap lock, job_runs record, structured log, non-zero exit on failure.
from app.services import subscriptions
from app.services.ops import main

if __name__ == "__main__":
    main("subscription_jobs", lambda db: subscriptions.run_jobs(db))
