"""Customer account recovery and verification.

* Codes: 8 characters (~40 bits) from an unambiguous alphabet, stored only as salted SHA-256 hashes, single use
  (used_at), short-lived (CUSTOMER_RESET_CODE_MINUTES / CUSTOMER_VERIFY_CODE_MINUTES), void after
  CUSTOMER_CODE_MAX_ATTEMPTS wrong tries. Issuing a new code voids the previous one of the same purpose.
* Delivery: the code is sealed (AES-GCM, MFA_ENCRYPTION_KEY) into a transactional outbox event and e-mailed by the
  worker after commit; the sealed value is scrubbed from the outbox once handled. Codes never appear in logs, API
  responses or audit data.
* Enumeration: a reset request for an unknown / inactive e-mail, or beyond the per-account quota, gets exactly the same
  response as a real one and does the same amount of request-time work; confirmation failures are one generic error.
* Registration: the reply never says whether the e-mail already has an account. A new e-mail gets a PENDING account
  (cannot sign in) and a registration code; the code holder chooses the password at confirmation and the account
  becomes ACTIVE with a verified e-mail. An e-mail with an active account instead receives a notice (at most hourly)
  explaining how to sign in or reset the password; no second account is ever created (unique org + e-mail).
* Session invalidation: a password reset or change, and "sign out everywhere", bump customers.token_version.
"""
import logging
import secrets
from datetime import timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import mfa as crypto
from app.core.config import settings
from app.core.security import burn_password_check, hash_password, verify_password
from app.models import (
    AuthCodePurpose, Cart, Customer, CustomerAddress, CustomerAuthCode, CustomerDevice, CustomerStatus, Organization,
    OutboxEvent,
)
from app.models.common import utcnow
from app.services import audit, notify, outbox
from app.services.transfers import TransferError

log = logging.getLogger("dealsmart.customer_account")
TOPIC_EMAIL = "customer.auth_email"
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
GENERIC = "The code is invalid or has expired. Request a new one."


def new_code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(8))


def _lookup(db: Session, org_code: str, email: str) -> Customer | None:
    c = db.scalar(select(Customer).join(Organization, Organization.id == Customer.org_id)
                  .where(Organization.code == org_code, Customer.email == email.strip().lower()))
    return c if c is not None and c.status == CustomerStatus.ACTIVE else None


def _issue(db: Session, c: Customer, purpose: AuthCodePurpose, minutes: int) -> None:
    now = utcnow()
    db.execute(update(CustomerAuthCode).where(CustomerAuthCode.customer_id == c.id, CustomerAuthCode.purpose == purpose,
                                              CustomerAuthCode.used_at.is_(None)).values(used_at=now))   # one live code at a time
    code = new_code()
    row = CustomerAuthCode(org_id=c.org_id, customer_id=c.id, purpose=purpose, code_hash=crypto.hash_recovery_code(code),
                           expires_at=now + timedelta(minutes=minutes))
    db.add(row)
    db.flush()
    outbox.enqueue_unique(db, c.org_id, TOPIC_EMAIL, f"cauth:{row.id}",
                          {"code_id": row.id, "sealed": crypto.seal(code, f"cauth:{row.id}")})
    audit.record(db, None, c.org_id, f"customer.{purpose.value}_requested", "customer", c.id, data={"customer_id": c.id})


def _recent(db: Session, c: Customer, purpose: AuthCodePurpose) -> int:
    return db.scalar(select(func.count(CustomerAuthCode.id)).where(
        CustomerAuthCode.customer_id == c.id, CustomerAuthCode.purpose == purpose,
        CustomerAuthCode.created_at >= utcnow() - timedelta(hours=1))) or 0


def request_password_reset(db: Session, org_code: str, email: str) -> None:
    """Always 'accepted' for the caller, whatever the e-mail."""
    c = _lookup(db, org_code, email)
    if c is None:
        crypto.hash_recovery_code(new_code())        # comparable request-time work
        return
    if _recent(db, c, AuthCodePurpose.PASSWORD_RESET) >= settings.customer_reset_requests_per_hour:
        log.info("password reset quota reached", extra={"event": "customer.reset_quota", "customer_id": c.id})
        return
    _issue(db, c, AuthCodePurpose.PASSWORD_RESET, settings.customer_reset_code_minutes)


def _check(db: Session, c: Customer, purpose: AuthCodePurpose, code: str) -> CustomerAuthCode | None:
    """The live code if it matches; a miss counts an attempt (and voids the code at the limit). Caller commits."""
    row = db.scalar(select(CustomerAuthCode).where(
        CustomerAuthCode.customer_id == c.id, CustomerAuthCode.purpose == purpose, CustomerAuthCode.used_at.is_(None),
        CustomerAuthCode.expires_at > utcnow()).order_by(CustomerAuthCode.id.desc()).limit(1).with_for_update())
    if row is None:
        return None
    if not crypto.check_recovery_code(code, row.code_hash):
        row.attempts += 1
        if row.attempts >= settings.customer_code_max_attempts:
            row.used_at = utcnow()
        return None
    row.used_at = utcnow()
    return row


