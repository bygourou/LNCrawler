"""Rate limiting on the shared (DatabaseCache) cache.

Two flavours live here: the aligned fixed-window counter the
/report-error/ limiter uses (``hit_fixed_window``), and
``ScopedAnonRateThrottle``, a Ninja throttle reproducing DRF's
``AnonRateThrottle`` semantics for the auth domain's scoped rates.
"""

import time
from typing import Any, cast

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from ninja.throttling import AnonRateThrottle

from api_project.ninja_api import request_user


def hit_fixed_window(key: str, window_seconds: int, *, now: float | None = None) -> int:
    """Count one hit for `key` in its current fixed window; return the count.

    The window is the aligned bucket containing `now` (epoch seconds,
    defaulting to the current time), so the count resets at bucket
    boundaries however hits are spread inside the bucket: a FIXED window,
    not one sliding from the last hit. The cache entry expires at the
    bucket end.

    Best-effort across workers/processes: the increment is a get+set on
    DatabaseCache, so hits racing between workers can be lost. Strict
    limits would need Redis.
    """
    current = time.time() if now is None else now
    bucket = int(current // window_seconds)
    remaining = window_seconds - int(current % window_seconds)
    windowed_key = f"{key}:{bucket}"
    cache.add(windowed_key, 0, remaining)
    try:
        count = cache.incr(windowed_key)
    except ValueError:
        # Window expired between add and incr: start a fresh one.
        cache.add(windowed_key, 0, remaining)
        count = cache.incr(windowed_key)
    # DatabaseCache.incr() is a get+set under the default 300 s TTL, so
    # re-assert the expiry at the bucket end. (On LocMemCache incr keeps
    # the TTL and this touch sets the same bucket-end expiry.)
    cache.touch(windowed_key, remaining)
    return count


def _throttle_rates() -> dict[str, Any]:
    framework: dict[str, Any] = getattr(settings, "REST_FRAMEWORK", None) or {}
    return framework.get("DEFAULT_THROTTLE_RATES") or {}


class ScopedAnonRateThrottle(AnonRateThrottle):
    """DRF ``AnonRateThrottle`` scoped to one ``DEFAULT_THROTTLE_RATES`` key.

    Behaviour pinned against DRF (see ``tests/test_auth.py``): only
    anonymous requests are throttled (a user authenticated by token or
    session -- optional-auth included -- is let through); the history
    is a sliding window of timestamps in the shared cache under DRF's
    ``throttle_<scope>_<ident>`` key, and every allowed hit is recorded
    whether or not the view later succeeds. The rate is re-read from
    ``settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`` on every
    request, so tests can mutate that dict in place exactly as they
    could under DRF (whose throttle classes snapshot it at import);
    the env overrides (``THROTTLE_LOGIN`` and friends) are baked into
    ``settings.py`` the same way. ``NUM_PROXIES`` is likewise read from
    the same settings dict (DRF's default is ``None``, i.e. the whole
    ``X-Forwarded-For`` value, whitespace removed, is the identity).

    Attach with Ninja's ``throttle=`` so the check runs after auth and
    before body validation, as DRF's dispatch did. Ninja turns a
    refusal into its own ``Throttled`` exception; the handler in
    ``api_project.ninja_api`` renders it with DRF ``Throttled``'s body
    and ``Retry-After``.
    """

    def __init__(self, scope: str) -> None:
        # Deliberately not ``super().__init__``: Ninja's constructor
        # resolves the rate once, at import time, which would freeze
        # the settings override above.
        self.scope = scope
        self.rate: str | None = None
        self.num_requests: int | None = None
        self.duration: int | None = None
        self.history: list[float] = []
        self.key: str | None = None
        self.now: float = 0.0

    def get_rate(self) -> str | None:
        try:
            return cast("str | None", _throttle_rates()[self.scope])  # ty: ignore[invalid-argument-type] -- scope is always set in __init__; ty sees the base class Optional[str]
        except KeyError:
            raise ImproperlyConfigured(
                f"No default throttle rate set for '{self.scope}' scope"
            ) from None

    def parse_rate(self, rate: str | None) -> tuple[int | None, int | None]:
        # DRF's parser verbatim: the period is keyed on its first letter.
        if rate is None:
            return (None, None)
        num, period = rate.split("/")
        duration = {"s": 1, "m": 60, "h": 3600, "d": 86400}[period[0]]
        return (int(num), duration)

    def get_ident(self, request: HttpRequest) -> str | None:
        xff = request.headers.get("x-forwarded-for")
        remote_addr = cast("str | None", request.META.get("REMOTE_ADDR"))
        framework: dict[str, Any] = getattr(settings, "REST_FRAMEWORK", None) or {}
        num_proxies = cast("int | None", framework.get("NUM_PROXIES"))
        if num_proxies is not None:
            if num_proxies == 0 or xff is None:
                return remote_addr
            addrs = xff.split(",")
            client_addr = addrs[-min(num_proxies, len(addrs))]
            return client_addr.strip()
        return "".join(xff.split()) if xff else remote_addr

    def get_cache_key(self, request: HttpRequest) -> str | None:
        user = request_user(request)
        if user is not None and getattr(user, "is_authenticated", False):
            return None  # Only throttle unauthenticated requests.
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }

    def allow_request(self, request: HttpRequest) -> bool:
        self.rate = self.get_rate()
        if self.rate is None:
            return True
        self.num_requests, self.duration = self.parse_rate(self.rate)
        return super().allow_request(request)
