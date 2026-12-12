import threading
import time
from collections.abc import Callable
from typing import Any


class RateLimiter:
    """Controls the number of requests per second.

    Used by TaskManager when a source calls `init_executor(ratelimit=...)`.
    """

    def __init__(self, ratelimit: float) -> None:
        if ratelimit <= 0:
            raise ValueError("ratelimit should be a non-zero positive number")
        self.period = 1 / ratelimit
        self._closed = False
        self._time = 0.0
        self._lock = threading.Lock()

    def __enter__(self) -> None:
        self._time = time.monotonic()

    def __exit__(self, *exc: object) -> None:
        if self._closed:
            return
        delay = (self._time + self.period) - time.monotonic()
        self._time = time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def shutdown(self) -> None:
        self._closed = True

    def wrap(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        # The lock is held across the whole call: requests must start at least
        # `period` apart even when the main thread and a worker share this
        # limiter (ratelimit>0 forces workers=1, but callers may still overlap).
        def inner(*args: Any, **kwargs: Any) -> Any:
            with self._lock, self:
                return fn(*args, **kwargs)

        return inner