def confirm_password_reset(db: Session, org_code: str, email: str, code: str, new_password: str) -> bool:
    c = _lookup(db, org_code, email)
    if c is None:
        crypto.hash_recovery_code(code)
        burn_password_check(new_password)
        return False
    if _check(db, c, AuthCodePurpose.PASSWORD_RESET, code) is None:
        audit.record(db, None, c.org_id, "customer.password_reset_failed", "customer", c.id, data={"customer_id": c.id})
        return False
    c.password_hash = hash_password(new_password)
    c.token_version = (c.token_version or 0) + 1          # every existing session ends
    audit.record(db, None, c.org_id, "customer.password_reset", "customer", c.id, data={"customer_id": c.id})
    return True


def register(db: Session, org_code: str, full_name: str, email: str, phone: str | None, password: str) -> None:
    """Always 'accepted' for the caller (unknown store aside): new, pending and existing e-mails look the same."""
    org = db.scalar(select(Organization).where(Organization.code == org_code))
    if org is None:
        raise TransferError(404, "Store not found")
    email = email.strip().lower()
    c = db.scalar(select(Customer).where(Customer.org_id == org.id, Customer.email == email))
    if c is None:
        c = Customer(org_id=org.id, full_name=full_name.strip(), email=email, phone=phone, status=CustomerStatus.PENDING,
                     password_hash=hash_password(password), email_verified=False, phone_verified=False)
        try:
            with db.begin_nested():
                db.add(c)
                db.flush()
        except IntegrityError:
            return                                    # a concurrent registration of this e-mail won; same reply
        _issue(db, c, AuthCodePurpose.REGISTRATION, settings.customer_verify_code_minutes)
        return
    burn_password_check(password)                     # same request-time work as creating the account
    if c.status == CustomerStatus.PENDING and _recent(db, c, AuthCodePurpose.REGISTRATION) < settings.customer_reset_requests_per_hour:
        c.full_name, c.phone = full_name.strip(), phone   # the latest sign-up details; the password is set at confirmation
        _issue(db, c, AuthCodePurpose.REGISTRATION, settings.customer_verify_code_minutes)
    elif c.status == CustomerStatus.ACTIVE:
        crypto.hash_recovery_code(new_code())
        outbox.enqueue_unique(db, c.org_id, TOPIC_EMAIL, f"cnotice:{c.id}:{utcnow():%Y%m%d%H}", {"notice": "account_exists", "customer_id": c.id})
    else:
        crypto.hash_recovery_code(new_code())


def confirm_registration(db: Session, org_code: str, email: str, code: str, password: str) -> Customer | None:
    """Activates a pending account with its registration code; the code holder sets the password. Caller commits."""
    c = db.scalar(select(Customer).join(Organization, Organization.id == Customer.org_id)
                  .where(Organization.code == org_code, Customer.email == email.strip().lower()))
    if c is None or c.status != CustomerStatus.PENDING:
        crypto.hash_recovery_code(code)
        burn_password_check(password)
        return None
    if _check(db, c, AuthCodePurpose.REGISTRATION, code) is None:
        audit.record(db, None, c.org_id, "customer.registration_failed", "customer", c.id, data={"customer_id": c.id})
        return None
    c.password_hash = hash_password(password)
    c.status = CustomerStatus.ACTIVE
    c.email_verified, c.email_verified_at = True, utcnow()
    c.token_version = (c.token_version or 0) + 1
    audit.record(db, None, c.org_id, "customer.register", "customer", c.id, data={"customer_id": c.id})
    return c


def purge_pending(db: Session) -> int:
    """Data minimization: sign-ups never confirmed within CUSTOMER_PENDING_DAYS are deleted (name, password hash, codes).
    A pending account cannot sign in, order or hold anything else. Caller commits (scripts.purge_pending_customers)."""
    cutoff = utcnow() - timedelta(days=settings.customer_pending_days)
    ids = list(db.scalars(select(Customer.id).where(Customer.status == CustomerStatus.PENDING, Customer.created_at < cutoff)))
    if ids:
        db.execute(delete(CustomerAuthCode).where(CustomerAuthCode.customer_id.in_(ids)))
        db.execute(delete(Customer).where(Customer.id.in_(ids), Customer.status == CustomerStatus.PENDING))
    return len(ids)


def request_email_verification(db: Session, c: Customer) -> None:
    if c.email_verified:
        raise TransferError(409, "Your e-mail address is already verified")
    _issue(db, c, AuthCodePurpose.EMAIL_VERIFY, settings.customer_verify_code_minutes)


def confirm_email_verification(db: Session, c: Customer, code: str) -> bool:
    if c.email_verified:
        return True
    if _check(db, c, AuthCodePurpose.EMAIL_VERIFY, code) is None:
        return False
    c.email_verified, c.email_verified_at = True, utcnow()
    audit.record(db, None, c.org_id, "customer.email_verified", "customer", c.id, data={"customer_id": c.id})
    return True


def change_password(db: Session, c: Customer, current: str, new: str) -> None:
    if not verify_password(current, c.password_hash):
        raise TransferError(400, "Your current password is incorrect")
    c.password_hash = hash_password(new)
    c.token_version = (c.token_version or 0) + 1
    audit.record(db, None, c.org_id, "customer.password_changed", "customer", c.id, data={"customer_id": c.id})


