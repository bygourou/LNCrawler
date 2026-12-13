import functools
import logging
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Generator, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock, Semaphore
from types import TracebackType
from typing import Any, Literal, Self

from lncrawl.constants import (
    DEFAULT_WORKERS,
    MAX_REQUESTS_PER_DOMAIN,
    RATE_LIMIT_STATUSES,
)
from lncrawl.utils.ratelimit import RateLimiter

logger = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1024)
def _host_semaphore(hostname: str) -> Semaphore:
    return Semaphore(MAX_REQUESTS_PER_DOMAIN)


# A host's slowdown state is dropped as soon as its delay has decayed back to zero, and the
# map is bounded too, so a search over thousands of hosts cannot grow it without limit.
MAX_HOST_SLOWDOWNS = 1024
SLOWDOWN_MIN_SECONDS = 1.0
SLOWDOWN_MAX_SECONDS = 60.0
SLOWDOWN_CLEAN_TO_HALVE = 10


def _is_clean(status: int) -> bool:
    """Whether a served status says the host is healthy (only those halve the delay).

    A 5xx is the site failing, and counting a burst of them as clean would undo the delay a
    429 earned. A 429/503 is the throttle itself. A 3xx or the site's own 4xx (a 404 for a
    chapter link that moved) is the site answering as itself.
    """
    return status < 500 and status not in RATE_LIMIT_STATUSES


class _HostSlowdownState:
    __slots__ = ("clean", "interval", "next_allowed_at")

    def __init__(self) -> None:
        self.interval = 0.0  # seconds to leave between two requests to this host
        self.next_allowed_at = 0.0  # monotonic clock value
        self.clean = 0  # consecutive responses that were not a throttle


