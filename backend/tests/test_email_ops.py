"""SMTP channel and the operator e-mail check against a real SMTP conversation (in-process server, no network)."""
import socketserver
import threading
from types import SimpleNamespace

from app.services import notify
from scripts.check_email import check_dns, check_smtp


class _SMTP(socketserver.StreamRequestHandler):
    received: list[str] = []

    def handle(self):
        self.wfile.write(b"220 test ESMTP\r\n")
        data_mode, buf = False, []
        for raw in self.rfile:
            line = raw.decode().rstrip("\r\n")
            if data_mode:
                if line == ".":
                    _SMTP.received.append("\n".join(buf))
                    data_mode, buf = False, []
                    self.wfile.write(b"250 queued\r\n")
                else:
                    buf.append(line)
                continue
            cmd = line[:4].upper()
            if cmd == "EHLO":
                self.wfile.write(b"250-test\r\n250 8BITMIME\r\n")
            elif cmd in ("MAIL", "RCPT", "RSET", "NOOP"):
                self.wfile.write(b"250 ok\r\n")
            elif cmd == "DATA":
                data_mode = True
                self.wfile.write(b"354 go\r\n")
            elif cmd == "QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            else:
                self.wfile.write(b"502 no\r\n")


def server():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SMTP)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def settings_for(port, **kw):
    return SimpleNamespace(smtp_host="127.0.0.1", smtp_port=port, smtp_starttls=False, smtp_username=None, smtp_password=None,
                           email_from="DealsMart <no-reply@dealsmart.example>", **kw)


def test_smtp_channel_and_operator_check_send_a_real_smtp_message():
    srv = server()
    try:
        port = srv.server_address[1]
        r = notify.SmtpChannel(settings_for(port)).send(notify.Message(kind="email", to="qa@dealsmart.example", subject="Code",
                                                                         body="Your code is ABCD2345", template="t"))
        assert r.status == "sent"
        ok, detail = check_smtp(settings_for(port), "qa@dealsmart.example")
        assert ok and "test message accepted" in detail and "NO TLS" in detail            # plain test server is flagged
        assert len(_SMTP.received) == 2 and "Your code is ABCD2345" in _SMTP.received[0]
        assert "From: DealsMart <no-reply@dealsmart.example>" in _SMTP.received[0]
    finally:
        srv.shutdown()
    assert check_smtp(settings_for(1), None)[0] is False                                        # nothing listening
    assert check_smtp(SimpleNamespace(smtp_host=None), None) == (False, "SMTP_HOST is not set")


def test_dns_check_flags_missing_spf_dmarc_and_dkim():
    records = {"dealsmart.example": ["v=spf1 include:_spf.provider.example -all"], "_dmarc.dealsmart.example": ["v=DMARC1; p=quarantine"],
               "s1._domainkey.dealsmart.example": ["v=DKIM1; k=rsa; p=MIIB..."]}
    res = {n: ok for n, ok, _ in check_dns("dealsmart.example", "s1", lookup=lambda name: records.get(name, []))}
    assert res == {"SPF": True, "DMARC": True, "DKIM": True}
    res = {n: ok for n, ok, _ in check_dns("other.example", "s1", lookup=lambda name: [])}
    assert res == {"SPF": False, "DMARC": False, "DKIM": False}
