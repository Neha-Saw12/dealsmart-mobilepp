"""Deletes customer sign-ups whose e-mail code was never confirmed within CUSTOMER_PENDING_DAYS (data minimization).
Run daily: .venv/bin/python -m scripts.purge_pending_customers"""
from app.services.customer_account import purge_pending
from app.services.ops import main

if __name__ == "__main__":
    main("purge_pending_customers", lambda db: {"deleted": purge_pending(db)})
