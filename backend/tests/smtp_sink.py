"""Local SMTP sink for development / integration tests: accepts every message and writes it to a directory as .eml.
Plain SMTP on 127.0.0.1 only (no TLS, no auth) - never a production relay.

    python -m tests.smtp_sink --port 8297 --dir /tmp/mail [--http-port 8296]

--http-port also serves `GET /latest?to=<address>&subject=<text in the subject>`: the newest stored message for that
recipient (404 if none), so an app test on an emulator, which cannot read the host directory, gets its e-mailed code.
"""
import argparse
import http.server
import socketserver
import threading
import time
import urllib.parse
import uuid
from pathlib import Path


def make_handler(outdir: Path):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.wfile.write(b"220 dealsmart-test-sink ESMTP\r\n")
            data, buf = False, []
            for raw in self.rfile:
                line = raw.decode(errors="replace").rstrip("\r\n")
                if data:
                    if line == ".":
                        path = outdir / f"{time.time_ns()}-{uuid.uuid4().hex[:6]}.eml"
                        path.write_text("\n".join(ln[1:] if ln.startswith("..") else ln for ln in buf) + "\n")
                        data, buf = False, []
                        self.wfile.write(b"250 queued\r\n")
                    else:
                        buf.append(line)
                    continue
                cmd = line[:4].upper()
                if cmd in ("EHLO", "HELO"):
                    self.wfile.write(b"250-dealsmart-test-sink\r\n250 8BITMIME\r\n")
                elif cmd in ("MAIL", "RCPT", "RSET", "NOOP"):
                    self.wfile.write(b"250 ok\r\n")
                elif cmd == "DATA":
                    data = True
                    self.wfile.write(b"354 end with .\r\n")
                elif cmd == "QUIT":
                    self.wfile.write(b"221 bye\r\n")
                    return
                else:
                    self.wfile.write(b"502 not implemented\r\n")
    return Handler


def latest(outdir: Path, to: str, subject: str = "") -> str | None:
    for path in sorted(outdir.glob("*.eml"), reverse=True):          # names start with time_ns: newest first
        text = path.read_text()
        head = text.split("\n\n", 1)[0].lower()
        subj = next((ln[8:] for ln in head.splitlines() if ln.startswith("subject:")), "")
        if f"to: {to.lower()}" in head and subject.lower() in subj:
            return text
    return None


def make_http_handler(outdir: Path):
    class Http(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            u = urllib.parse.urlsplit(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            text = latest(outdir, q.get("to", ""), q.get("subject", "")) if u.path == "/latest" and q.get("to") else None
            body = (text or "not found").encode()
            self.send_response(200 if text else 404)
            self.send_header("content-type", "text/plain; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    return Http


def serve(port: int, outdir: str, http_port: int | None = None) -> None:
    d = Path(outdir)
    d.mkdir(parents=True, exist_ok=True)
    if http_port:
        web = http.server.ThreadingHTTPServer(("127.0.0.1", http_port), make_http_handler(d))
        threading.Thread(target=web.serve_forever, daemon=True).start()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("127.0.0.1", port), make_handler(d)) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8297)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--http-port", type=int)
    a = ap.parse_args()
    serve(a.port, a.dir, a.http_port)