def sign_out_everywhere(db: Session, c: Customer) -> None:
    c.token_version = (c.token_version or 0) + 1
    audit.record(db, None, c.org_id, "customer.sessions_revoked", "customer", c.id, data={"customer_id": c.id})


def delete_account(db: Session, c: Customer, password: str) -> None:
    """Permanently deactivates and anonymizes a customer account upon password confirmation.
    Complies with Apple App Store Guideline 5.1.1(v) and GDPR/DPDP right to be forgotten.
    Order and payment audit trails remain intact without dangling references."""
    if not verify_password(password, c.password_hash):
        burn_password_check(password)
        raise TransferError(400, "Incorrect password")

    now = utcnow()
    c.full_name = "Deleted Customer"
    c.email = f"deleted_{c.id}_{secrets.token_hex(4)}@deleted.dealsmart.internal"
    c.phone = None
    c.password_hash = ""
    c.status = CustomerStatus.SUSPENDED
    c.token_version = (c.token_version or 0) + 1

    # Remove active shopping cart
    db.execute(delete(Cart).where(Cart.customer_id == c.id))
    # Soft-delete saved addresses
    db.execute(update(CustomerAddress).where(CustomerAddress.customer_id == c.id).values(is_deleted=True))
    # Invalidate any live auth/verify codes
    db.execute(update(CustomerAuthCode).where(CustomerAuthCode.customer_id == c.id).values(used_at=now))
    # Unregister mobile push notification devices
    db.execute(delete(CustomerDevice).where(CustomerDevice.customer_id == c.id))

    audit.record(db, None, c.org_id, "customer.account_deleted", "customer", c.id, data={"customer_id": c.id})


TEMPLATES = {
    AuthCodePurpose.PASSWORD_RESET: ("Your DealsMart password reset code",
                                     "Your code to reset your DealsMart password is {code}. It expires in {minutes} minutes and works once.\n\n"
                                     "If you did not ask for this, ignore this e-mail; your password has not changed."),
    AuthCodePurpose.EMAIL_VERIFY: ("Verify your DealsMart e-mail",
                                   "Your DealsMart verification code is {code}. It expires in {minutes} minutes."),
    AuthCodePurpose.REGISTRATION: ("Finish creating your DealsMart account",
                                   "Your code to finish creating your DealsMart account is {code}. It expires in {minutes} minutes and works once.\n\n"
                                   "If you did not ask for this, ignore this e-mail; no account is created without the code."),
}
ACCOUNT_EXISTS = ("Your DealsMart account",
                  "Someone (probably you) tried to create a DealsMart account with this e-mail address, which already has an account. "
                  "No new account was created.\n\nSign in with your password, or use \"Forgot password?\" on the sign-in screen to choose a new one. "
                  "If this was not you, you can ignore this e-mail.")


def _handle_notice(db: Session, payload: dict) -> None:
    c = db.get(Customer, payload.get("customer_id"))
    if c is None or c.status != CustomerStatus.ACTIVE:
        return
    res = notify.deliver(notify.Message(kind="email", to=c.email, subject=ACCOUNT_EXISTS[0], body=ACCOUNT_EXISTS[1],
                                        template="customer.account_exists"))
    if res.status == "failed":
        raise RuntimeError("e-mail delivery failed")
    log.info("customer notice e-mail", extra={"event": "customer.notice_email", "status": res.status})


def handle_email(db: Session, org_id: int, payload: dict) -> None:
    """Outbox handler: e-mails the code, then scrubs the sealed code from the outbox row. Stale codes are not sent."""
    if payload.get("notice") == "account_exists":
        return _handle_notice(db, payload)
    row = db.get(CustomerAuthCode, payload.get("code_id"))
    try:
        if row is None or row.used_at is not None or row.expires_at <= utcnow() or not payload.get("sealed"):
            return
        c = db.get(Customer, row.customer_id)
        code = crypto.unseal(payload["sealed"], f"cauth:{row.id}")
        subject, body = TEMPLATES[row.purpose]
        minutes = settings.customer_reset_code_minutes if row.purpose == AuthCodePurpose.PASSWORD_RESET else settings.customer_verify_code_minutes
        res = notify.deliver(notify.Message(kind="email", to=c.email, subject=subject, body=body.format(code=code, minutes=minutes),
                                            template=f"customer.{row.purpose.value}"))
        if res.status == "failed":
            raise RuntimeError("e-mail delivery failed")   # retried by the worker (the code stays sealed until then)
        log.info("customer code e-mail", extra={"event": "customer.code_email", "status": res.status, "purpose": row.purpose.value})
    finally:
        # committed only when the handler succeeds (a failed delivery rolls back, keeping the sealed code for the retry)
        db.execute(update(OutboxEvent).where(OutboxEvent.org_id == org_id, OutboxEvent.dedup_key == f"cauth:{payload.get('code_id')}")
                   .values(payload={"code_id": payload.get("code_id"), "sealed": None}))
