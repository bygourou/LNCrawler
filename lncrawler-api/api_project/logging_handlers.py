"""Logging handler that opens a GitHub issue for every unexpected ERROR+ record.

A single handler attached to the project loggers therefore covers the web API,
the crawler worker, the scheduler and the in-process ``lncrawl`` library.

Records may opt out with ``extra={"no_github": True}`` and may override the
derived fingerprint/title/details with ``github_fingerprint``, ``github_title``
and ``github_details`` extras.
"""

import logging
import logging.handlers
import os
import queue
import threading
import time
import traceback
from typing import cast

from django.conf import settings

from api_project.github_issues import create_issue, fingerprint
from api_project.redaction import redact

_QUEUE_SIZE = 100
_FLUSH_TIMEOUT = 5.0


class ReopeningRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that recreates its file if it is deleted at runtime.

    Without this, a deleted log file keeps receiving writes into an orphaned
    inode. Before each record we check that the path still refers to the same
    file we have open, and if not we drop the stream so that the base
    FileHandler reopens (and recreates) it.
    """

    def emit(self, record: logging.LogRecord) -> None:
        # Best-effort pre-check: must never raise, the record is written regardless.
        try:
            self._reopen_if_needed()
        except Exception:  # noqa: BLE001, S110 -- best-effort pre-check must never raise (see comment above)
            pass
        super().emit(record)

    def _reopen_if_needed(self) -> None:
        if self.stream is None:
            # Rare path (delay=True or a previous failed reopen): make sure the
            # directory exists so the base class can open the file again.
            os.makedirs(os.path.dirname(self.baseFilename), exist_ok=True)
            return
        try:
            st = os.stat(self.baseFilename)
        except FileNotFoundError:
            stale = True
        else:
            fst = os.fstat(self.stream.fileno())
            stale = (st.st_dev, st.st_ino) != (fst.st_dev, fst.st_ino)
        if stale:
            # Ensure the directory exists before dropping the stream so the base class can reopen.
            os.makedirs(os.path.dirname(self.baseFilename), exist_ok=True)
            stream, self.stream = self.stream, None
            stream.close()


class GitHubIssueHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self._queue: queue.Queue[tuple[str, str, str]] = queue.Queue(
            maxsize=_QUEUE_SIZE
        )
        self._lock = threading.Lock()
        self._drain_thread: threading.Thread | None = None
        self._drain_pid: int | None = None

    def _ensure_drain(self) -> None:
        # gunicorn is configured with preload_app=True: this handler is built in
        # the master, then forked. Threads do not survive fork, so a worker's
        # records would pile up in its copied queue with nobody draining them
        # and every API-side report would be silently lost. Start (or restart
        # after fork) exactly one live drain thread per process, lazily.
        pid = os.getpid()
        if (
            self._drain_pid == pid
            and self._drain_thread is not None
            and self._drain_thread.is_alive()
        ):
            return
        with self._lock:
            if (
                self._drain_pid != pid
                or self._drain_thread is None
                or not self._drain_thread.is_alive()
            ):
                self._drain_thread = threading.Thread(
                    target=self._drain, daemon=True, name="github-issue-drain"
                )
                self._drain_thread.start()
                self._drain_pid = pid

    def emit(self, record: logging.LogRecord) -> None:
        # A logging handler must never raise; and must never block the caller.
        try:
            if getattr(record, "no_github", False):
                return
            self._ensure_drain()
            self._queue.put_nowait(self._build(record))
        except queue.Full:
            pass
        except Exception:  # noqa: BLE001 -- a logging handler must never raise
            self.handleError(record)

    def _build(self, record: logging.LogRecord) -> tuple[str, str, str]:
        message = redact(record.getMessage())
        exc_type = "Error"
        tb = ""
        if record.exc_info:
            exc = record.exc_info[0]
            exc_type = exc.__name__ if exc is not None else "Error"
            tb = redact("".join(traceback.format_exception(*record.exc_info)))

        fp = cast(
            str,
            getattr(record, "github_fingerprint", None)
            or fingerprint(record.name, exc_type, message),
        )
        first_line = message.splitlines()[0][:120] if message else exc_type
        title = cast(
            str,
            getattr(record, "github_title", None)
            or (f"[auto] {exc_type}: {first_line} ({fp})"),
        )

        service = getattr(settings, "SERVICE_NAME", "app")
        parts = [
            f"**Service:** `{service}`",
            f"**Logger:** `{record.name}`",
            f"**Where:** `{record.pathname}:{record.lineno}` in `{record.funcName}`",
            f"**Fingerprint:** `{fp}`",
            "",
            "```",
            message,
            "```",
        ]
        details = getattr(record, "github_details", None)
        if details:
            parts += ["", "**Details:**", "```", redact(str(details)), "```"]
        if tb:
            parts += ["", "```python", tb, "```"]
        return title, "\n".join(parts), fp

    def _drain(self) -> None:
        while True:
            title, body, fp = self._queue.get()
            try:
                create_issue(title, body, fp)
            except Exception:  # noqa: BLE001, S110 -- drain thread must survive a failed report
                pass
            finally:
                self._queue.task_done()

    def flush(self) -> None:
        # logging.shutdown() calls this right before a process exits: wait a
        # bounded time for queued reports so they are not dropped. Never raises.
        try:
            deadline = time.monotonic() + _FLUSH_TIMEOUT
            with self._queue.all_tasks_done:
                while self._queue.unfinished_tasks:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._queue.all_tasks_done.wait(remaining)
        except Exception:  # noqa: BLE001, S110 -- flush must never raise during shutdown
            pass
