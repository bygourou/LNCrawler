"""Fixed-window rate limiting on the shared (DatabaseCache) cache.

Used by the /report-error/ limiter today. Kept as a standalone helper so
the Ninja router replacing that DRF view can call the same code.
"""

import time

from django.core.cache import cache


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
