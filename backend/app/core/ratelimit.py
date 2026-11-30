"""Sliding-window rate limiting shared by every API worker.

Backends
  * RedisStore  - production: one Redis instance shared by all workers / hosts. Each check is ONE Lua script
                  (atomic; Redis server time, so worker clock skew does not matter). Keys are hashed (no e-mail
                  addresses or IPs in Redis), carry a {hash tag} (multi-key scripts work on Redis Cluster) and
                  expire with their window.
  * MemoryStore - development / tests, and the fallback below. Per process.

acquire() checks every (key, limit) pair and records the hit on all of them only when all are under their limit, in
one atomic step, so N concurrent requests on N workers can never exceed a limit (no check-then-add race). release()
removes a recorded hit (a successful sign-in does not count as a failure).

Redis failure (RATE_LIMIT_FAILURE_MODE)
  * local (default): fall back to the per-process MemoryStore - limits stay enforced (per worker, so at most
    limit x workers) and never disappear; an ERROR is logged and /health/ready reports `rate_limit: degraded`.
    Redis is retried after a short back-off.
  * closed: refuse the limited request (HTTP 503). Strictest; sign-in is unavailable while Redis is down.
"""
import hashlib
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Sequence

log = logging.getLogger("dealsmart.ratelimit")

Limits = Sequence[tuple[str, int]]


class LimiterUnavailable(Exception):
    """The shared store is down and the failure mode is `closed`."""


class MemoryStore:
    def __init__(self):
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def _q(self, key: str, now: float, window: float) -> deque:
        q = self._hits.setdefault(key, deque())
        while q and now - q[0][0] > window:
            q.popleft()
        return q

    def acquire(self, limits: Limits, window: float) -> str | None:
        token = uuid.uuid4().hex
        with self._lock:
            now = time.monotonic()
            qs = [(self._q(k, now, window), n) for k, n in limits]
            if any(len(q) >= n for q, n in qs):
                return None
            for q, _ in qs:
                q.append((now, token))
            if len(self._hits) > 50_000:      # bound memory under key-spraying
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1][0] <= 3600}
        return token

    def release(self, keys: Sequence[str], token: str) -> None:
        with self._lock:
            for k in keys:
                if k in self._hits:
                    self._hits[k] = deque(e for e in self._hits[k] if e[1] != token)

    def count(self, key: str, window: float) -> int:
        with self._lock:
            return len(self._q(key, time.monotonic(), window))

    def add(self, key: str, window: float) -> None:
        with self._lock:
            now = time.monotonic()
            self._q(key, now, window).append((now, uuid.uuid4().hex))

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()

    def ping(self) -> bool:
        return True


_NOW = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
"""
# KEYS = limited keys; ARGV = window_ms, member, limit_1 .. limit_n. Returns 1 when recorded, 0 when over a limit.
_ACQUIRE = _NOW + """
local win = tonumber(ARGV[1])
for i, k in ipairs(KEYS) do
  redis.call('ZREMRANGEBYSCORE', k, '-inf', now - win)
  if redis.call('ZCARD', k) >= tonumber(ARGV[2 + i]) then return 0 end
end
for i, k in ipairs(KEYS) do
  redis.call('ZADD', k, now, ARGV[2])
  redis.call('PEXPIRE', k, win)
end
return 1
"""
_COUNT = _NOW + """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[1]))
return redis.call('ZCARD', KEYS[1])
"""
_ADD = _NOW + """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[1]))
redis.call('ZADD', KEYS[1], now, ARGV[2])
redis.call('PEXPIRE', KEYS[1], ARGV[1])
return 1
"""


class RedisStore:
    def __init__(self, url: str, prefix: str = "dealsmart", timeout: float = 0.5):
        import redis
        self.prefix = prefix
        self.r = redis.Redis.from_url(url, socket_timeout=timeout, socket_connect_timeout=timeout)
        self._acquire, self._count, self._add = (self.r.register_script(s) for s in (_ACQUIRE, _COUNT, _ADD))

    def key(self, name: str) -> str:
        return f"{{{self.prefix}:rl}}:{hashlib.sha256(name.encode()).hexdigest()[:40]}"

    def acquire(self, limits: Limits, window: float) -> str | None:
        token = uuid.uuid4().hex
        ok = self._acquire(keys=[self.key(k) for k, _ in limits], args=[int(window * 1000), token, *[n for _, n in limits]])
        return token if ok == 1 else None

    def release(self, keys: Sequence[str], token: str) -> None:
        pipe = self.r.pipeline(transaction=False)
        for k in keys:
            pipe.zrem(self.key(k), token)
        pipe.execute()

    def count(self, key: str, window: float) -> int:
        return int(self._count(keys=[self.key(key)], args=[int(window * 1000)]))

    def add(self, key: str, window: float) -> None:
        self._add(keys=[self.key(key)], args=[int(window * 1000), uuid.uuid4().hex])

    def clear(self) -> None:
        for k in self.r.scan_iter(match=f"{{{self.prefix}:rl}}:*", count=500):
            self.r.delete(k)

    def ping(self) -> bool:
        return bool(self.r.ping())


class Limiter:
    """Front for the configured store with the failure policy described in the module docstring."""

    RETRY_SECONDS = 5.0

    def __init__(self, store, failure_mode: str = "local"):
        self.store = store
        self.failure_mode = failure_mode
        self.local = store if isinstance(store, MemoryStore) else MemoryStore()
        self._down_until = 0.0

    @property
    def shared(self) -> bool:
        return not isinstance(self.store, MemoryStore)

    def _call(self, method: str, *args):
        if self.shared and time.monotonic() >= self._down_until:
            try:
                return getattr(self.store, method)(*args)
            except Exception as e:  # noqa: BLE001 - any Redis / network error -> failure policy
                self._down_until = time.monotonic() + self.RETRY_SECONDS
                log.error("rate-limit store unavailable", extra={"event": "ratelimit.store_down", "error": type(e).__name__,
                                                                 "failure_mode": self.failure_mode})
        if self.shared and self.failure_mode == "closed":
            raise LimiterUnavailable()
        return getattr(self.local, method)(*args)

    def acquire(self, limits: Limits, window: float = 60.0) -> str | None:
        return self._call("acquire", list(limits), window)

    def hit(self, key: str, limit: int, window: float = 60.0) -> bool:
        return self.acquire([(key, limit)], window) is not None

    def release(self, keys: Sequence[str], token: str) -> None:
        try:
            self._call("release", list(keys), token)
        except LimiterUnavailable:
            pass

    def count(self, key: str, window: float = 60.0) -> int:
        return self._call("count", key, window)

    def add(self, key: str, window: float = 60.0) -> None:
        self._call("add", key, window)

    def clear(self) -> None:
        self.local.clear()
        if self.shared:
            self.store.clear()

    def status(self) -> str:
        """ok | degraded (shared store unreachable) | local (no shared store configured: single-process only)."""
        if not self.shared:
            return "local"
        try:
            self.store.ping()
            return "ok"
        except Exception:  # noqa: BLE001
            return "degraded"


def build(settings) -> Limiter:
    if settings.redis_url:
        return Limiter(RedisStore(settings.redis_url, settings.rate_limit_prefix), settings.rate_limit_failure_mode)
    return Limiter(MemoryStore())


def _settings():
    from app.core.config import settings
    return settings


limiter = build(_settings())
