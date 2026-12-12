"""The in-process watchdog of the long-lived loops (spec §12.3).

Docker marks a container unhealthy but never restarts it, and an autoheal sidecar would
need the Docker socket. So the scheduler and the crawler supervisor watch their own loops:
when a loop that should be ticking has not ticked for too long, the watchdog exits the
process (``os._exit(1)``) and compose's ``restart: unless-stopped`` brings the container
back.

A "loop" is a key with a deadline: ``watch(key, seconds)`` arms it, the loop refreshes it
every turn, and the watchdog fires once a deadline passes. The scheduler uses one key for
its task loop (``MAX_SILENCE_SECONDS``), one per running task (its ``max_runtime`` plus a
grace period, since a task may legitimately run for hours) and one for the harvest feeder
thread, which the scheduler cannot see otherwise.

The exit path never touches a logging handler: a hung loop may be holding that handler's
lock, and (for the scheduler) a database connection may be the thing that is stuck. So it
is one ``os.write(2, ...)`` and ``os._exit(1)``, after an optional hook that gets to release
a lock first. This module is imported from both processes, so it imports nothing but the
stdlib.
"""

import os
import threading
import time
from collections.abc import Callable
from typing import Self

# A loop that has not ticked for this long is hung (§12.3: 10 minutes).
MAX_SILENCE_SECONDS = 600

# How often the watchdog thread compares the deadlines with the clock.
CHECK_EVERY_SECONDS = 5

# How long the pre-exit hook may take. The scheduler's hook talks to the database, which may
# be the very thing that is hung: the exit matters more than the cleanup.
HOOK_TIMEOUT_SECONDS = 10


def die(message: str) -> None:
    """Write one line to stderr and leave without unwinding; a test seam."""
    try:
        os.write(2, message.encode("utf-8", "replace"))
    except Exception:  # noqa: BLE001, S110 -- the exit path must never raise
        pass
    os._exit(1)


class Watchdog:
    """Fire when a watched key stops being refreshed in time."""

    def __init__(
        self,
        name: str,
        on_fire: Callable[[list[tuple[str, str]]], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
        hook_timeout: float = HOOK_TIMEOUT_SECONDS,
    ) -> None:
        self.name = name
        # Called in a thread of its own before the exit, with the expired (key, description)
        # pairs: the scheduler's chance to release the task lock its worker cannot release.
        self.on_fire = on_fire
        self.clock = clock
        self.hook_timeout = hook_timeout
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._deadlines: dict[
            str, tuple[float, str]
        ] = {}  # key -> (deadline, description)
        self._thread: threading.Thread | None = None

    def watch(self, key: str, seconds: float, description: str = "") -> None:
        """Require ``key`` to be refreshed within ``seconds`` (re-arms it from now)."""
        with self._lock:
            self._deadlines[key] = (self.clock() + seconds, description or key)

    def release(self, key: str) -> None:
        """Stop watching ``key`` (a task that finished is not hung)."""
        with self._lock:
            self._deadlines.pop(key, None)

    def expired(self) -> list[tuple[str, str]]:
        """The (key, description) pairs whose deadline has passed, without firing."""
        with self._lock:
            now = self.clock()
            return [
                (key, description)
                for key, (deadline, description) in self._deadlines.items()
                if now >= deadline
            ]

    def check(self) -> list[tuple[str, str]]:
        """Fire if anything expired; return what fired (empty when all is well)."""
        late = self.expired()
        if late:
            self._fire(late)
        return late

    def _fire(self, late: list[tuple[str, str]]) -> None:
        # The snapshot is up to CHECK_EVERY_SECONDS old: a task that finished (or a loop
        # that ticked again) in that window must not cost a restart.
        late = self.expired()
        if not late:
            return
        message = "{} watchdog: {} stopped ticking; exiting\n".format(
            self.name,
            ", ".join(description for _key, description in late),
        )
        try:
            if self.on_fire is not None:
                self._call_hook(late)
        finally:
            # Even a hook that cannot run (no thread available, an import error) must not
            # leave the process unwatched: this is the last statement that runs.
            die(message)

    def _call_hook(self, late: list[tuple[str, str]]) -> None:
        """Run the hook in its own thread, bounded in time.

        A hook stuck on a dead database must not keep the process alive: the point of the
        watchdog is that the container restarts.
        """
        worker = threading.Thread(
            target=self._hook,
            args=(late,),
            name=f"watchdog-{self.name}-hook",
            daemon=True,
        )
        worker.start()
        worker.join(self.hook_timeout)

    def _hook(self, late: list[tuple[str, str]]) -> None:
        try:
            if self.on_fire is not None:
                self.on_fire(late)
        except Exception:  # noqa: BLE001, S110 -- the exit must happen even when the cleanup fails
            pass

    def _run(self, every: float) -> None:
        while not self.stopped.wait(every):
            self.check()

    def start(self, every: float = CHECK_EVERY_SECONDS) -> Self:
        """Start the checking thread; a second call is a no-op."""
        if self._thread is not None and self._thread.is_alive():
            return self
        self.stopped.clear()
        self._thread = threading.Thread(
            target=self._run, args=(every,), name=f"watchdog-{self.name}", daemon=True
        )
        self._thread.start()
        return self

    def stop(self, timeout: float = 5) -> None:
        """Stop checking (a restart of the process starts a fresh watchdog)."""
        self.stopped.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout)
