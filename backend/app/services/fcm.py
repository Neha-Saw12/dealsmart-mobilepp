"""Firebase Cloud Messaging HTTP v1 sender.

Credentials: FCM_PROJECT_ID plus a service-account key JSON (FCM_SERVICE_ACCOUNT_JSON, injected as a secret file via
SECRETS_DIR - never in source control or images). The service account signs a short-lived OAuth2 assertion (RS256);
the access token is cached until shortly before it expires. Device tokens and message bodies are never logged.
"""
import json
import threading
import time

import httpx
import jwt

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
ANDROID_CHANNEL = "dealsmart_updates"


class FcmError(Exception):
    """Transient failure (network, 5xx, quota): the caller retries later."""


class FcmClient:
    def __init__(self, project_id: str, service_account_json: str, transport: httpx.BaseTransport | None = None, timeout: float = 10.0):
        sa = json.loads(service_account_json)
        self.project_id = project_id
        self._email, self._key, self._token_uri = sa["client_email"], sa["private_key"], sa.get("token_uri", "https://oauth2.googleapis.com/token")
        self._http = httpx.Client(transport=transport, timeout=timeout)
        self._token: tuple[str, float] | None = None
        self._lock = threading.Lock()

    def __repr__(self) -> str:   # never print credentials
        return f"FcmClient(project={self.project_id!r})"

    def _access_token(self) -> str:
        with self._lock:
            if self._token and self._token[1] - 60 > time.time():
                return self._token[0]
            now = int(time.time())
            assertion = jwt.encode({"iss": self._email, "scope": SCOPE, "aud": self._token_uri, "iat": now, "exp": now + 3600},
                                   self._key, algorithm="RS256")
            try:
                r = self._http.post(self._token_uri, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
            except httpx.HTTPError as e:
                raise FcmError(f"oauth: {type(e).__name__}") from None
            if r.status_code != 200:
                raise FcmError(f"oauth: HTTP {r.status_code}")
            body = r.json()
            self._token = (body["access_token"], now + int(body.get("expires_in", 3600)))
            return self._token[0]

    def send(self, device_token: str, title: str, body: str, data: dict) -> str:
        """'sent' | 'unregistered' (token no longer valid: deactivate it) | 'rejected' (bad request). Raises FcmError when transient."""
        msg = {"message": {"token": device_token, "notification": {"title": title, "body": body},
                           "data": {k: str(v) for k, v in data.items()},
                           # channel created by the app at start-up ("Order and account updates")
                           "android": {"priority": "high", "notification": {"channel_id": ANDROID_CHANNEL}},
                           "apns": {"payload": {"aps": {"sound": "default"}}}}}
        try:
            r = self._http.post(f"https://fcm.googleapis.com/v1/projects/{self.project_id}/messages:send", json=msg,
                                headers={"Authorization": f"Bearer {self._access_token()}"})
        except httpx.HTTPError as e:
            raise FcmError(f"send: {type(e).__name__}") from None
        if r.status_code == 200:
            return "sent"
        if r.status_code == 404 or (r.status_code == 400 and "UNREGISTERED" in r.text):
            return "unregistered"
        if r.status_code in (401, 403):
            self._token = None
            raise FcmError(f"send: HTTP {r.status_code}")
        if r.status_code == 400:
            return "rejected"
        raise FcmError(f"send: HTTP {r.status_code}")


_client: FcmClient | None = None
_override: FcmClient | None = None


def set_client(c: FcmClient | None) -> None:
    global _override
    _override = c


def client() -> FcmClient | None:
    """None when FCM is not configured (push delivery is then reported as not_configured, never faked)."""
    global _client
    if _override is not None:
        return _override
    from app.core.config import settings
    if not (settings.fcm_project_id and settings.fcm_service_account_json):
        return None
    if _client is None:
        _client = FcmClient(settings.fcm_project_id, settings.fcm_service_account_json)
    return _client
