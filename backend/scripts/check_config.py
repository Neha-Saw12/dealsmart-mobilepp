"""Pre-deployment / start-up validation. Loads the settings exactly as the API does (production guards included) and
checks the dependencies a release needs. Prints problems without secret values; exits 1 on any failure.

    python -m scripts.check_config              # settings + database + Redis + migrations
    python -m scripts.check_config --static     # settings only (CI, before infrastructure exists)
    python -m scripts.check_config --pre-migrate  # settings + database + Redis (run before `alembic upgrade head`)
"""
import argparse
import shutil
import sys


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--static", action="store_true")
    p.add_argument("--pre-migrate", action="store_true")
    a = p.parse_args()
    problems: list[str] = []
    try:
        from app.core.config import settings
    except Exception as e:  # noqa: BLE001
        # only the messages (setting names), never pydantic's input echo, which would include secret values
        msgs = [f"{'.'.join(map(str, err['loc'])) or 'settings'}: {err['msg']}" for err in e.errors()] if hasattr(e, "errors") else [type(e).__name__]
        for m in msgs:
            print(f"FAIL {m}")
        return 1
    print(f"ok   settings (environment={settings.environment})")
    if settings.environment == "production":
        for tool in ("pg_dump", "gpg"):
            if not shutil.which(tool):
                problems.append(f"{tool} is not installed (backups)")
        if not settings.backup_gpg_recipient:
            problems.append("BACKUP_GPG_RECIPIENT is not set (encrypted backups)")
        if not settings.backup_s3_bucket:
            print("warn BACKUP_S3_BUCKET not set: backups stay on this host only")
        if not settings.alert_webhook_url:
            print("warn ALERT_WEBHOOK_URL not set: alerts go to the structured log only")
    if not a.static:
        from sqlalchemy import text

        from app.core.db import engine
        try:
            with engine.connect() as c:
                c.execute(text("SELECT 1"))
            print("ok   database reachable")
            if shutil.which("pg_dump"):
                import re
                import subprocess
                out = subprocess.run(["pg_dump", "--version"], capture_output=True, text=True).stdout   # "pg_dump (PostgreSQL) 17.2 ..."
                client = int(re.search(r"PostgreSQL\)\s*(\d+)", out).group(1))
                with engine.connect() as c:
                    server = int(c.execute(text("SHOW server_version_num")).scalar()) // 10000
                if client < server:
                    problems.append(f"pg_dump {client} is older than the PostgreSQL {server} server (backups would fail)")
                else:
                    print(f"ok   pg_dump {client} can dump PostgreSQL {server}")
        except Exception as e:  # noqa: BLE001
            problems.append(f"database unreachable ({type(e).__name__})")
        from app.core.ratelimit import limiter
        st = limiter.status()
        if st == "degraded":
            problems.append("Redis unreachable")
        else:
            print(f"ok   rate-limit store: {st}")
        if not a.pre_migrate and not problems:
            from app.core.db import SessionLocal
            from app.services.ops import readiness
            mig = readiness(SessionLocal)["checks"].get("migrations", {})
            if not mig.get("ok"):
                problems.append(f"database at migration {mig.get('current')}, code expects {mig.get('expected')}")
            else:
                print(f"ok   migrations at {mig['current']}")
    for pr in problems:
        print(f"FAIL {pr}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
