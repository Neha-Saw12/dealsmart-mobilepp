"""Encrypted database backup + retention (app/services/backup.py). Recorded in job_runs: a failure exits non-zero and
the monitor alerts on it; a missing daily success shows as a stale `backup_db` job.

Run daily: .venv/bin/python -m scripts.backup_db   (BACKUP_DIR, BACKUP_GPG_RECIPIENT, BACKUP_GPG_HOME, BACKUP_RETENTION_DAYS)"""
from app.services.backup import backup
from app.services.ops import main

if __name__ == "__main__":
    main("backup_db", backup)
