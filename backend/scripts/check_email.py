"""E-mail delivery check for operators (no secrets printed).

    python -m scripts.check_email                        # DNS (SPF, DMARC) for the EMAIL_FROM domain + SMTP connect / TLS / login
    python -m scripts.check_email --dkim-selector s1     # also look up s1._domainkey.<domain>
    python -m scripts.check_email --send-to you@company   # and send one test message to a controlled inbox

Exit code 1 when a required check fails. Uses the API's own settings (EMAIL_FROM, SMTP_*), so it validates exactly
what the password-reset / verification e-mails will use.
"""
import argparse
import shutil
import smtplib
import ssl
import subprocess
import sys
from email.utils import parseaddr


def txt_records(name: str) -> list[str]:
    if not shutil.which("dig"):
        raise RuntimeError("dig is not installed")
    out = subprocess.run(["dig", "+short", "TXT", name], capture_output=True, text=True, timeout=15).stdout
    return ["".join(part.strip('"') for part in line.split('" "')) for line in out.splitlines() if line.strip()]


def check_dns(domain: str, dkim_selector: str | None, lookup=txt_records) -> list[tuple[str, bool, str]]:
    res = []
    spf = [r for r in lookup(domain) if r.lower().startswith("v=spf1")]
    res.append(("SPF", len(spf) == 1, spf[0] if spf else "no v=spf1 TXT record" if not spf else "more than one SPF record"))
    dmarc = [r for r in lookup(f"_dmarc.{domain}") if r.lower().startswith("v=dmarc1")]
    res.append(("DMARC", bool(dmarc), dmarc[0] if dmarc else "no _dmarc TXT record"))
    if dkim_selector:
        dkim = [r for r in lookup(f"{dkim_selector}._domainkey.{domain}") if "p=" in r]
        res.append(("DKIM", bool(dkim), "public key published" if dkim else f"no {dkim_selector}._domainkey record"))
    return res


def check_smtp(s, send_to: str | None) -> tuple[bool, str]:
    if not s.smtp_host:
        return False, "SMTP_HOST is not set"
    ctx = ssl.create_default_context()
    try:
        smtp = (smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=15, context=ctx) if s.smtp_port == 465
                else smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15))
        with smtp:
            smtp.ehlo()
            if s.smtp_port != 465 and s.smtp_starttls:
                smtp.starttls(context=ctx)          # certificate and host name are verified
                smtp.ehlo()
            if s.smtp_username:
                smtp.login(s.smtp_username, s.smtp_password or "")
            if send_to:
                from app.services.notify import Message, SmtpChannel
                SmtpChannel(s).send(Message(kind="email", to=send_to, subject="DealsMart e-mail delivery test",
                                            body="This is a delivery test from DealsMart operations. No action is needed.",
                                            template="ops.smtp_test"))
    except (OSError, smtplib.SMTPException, ssl.SSLError) as e:
        return False, f"{type(e).__name__}"
    return True, "connected" + (", TLS verified" if s.smtp_starttls or s.smtp_port == 465 else ", NO TLS") + \
        (", authenticated" if s.smtp_username else "") + (f", test message accepted for {send_to}" if send_to else "")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dkim-selector")
    p.add_argument("--send-to")
    p.add_argument("--skip-dns", action="store_true")
    a = p.parse_args()
    from app.core.config import settings
    domain = parseaddr(settings.email_from)[1].rpartition("@")[2]
    ok = True
    print(f"sender domain: {domain}   provider: {settings.email_provider}")
    if not a.skip_dns:
        try:
            for name, good, detail in check_dns(domain, a.dkim_selector):
                print(f"{'ok  ' if good else 'FAIL'} {name}: {detail}")
                ok &= good
        except RuntimeError as e:
            print(f"FAIL DNS: {e}")
            ok = False
    good, detail = check_smtp(settings, a.send_to)
    print(f"{'ok  ' if good else 'FAIL'} SMTP: {detail}")
    return 0 if ok and good else 1


if __name__ == "__main__":
    sys.exit(main())
