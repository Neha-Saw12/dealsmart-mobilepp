"""Payment provider abstraction + Razorpay implementation (REST v1, HTTP Basic auth with key id / key secret).

Razorpay contract used (https://razorpay.com/docs/api/):
  POST /orders                          {amount (minor units), currency, receipt (<=40 chars), notes}
  GET  /orders/{order_id}/payments      payments made against a provider order
  GET  /payments/{payment_id}           status: created | authorized | captured | refunded | failed
  POST /payments/{payment_id}/capture   {amount, currency}   (when the account does not auto-capture)
  POST /payments/{payment_id}/refund    {amount, speed, receipt, notes}  -> refund status pending | processed | failed
  GET  /payments/{payment_id}/refunds
Checkout signature:  HMAC-SHA256(key_secret, "{razorpay_order_id}|{razorpay_payment_id}")
Webhook signature:   HMAC-SHA256(webhook_secret, raw request body)  in header X-Razorpay-Signature
Re-validated against https://razorpay.com/docs/ on 2026-10-09 (Phase 7B.1 report §3).

Secrets are only read from settings (environment). They are never logged or returned by the API.
"""
import hashlib
import hmac
import logging

import httpx

from app.core.config import settings

log = logging.getLogger("dealsmart.payments")


class ProviderError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.code, self.message, self.status, self.retryable = code, message[:300], status, retryable


class ProviderNotConfigured(Exception):
    pass


class RazorpayProvider:
    name = "razorpay"

    def __init__(self, key_id: str, key_secret: str, webhook_secret: str, base: str, timeout: float,
                 transport: httpx.BaseTransport | None = None, previous_webhook_secret: str | None = None):
        self.key_id = key_id
        self._secret = key_secret
        self._webhook_secret = webhook_secret
        self._previous_webhook_secret = previous_webhook_secret
        self._client = httpx.Client(base_url=base.rstrip("/") + "/", auth=(key_id, key_secret), timeout=timeout,
                                    transport=transport)

    def __repr__(self) -> str:  # never print secrets
        return f"RazorpayProvider(key_id={self.key_id[:12]}…)"

    def _req(self, method: str, path: str, json: dict | None = None) -> dict:
        try:
            r = self._client.request(method, path.lstrip("/"), json=json)
        except httpx.TimeoutException as e:
            raise ProviderError("provider_timeout", "Payment provider timed out", retryable=True) from e
        except httpx.TransportError as e:
            raise ProviderError("provider_unavailable", "Payment provider unreachable", retryable=True) from e
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
            except ValueError:
                err = {}
            code = str(err.get("code") or f"http_{r.status_code}")
            log.warning("razorpay %s %s -> %s %s", method, path.split("/")[0], r.status_code, code)
            raise ProviderError(code, str(err.get("description") or "Payment provider error"), r.status_code,
                                retryable=r.status_code >= 500 or r.status_code == 429)
        return r.json()

    # --- payments --------------------------------------------------------------------------------------
    def create_order(self, amount_minor: int, currency: str, receipt: str, notes: dict) -> dict:
        return self._req("POST", "orders", {"amount": amount_minor, "currency": currency, "receipt": receipt[:40],
                                             "notes": {k: str(v) for k, v in notes.items()}})

    def order_payments(self, provider_order_id: str) -> list[dict]:
        return self._req("GET", f"orders/{provider_order_id}/payments").get("items", [])

    def fetch_payment(self, payment_id: str) -> dict:
        return self._req("GET", f"payments/{payment_id}")

    def capture(self, payment_id: str, amount_minor: int, currency: str) -> dict:
        return self._req("POST", f"payments/{payment_id}/capture", {"amount": amount_minor, "currency": currency})

    # --- refunds ---------------------------------------------------------------------------------------
    def refund(self, payment_id: str, amount_minor: int, receipt: str, notes: dict) -> dict:
        return self._req("POST", f"payments/{payment_id}/refund", {"amount": amount_minor, "speed": "normal", "receipt": receipt,
                                                                    "notes": {k: str(v) for k, v in notes.items()}})

    def payment_refunds(self, payment_id: str) -> list[dict]:
        return self._req("GET", f"payments/{payment_id}/refunds").get("items", [])

    # --- signatures --------------------------------------------------------------------------------------
    def verify_checkout(self, provider_order_id: str, payment_id: str, signature: str) -> bool:
        expected = hmac.new(self._secret.encode(), f"{provider_order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature or "")

    def verify_webhook(self, raw: bytes, signature: str | None) -> bool:
        """Raw body only (never re-serialized). During secret rotation Razorpay retries older events signed with the
        previous secret, so that secret is also accepted while RAZORPAY_WEBHOOK_SECRET_PREVIOUS is set."""
        if not signature:
            return False
        ok = False
        for secret in (self._webhook_secret, self._previous_webhook_secret):
            if secret:
                ok |= hmac.compare_digest(hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(), signature)
        return ok


_override: RazorpayProvider | None = None
_cached: tuple[tuple, RazorpayProvider] | None = None


def set_provider(p: RazorpayProvider | None) -> None:
    """Tests inject a provider whose HTTP transport is a deterministic Razorpay stub (never real captures)."""
    global _override
    _override = p


def configured() -> bool:
    if _override is not None:
        return True
    kid = settings.razorpay_key_id or ""
    if not (kid and settings.razorpay_key_secret and settings.razorpay_webhook_secret):
        return False
    if kid.startswith("rzp_live_") and not settings.payments_allow_live:
        return False  # live payments are never enabled implicitly
    return True


def get_provider() -> RazorpayProvider:
    global _cached
    if _override is not None:
        return _override
    if not configured():
        raise ProviderNotConfigured("Online payments are not configured")
    key = (settings.razorpay_key_id, settings.razorpay_key_secret, settings.razorpay_webhook_secret,
           settings.razorpay_webhook_secret_previous, settings.razorpay_api_base)
    if _cached is None or _cached[0] != key:
        _cached = (key, RazorpayProvider(settings.razorpay_key_id, settings.razorpay_key_secret, settings.razorpay_webhook_secret,
                                         settings.razorpay_api_base, settings.provider_timeout_seconds,
                                         previous_webhook_secret=settings.razorpay_webhook_secret_previous))
    return _cached[1]
