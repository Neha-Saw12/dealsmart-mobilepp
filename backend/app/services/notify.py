"""Outbound notification contract (e-mail / SMS). E-mail: EMAIL_PROVIDER=smtp (any SMTP relay: SES, SendGrid, Postmark,
Mailgun ...) or `file` (development mailbox, refused in production). SMS has no provider. Unconfigured channels report
`not_configured` instead of pretending to deliver. Callers must treat delivery as best-effort and never let
a notification failure roll back a business transaction (send after commit, e.g. from the outbox worker).

To integrate a provider later, implement `Channel.send` (raise NotificationError on provider failure) and return it
from `channel()` when its credentials are configured.
"""
import logging
import os
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Literal, Protocol

log = logging.getLogger("dealsmart.notify")
Kind = Literal["email", "sms"]


class NotificationError(Exception):
    pass


@dataclass(frozen=True)
class Message:
    kind: Kind
    to: str
    subject: str | None
    body: str
    template: str            # stable template id, e.g. "subscription.expiry_reminder"


@dataclass(frozen=True)
class Result:
    status: Literal["sent", "not_configured", "failed"]
    provider: str | None = None
    provider_message_id: str | None = None
    error: str | None = None


class Channel(Protocol):
    name: str

    def send(self, msg: Message) -> Result: ...


class DisabledChannel:
    def __init__(self, kind: Kind):
        self.kind, self.name = kind, f"disabled-{kind}"

    def send(self, msg: Message) -> Result:
        log.info("notification not sent: no provider configured", extra={"kind": msg.kind, "template": msg.template})
        return Result(status="not_configured")


class SmtpChannel:
    """STARTTLS (or implicit TLS on port 465) with certificate verification; credentials from settings / secret files."""
    name = "smtp"

    def __init__(self, settings):
        self.s = settings

    def send(self, msg: Message) -> Result:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = self.s.email_from, msg.to, msg.subject or "DealsMart"
        m["Message-ID"] = f"<{uuid.uuid4().hex}@dealsmart>"
        m.set_content(msg.body)
        ctx = ssl.create_default_context()
        try:
            if self.s.smtp_port == 465:
                smtp = smtplib.SMTP_SSL(self.s.smtp_host, self.s.smtp_port, timeout=15, context=ctx)
            else:
                smtp = smtplib.SMTP(self.s.smtp_host, self.s.smtp_port, timeout=15)
            with smtp:
                if self.s.smtp_port != 465 and self.s.smtp_starttls:
                    smtp.starttls(context=ctx)
                if self.s.smtp_username:
                    smtp.login(self.s.smtp_username, self.s.smtp_password or "")
                smtp.send_message(m)
        except (OSError, smtplib.SMTPException) as e:
            raise NotificationError(f"smtp: {type(e).__name__}") from None
        return Result(status="sent", provider=self.name, provider_message_id=m["Message-ID"])


class FileChannel:
    """Development mailbox: one .eml file per message in EMAIL_FILE_DIR (0600). Refused when ENVIRONMENT=production."""
    name = "file"

    def __init__(self, directory: str):
        self.dir = Path(directory)

    def send(self, msg: Message) -> Result:
        self.dir.mkdir(parents=True, exist_ok=True)
        mid = uuid.uuid4().hex
        path = self.dir / f"{mid}.eml"
        path.write_text(f"To: {msg.to}\nSubject: {msg.subject or ''}\nX-Template: {msg.template}\n\n{msg.body}\n")
        os.chmod(path, 0o600)
        return Result(status="sent", provider=self.name, provider_message_id=mid)


_overrides: dict[str, Channel] = {}


def set_channel(kind: Kind, ch: Channel | None) -> None:
    if ch is None:
        _overrides.pop(kind, None)
    else:
        _overrides[kind] = ch


def channel(kind: Kind) -> Channel:
    if kind in _overrides:
        return _overrides[kind]
    if kind == "email":
        from app.core.config import settings
        if settings.email_provider == "smtp" and settings.smtp_host:
            return SmtpChannel(settings)
        if settings.email_provider == "file" and settings.environment != "production":
            return FileChannel(settings.email_file_dir)
    return DisabledChannel(kind)


def deliver(msg: Message) -> Result:
    """Never raises: provider errors become a `failed` result (logged without the message body or recipient)."""
    ch = channel(msg.kind)
    try:
        return ch.send(msg)
    except NotificationError as e:
        log.warning("notification failed", extra={"kind": msg.kind, "template": msg.template, "provider": ch.name})
        return Result(status="failed", provider=ch.name, error=str(e)[:300])
    except Exception as e:  # noqa: BLE001 - a provider bug must not break the caller
        log.exception("notification channel error", extra={"kind": msg.kind, "template": msg.template, "provider": ch.name})
        return Result(status="failed", provider=ch.name, error=type(e).__name__)
