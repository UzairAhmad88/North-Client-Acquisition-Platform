"""In-process sliding-window rate limiting for the authentication endpoints (Phase 15.1).

Design notes
------------
* Time-based only: every counter expires by itself, so there is no permanent account lockout.
  A throttled caller is simply told how long to wait (HTTP 429 + Retry-After).
* Buckets (login): a per-client-IP bucket counts every attempt; a per-(client IP, email) bucket
  counts FAILED attempts only and is cleared by a successful login. The check happens before the
  credentials are verified, so the response is identical whether or not the email exists.
  The email is never a bucket on its own, so a third party cannot lock a victim out from
  elsewhere. Emails are stored only as a truncated SHA-256 digest.
* Client IP: the socket peer address, unless TRUSTED_PROXY_HOPS = N > 0, in which case the
  N-th address from the RIGHT of X-Forwarded-For is used (the entry appended by the proxy closest
  to the app that you control). Anything the client put to the left of that is ignored, so a
  spoofed header cannot choose the bucket. Malformed values fall back to the socket address.
* Limitation: state lives in this process's memory. With several workers/instances each keeps its
  own counters, so the effective limit is (limit x number of processes) and counters reset on
  restart. A shared store (e.g. Redis, already configured as REDIS_URL) is the upgrade path; the
  `SlidingWindowLimiter` interface is small on purpose.
"""

import hashlib
import ipaddress
import threading
import time
from collections import OrderedDict, deque
from typing import Callable, Deque, Optional, Tuple

from starlette.requests import Request

from app.core.config import settings
from app.core.exceptions import RateLimitedError


class SlidingWindowLimiter:
    """Thread-safe sliding-window counter with a bounded number of keys."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, max_keys: int = 50_000):
        self._clock = clock
        self._max_keys = max_keys
        self._events: "OrderedDict[str, Deque[float]]" = OrderedDict()
        self._lock = threading.Lock()

    def _prune(self, key: str, window: float, now: float) -> Deque[float]:
        q = self._events.get(key)
        if q is None:
            return deque()
        cutoff = now - window
        while q and q[0] <= cutoff:
            q.popleft()
        if not q:
            self._events.pop(key, None)
            return deque()
        return q

    def count(self, key: str, window: float) -> int:
        with self._lock:
            return len(self._prune(key, window, self._clock()))

    def retry_after(self, key: str, window: float, limit: int) -> int:
        """Seconds until the oldest counted event leaves the window (0 if under the limit)."""
        with self._lock:
            now = self._clock()
            q = self._prune(key, window, now)
            if len(q) < limit:
                return 0
            return max(1, int(q[0] + window - now) + 1)

    def hit(self, key: str, window: float) -> int:
        """Record one event and return how many are now in the window."""
        with self._lock:
            now = self._clock()
            q = self._prune(key, window, now)
            q.append(now)
            self._events[key] = q
            self._events.move_to_end(key)
            while len(self._events) > self._max_keys:
                self._events.popitem(last=False)
            return len(q)

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


def client_ip(request: Request, trusted_hops: int) -> str:
    """Resolve the client address without trusting arbitrary forwarded headers."""
    peer = request.client.host if request.client else "unknown"
    if trusted_hops <= 0:
        return peer
    raw = request.headers.get("x-forwarded-for")
    if not raw:
        return peer
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if len(parts) < trusted_hops:
        return peer  # fewer hops than configured: header is not from our proxy chain
    candidate = parts[-trusted_hops]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


def _email_digest(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]


class AuthRateLimiter:
    """Policy layer for /auth/login and /auth/register (reads thresholds from settings per call)."""

    def __init__(self, limiter: Optional[SlidingWindowLimiter] = None):
        self.limiter = limiter or SlidingWindowLimiter()

    @staticmethod
    def _enabled() -> bool:
        return bool(settings.rate_limit_enabled)

    def _deny(self, key: str, window: int, limit: int) -> None:
        raise RateLimitedError(self.limiter.retry_after(key, window, limit))

    # ---- login ----
    def check_login(self, request: Request, email: str) -> Tuple[str, str]:
        """Count this attempt and raise RateLimitedError when a bucket is exhausted.
        Returns the bucket keys needed by record_login_failure / record_login_success."""
        ip = client_ip(request, settings.trusted_proxy_hops)
        ip_key = f"login:ip:{ip}"
        acct_key = f"login:acct:{ip}:{_email_digest(email)}"
        if not self._enabled():
            return ip_key, acct_key
        window = settings.login_rate_limit_window_seconds
        ip_limit = settings.login_rate_limit_ip_attempts
        acct_limit = settings.login_rate_limit_account_failures
        if self.limiter.count(acct_key, window) >= acct_limit:
            self._deny(acct_key, window, acct_limit)
        if self.limiter.hit(ip_key, window) > ip_limit:
            self._deny(ip_key, window, ip_limit)
        return ip_key, acct_key

    def record_login_failure(self, acct_key: str) -> None:
        if self._enabled():
            self.limiter.hit(acct_key, settings.login_rate_limit_window_seconds)

    def record_login_success(self, acct_key: str) -> None:
        self.limiter.reset(acct_key)

    # ---- registration ----
    def check_register(self, request: Request) -> None:
        if not self._enabled():
            return
        ip = client_ip(request, settings.trusted_proxy_hops)
        key = f"register:ip:{ip}"
        window = settings.register_rate_limit_window_seconds
        limit = settings.register_rate_limit_attempts
        if self.limiter.hit(key, window) > limit:
            self._deny(key, window, limit)


auth_rate_limiter = AuthRateLimiter()
