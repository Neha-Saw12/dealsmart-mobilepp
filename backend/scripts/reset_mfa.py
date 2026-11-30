"""Break-glass: remove a staff member's two-factor authentication when no administrator can (e.g. the only super
admin lost the authenticator and every recovery code). Needs shell access to a production host; audited (mfa.reset,
by=cli) and ends the user's sessions. The user enrolls again at the next sign-in.

Usage: python -m scripts.reset_mfa --org-code DEALSMART --email admin@example.com --reason "lost phone, ticket OPS-123"
"""
import argparse

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Organization, User
from app.services import mfa


def reset(db, org_code: str, email: str, reason: str) -> int:
    user = db.scalar(select(User).join(Organization, Organization.id == User.org_id)
                     .where(Organization.code == org_code, User.email == email.lower()))
    if user is None:
        raise SystemExit("No such user")
    mfa.admin_reset(db, None, user, reason)
    return user.id


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--org-code", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--reason", required=True)
    a = p.parse_args()
    if len(a.reason.strip()) < 5:
        raise SystemExit("Give a reason (ticket / incident reference)")
    with SessionLocal() as db:
        print(f"two-factor authentication reset for user {reset(db, a.org_code, a.email, a.reason)}; their sessions were revoked")


if __name__ == "__main__":
    main()
