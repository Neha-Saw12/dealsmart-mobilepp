"""Release reservations of customer orders the store did not confirm in time (ORDER_CONFIRM_MINUTES), and of
online orders not paid within PAYMENT_WINDOW_MINUTES (the provider is asked first; a late capture becomes a refund).
Run every few minutes from cron:  .venv/bin/python -m scripts.expire_orders"""
# Runs through services.ops.run_job: overlap lock, job_runs record, structured log, non-zero exit on failure.
from app.services import commerce
from app.services.ops import main

if __name__ == "__main__":
    main("expire_orders", lambda db: {"expired": commerce.expire_unconfirmed(db)})
