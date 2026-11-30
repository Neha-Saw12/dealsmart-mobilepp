"""Weekly restore drill: restores the newest backup into a throw-away database, validates the Alembic revision and every
table's row count against the manifest, then drops it. Needs CREATEDB on the server and the backup private key
(run it on the restricted restore host). Recorded in job_runs as `verify_backup`.

Usage: .venv/bin/python -m scripts.verify_backup [--maintenance-url postgresql+psycopg://...]"""
import argparse

from app.services.backup import verify_latest
from app.services.ops import main

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--maintenance-url", default=None, help="server to create the scratch database on (default: DATABASE_URL's server)")
    a = p.parse_args()
    main("verify_backup", lambda db: verify_latest(a.maintenance_url))
