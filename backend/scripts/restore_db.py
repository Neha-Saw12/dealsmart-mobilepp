"""Restore a backup into a NEW, EMPTY database and validate it (refuses the application database and any database that
already has tables - a restore never overwrites data). Needs the backup private key in GNUPGHOME / BACKUP_GPG_HOME.

Usage: .venv/bin/python -m scripts.restore_db --manifest var/backups/dealsmart-20261012T010000Z.json \\
           --target-url postgresql+psycopg://user@host/dealsmart_restored
Cut-over to the restored database is a deliberate, separate step (see deploy/RUNBOOK.md)."""
import argparse
import json
import sys

from app.services.backup import BackupError, list_backups, restore

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", help="manifest (.json) of the backup to restore; default: the newest in BACKUP_DIR")
    p.add_argument("--target-url", required=True)
    a = p.parse_args()
    manifest = a.manifest or (list_backups() or [{}])[0].get("_manifest")
    if not manifest:
        sys.exit("No backup found")
    try:
        print(json.dumps(restore(manifest, a.target_url), indent=2, default=str))
    except BackupError as e:
        sys.exit(f"RESTORE FAILED: {e}")
