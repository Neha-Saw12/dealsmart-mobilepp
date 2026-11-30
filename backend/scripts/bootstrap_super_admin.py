"""Create an organization and its first super admin. Password is read interactively, never from argv.

Usage: python -m scripts.bootstrap_super_admin --org-code DEALSMART --org-name DealsMart --email admin@example.com
"""
import argparse
import getpass

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.permissions import Role
from app.core.security import hash_password
from app.models import Organization, User


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--org-code", required=True)
    p.add_argument("--org-name", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--full-name", default="Super Admin")
    args = p.parse_args()

    password = getpass.getpass("Password (min 10 chars): ")
    if len(password) < 10:
        raise SystemExit("Password too short")

    with SessionLocal() as db:
        org = db.scalar(select(Organization).where(Organization.code == args.org_code))
        if org is None:
            org = Organization(code=args.org_code, name=args.org_name)
            db.add(org)
            db.flush()
        if db.scalar(select(User).where(User.org_id == org.id, User.email == args.email.lower())):
            raise SystemExit("User already exists")
        db.add(User(org_id=org.id, email=args.email.lower(), full_name=args.full_name,
                    password_hash=hash_password(password), role=Role.SUPER_ADMIN))
        db.commit()
    print(f"Created super admin {args.email} in org {args.org_code}")


if __name__ == "__main__":
    main()
