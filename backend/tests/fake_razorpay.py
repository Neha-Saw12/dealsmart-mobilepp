"""Deterministic Razorpay REST stub for automated tests (no network, never real captures).

Used two ways:
  * pytest: `FakeRazorpay().provider()` -> a real RazorpayProvider whose httpx transport is this stub;
  * e2e:    `python -m tests.fake_razorpay --port 8198` serves the same API over HTTP for the isolated stack.
"""
import base64
import hashlib
import hmac
import itertools
import json
import threading

import httpx

KEY_ID, KEY_SECRET, WEBHOOK_SECRET = "rzp_test_stub0000000001", "stub-key-secret-not-real", "stub-webhook-secret-not-real"


class FakeRazorpay:
    def __init__(self):
        self.orders: dict[str, dict] = {}
        self.payments: dict[str, dict] = {}
        self.refunds: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.auto_capture = True
        self.refund_mode = "processed"     # processed | pending | fail | timeout_after_create
        self.order_mode = "ok"             # ok | down
        self._seq = itertools.count(1)
        self._lock = threading.Lock()

    # --- transport ----------------------------------------------------------------------------------------
    def provider(self):
        from app.services.payment_provider import RazorpayProvider
        return RazorpayProvider(KEY_ID, KEY_SECRET, WEBHOOK_SECRET, "https://api.razorpay.test/v1", 5,
                                transport=httpx.MockTransport(self.handle))

    def _id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._seq):014d}"

    def handle(self, req: httpx.Request) -> httpx.Response:
        auth = req.headers.get("authorization", "")
        if auth != "Basic " + base64.b64encode(f"{KEY_ID}:{KEY_SECRET}".encode()).decode():
            return httpx.Response(401, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "Authentication failed"}})
        path = req.url.path.split("/v1/", 1)[1].strip("/").split("/")
        body = json.loads(req.content) if req.content else {}
        with self._lock:
            self.calls.append((req.method, "/".join(path)))
            return self._route(req.method, path, body)

    def _route(self, method: str, path: list[str], body: dict) -> httpx.Response:
        if method == "POST" and path == ["orders"]:
            if self.order_mode == "down":
                return httpx.Response(503, json={"error": {"code": "SERVER_ERROR", "description": "Service unavailable"}})
            if not isinstance(body.get("amount"), int) or body["amount"] < 100:
                return httpx.Response(400, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "amount invalid"}})
            o = {"id": self._id("order"), "entity": "order", "amount": body["amount"], "currency": body["currency"],
                 "receipt": body.get("receipt"), "notes": body.get("notes", {}), "status": "created"}
            self.orders[o["id"]] = o
            return httpx.Response(200, json=o)
        if method == "GET" and len(path) == 3 and path[0] == "orders" and path[2] == "payments":
            return httpx.Response(200, json={"items": [p for p in self.payments.values() if p["order_id"] == path[1]]})
        if path[0] == "payments" and len(path) >= 2:
            p = self.payments.get(path[1])
            if p is None:
                return httpx.Response(400, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "The id provided does not exist"}})
            if method == "GET" and len(path) == 2:
                return httpx.Response(200, json=p)
            if method == "POST" and path[2:] == ["capture"]:
                if p["status"] != "authorized" or body.get("amount") != p["amount"]:
                    return httpx.Response(400, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "cannot capture"}})
                p.update(status="captured", captured=True)
                return httpx.Response(200, json=p)
            if method == "POST" and path[2:] == ["refund"]:
                done = sum(r["amount"] for r in self.refunds.values() if r["payment_id"] == p["id"] and r["status"] != "failed")
                if p["status"] != "captured" or body["amount"] + done > p["amount"]:
                    return httpx.Response(400, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "refund amount exceeds"}})
                if self.refund_mode == "fail":
                    return httpx.Response(400, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "Refund declined"}})
                r = {"id": self._id("rfnd"), "entity": "refund", "payment_id": p["id"], "amount": body["amount"], "currency": p["currency"],
                     "receipt": body.get("receipt"), "status": "pending" if self.refund_mode != "processed" else "processed"}
                self.refunds[r["id"]] = r
                if self.refund_mode == "timeout_after_create":
                    raise httpx.ReadTimeout("simulated timeout after the provider created the refund")
                return httpx.Response(200, json=r)
            if method == "GET" and path[2:] == ["refunds"]:
                return httpx.Response(200, json={"items": [r for r in self.refunds.values() if r["payment_id"] == p["id"]]})
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "description": "unknown route"}})

    # --- test controls (what the customer / Razorpay would do) ---------------------------------------------
    def pay(self, provider_order_id: str, status: str | None = None, amount: int | None = None, currency: str | None = None) -> dict:
        o = self.orders[provider_order_id]
        status = status or ("captured" if self.auto_capture else "authorized")
        p = {"id": self._id("pay"), "entity": "payment", "order_id": o["id"], "amount": amount or o["amount"],
             "currency": currency or o["currency"], "status": status, "method": "upi", "captured": status == "captured",
             "email": "customer@example.com", "contact": "+919000000000", "vpa": "someone@upi", "notes": o["notes"],
             "error_code": "BAD_REQUEST_ERROR" if status == "failed" else None,
             "error_description": "Payment declined by bank" if status == "failed" else None}
        self.payments[p["id"]] = p
        if status == "captured":
            o["status"] = "paid"
        return p

    def set_refund_status(self, refund_id: str, status: str) -> dict:
        self.refunds[refund_id]["status"] = status
        return self.refunds[refund_id]

    @staticmethod
    def checkout_signature(provider_order_id: str, payment_id: str) -> str:
        return hmac.new(KEY_SECRET.encode(), f"{provider_order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def webhook(event: str, *, payment: dict | None = None, refund: dict | None = None, event_id: str | None = None,
                secret: str = WEBHOOK_SECRET) -> tuple[bytes, dict]:
        payload = {}
        if payment is not None:
            payload["payment"] = {"entity": dict(payment)}
        if refund is not None:
            payload["refund"] = {"entity": dict(refund)}
        raw = json.dumps({"entity": "event", "account_id": "acc_stub", "event": event, "contains": list(payload),
                          "payload": payload, "created_at": 1760000000}).encode()
        sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return raw, {"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": event_id or hashlib.sha1(raw).hexdigest(),
                     "Content-Type": "application/json"}


def serve(port: int) -> None:
    """HTTP wrapper for the isolated e2e stack, plus /__test/pay to simulate a customer completing Checkout."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    fake = FakeRazorpay()

    class H(BaseHTTPRequestHandler):
        def _do(self):
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
            if self.path == "/__test/pay":
                req = json.loads(raw)
                p = fake.pay(req["provider_order_id"], req.get("status"))
                out, code = {"razorpay_order_id": p["order_id"], "razorpay_payment_id": p["id"],
                             "razorpay_signature": fake.checkout_signature(p["order_id"], p["id"])}, 200
            else:
                r = fake.handle(httpx.Request(self.command, f"http://stub{self.path}", headers=dict(self.headers), content=raw))
                out, code = r.json(), r.status_code
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _do

        def log_message(self, *a):
            pass

    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8198)
    serve(ap.parse_args().port)