class HostSlowdown:
    """Per-host delay learnt from 429/503 answers.

    The delay starts at 0, becomes 1 s on the first 429/503, doubles on each further one up
    to 60 s, and halves after 10 clean responses; below 1 s it returns to 0 and the host's
    state is dropped. State is in memory, per process, shared by every crawler in it.

    The clock and the sleep are injectable so a test can drive the ramp without waiting.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._lock = Lock()
        # Least recently used first: an evicted host simply starts from 0 again.
        self._hosts: OrderedDict[str, _HostSlowdownState] = OrderedDict()

    def __len__(self) -> int:
        return len(self._hosts)

    def reset(self) -> None:
        """Forget every host (tests, and a process reused for another site set)."""
        with self._lock:
            self._hosts.clear()

    def interval(self, host: str) -> float:
        with self._lock:
            state = self._hosts.get(host)
            return state.interval if state is not None else 0.0

    def _state(self, host: str) -> _HostSlowdownState:
        state = self._hosts.get(host)
        if state is None:
            state = _HostSlowdownState()
            self._hosts[host] = state
            if len(self._hosts) > MAX_HOST_SLOWDOWNS:
                self._hosts.popitem(last=False)
        else:
            self._hosts.move_to_end(host)
        return state

    def gate(self, host: str, semaphore: Semaphore | None = None) -> HostGate:
        """The context manager for one request to ``host``: delay, then concurrency slot."""
        host = host or ""
        return HostGate(self, host, semaphore or _host_semaphore(host))

    def wait(self, host: str) -> None:
        """Reserve the host's next slot and sleep until it comes.

        The slot is reserved under the lock, so concurrent requests to one host are spaced
        by the delay without any of them sleeping inside it.
        """
        with self._lock:
            state = self._state(host)
            now = self._clock()
            start = max(now, state.next_allowed_at)
            state.next_allowed_at = start + state.interval
        delay = start - now
        if delay > 0:
            self._sleep(delay)

    def record(self, host: str, status: int | None) -> None:
        """Learn from one request: ``status`` is the answer, None a transport error.

        A 5xx is the site failing (a 500 counted as clean would halve a delay the crawl
        earned by being throttled); a 429/503 is the throttle itself. Everything else the
        site answers with is its own answer — a 404 for a dead chapter link says the host is
        healthy — so only those count towards the ten clean responses.
        """
        with self._lock:
            state = self._state(host)
            now = self._clock()
            if status in RATE_LIMIT_STATUSES:
                state.interval = min(
                    SLOWDOWN_MAX_SECONDS,
                    max(SLOWDOWN_MIN_SECONDS, state.interval * 2),
                )
                state.clean = 0
                # The retry that follows must wait the new delay too.
                state.next_allowed_at = max(state.next_allowed_at, now + state.interval)
            elif status is not None and _is_clean(status):
                # A served response that was not a throttle (2xx, a 3xx, a 404, ...).
                state.clean += 1
                if state.clean >= SLOWDOWN_CLEAN_TO_HALVE:
                    state.clean = 0
                    state.interval /= 2
                    if state.interval < SLOWDOWN_MIN_SECONDS:
                        state.interval = 0.0
                if state.interval == 0.0 and state.next_allowed_at <= now:
                    # Nothing to remember: the host is back to normal.
                    self._hosts.pop(host, None)


class HostGate:
    """The context manager ``TaskManager.domain_gate`` returns: delay, then semaphore."""

    __slots__ = ("_host", "_semaphore", "_slowdown")

    def __init__(self, slowdown: HostSlowdown, host: str, semaphore: Semaphore) -> None:
        self._slowdown = slowdown
        self._host = host
        self._semaphore = semaphore

    def __enter__(self) -> Self:
        self._slowdown.wait(self._host)
        self._semaphore.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        self._semaphore.release()
        if exc is None:
            self._slowdown.record(self._host, 200)
        else:
            # ``raise_for_status`` runs inside the gate, so a 429/503 arrives here as the
            # HTTP error carrying that status. A transport error carries none: neither a
            # throttle nor a sign the host is healthy, so it leaves the delay alone.
            self._slowdown.record(
                self._host, getattr(getattr(exc, "response", None), "status_code", None)
            )
        return False  # never swallow the error


# One per process: the spec's "state is per process".
_SLOWDOWN = HostSlowdown()


def reset_slowdown() -> None:
    """Forget the learnt delays of every host (tests)."""
    _SLOWDOWN.reset()


class TaskManager:
    """Thread pool + per-domain concurrency gate.

    Trimmed from upstream: no tqdm progress bars; progress is polled by the API
    instead.
    """

    def __init__(
        self,
        workers: int | None = None,
        ratelimit: float | None = None,
    ) -> None:
        self.init_executor(workers, ratelimit)

    def __del__(self) -> None:
        self.shutdown()

    @property
    def executor(self) -> ThreadPoolExecutor:
        return self._executor

    @property
    def workers(self) -> int:
        return self._executor._max_workers

    def shutdown(self, wait: bool = False) -> None:
        if hasattr(self, "_executor"):
            self._executor.shutdown(wait)
        limiter = getattr(self, "_limiter", None)
        if limiter is not None:
            limiter.shutdown()

    def init_executor(
        self,
        workers: int | None = None,
        ratelimit: float | None = None,
    ) -> None:
        self.shutdown()

        if ratelimit and ratelimit > 0:
            workers = 1  # a rate limit serializes requests anyway
            self._limiter = RateLimiter(ratelimit)
        elif hasattr(self, "_limiter"):
            del self._limiter

        self._executor = ThreadPoolExecutor(
            max_workers=workers or DEFAULT_WORKERS,
            thread_name_prefix="lncrawl_scraper",
        )

    def domain_gate(self, hostname: str | None) -> HostGate:
        """The per-host gate: the learnt delay, then the per-host concurrency semaphore."""
        return _SLOWDOWN.gate(hostname or "")

    def cancel_futures(self, futures: Iterable[Future[Any]]) -> None:
        for future in futures:
            if not future.done():
                future.cancel()

    def resolve_as_generator(
        self,
        futures: Iterable[Future[Any]],
        timeout: float | None = None,
        **kwargs: Any,
    ) -> Generator[Any]:
        try:
            for future in futures:
                try:
                    yield future.result(timeout)
                except KeyboardInterrupt:
                    raise
                except Exception as e:  # noqa: BLE001 -- one source/future failing must not fail the whole batch
                    logger.warning(f"{type(e).__name__}: {e}")
                    yield None
        finally:
            self.cancel_futures(futures)

    def resolve_bounded(
        self,
        calls: Iterable[tuple[Callable[..., Any], *tuple[Any, ...]]],
        window: int | None = None,
    ) -> Generator[Any]:
        """Submit ``(fn, *args)`` calls with a bounded sliding window and yield
        results in submission order.

        Unlike submitting every future up front, at most ``window`` calls are
        in flight, so the responses for thousands of pages are never all held
        in memory at once. Errors propagate and the remaining futures are
        cancelled.
        """
        queue: deque[Future[Any]] = deque()
        limit = max(window if window is not None else self.workers, 1)
        try:
            for call in calls:
                queue.append(self._executor.submit(call[0], *call[1:]))
                if len(queue) >= limit:
                    yield queue.popleft().result()
            while queue:
                yield queue.popleft().result()
        finally:
            self.cancel_futures(queue)
