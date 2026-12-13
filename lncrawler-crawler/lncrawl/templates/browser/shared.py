"""One Playwright browser per process.

``basic.py`` and ``challenge.py`` share the registry below rather than building a browser
each: a browser fallback during a crawl and a JS-challenge bootstrap in the same process
must not launch two Chromium instances. The
registry below hands out one lazily created ``Browser`` instead, and closes it explicitly on
the ``os._exit(0)`` path of ``run_crawler_job`` (that exit skips ``finally`` blocks).

Two locks, for two different races:

- ``_registry_lock`` protects the instance itself.
- ``_use_lock`` serializes whoever drives the single page. A browser has one page, so two
  crawlers sharing the process must take turns; the hold lasts a phase for
  ``BasicBrowserTemplate`` (it releases in ``close_browser``) and one page load for
  ``PassiveChallengeMixin`` (``use_browser``). The wait for it is bounded
  (``USE_LOCK_TIMEOUT``), so a holder that wedged fails the waiting job instead of hanging it.

Options (headless, timeout, user agent) are the first acquirer's: a second acquirer receives
the live browser as it is, since replacing it would launch the second Chromium this
module exists to avoid.
"""

import logging
import os
import threading
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from lncrawl.core.browser import Browser
from lncrawl.core.exeptions import LNException

logger = logging.getLogger(__name__)

# How long a caller waits for the one page before giving up. Ordinary contention lasts
# seconds and another crawler's whole browser phase lasts minutes; the bound exists because a
# holder that wedged (a raise between taking the lock and releasing it, a crawl that never
# returns) would otherwise freeze this process's browser for every later job on the host.
DEFAULT_USE_LOCK_TIMEOUT = 1800.0


class BrowserLockTimeout(LNException):
    """The one page stayed held past the bound: the job must fail, not queue behind it."""


def _lock_timeout() -> float:
    """``LNCRAWL_LOCK_TIMEOUT`` in seconds, or the default when unset or unusable."""
    try:
        value = float(os.environ.get("LNCRAWL_LOCK_TIMEOUT", ""))
    except ValueError:
        return DEFAULT_USE_LOCK_TIMEOUT
    return value if value > 0 else DEFAULT_USE_LOCK_TIMEOUT


USE_LOCK_TIMEOUT = _lock_timeout()

_registry_lock = threading.RLock()
_use_lock = threading.RLock()
_browser: Browser | None = None


def _live_browser(**kwargs: Any) -> Browser:
    """The process's browser, created once; call with ``_registry_lock`` held."""
    global _browser
    if _browser is not None and not _browser.active:
        # Closed underneath us (an explicit close, or the crawler that owned it left):
        # a new one is a new browser, not a second live one.
        _browser = None
    if _browser is None:
        _browser = Browser(**kwargs)
        logger.debug("Launched the process-wide browser")
    return _browser


def acquire_browser(lock_timeout: float | None = None, **kwargs: Any) -> Browser:
    """The shared browser, held by the caller until ``release_browser``.

    Waits at most ``lock_timeout`` seconds (``USE_LOCK_TIMEOUT`` by default) for the page to be
    free, then raises ``LNException``: a job that cannot get the browser in time has to fail
    and free its host, not wait on a holder that may never release.
    """
    limit = USE_LOCK_TIMEOUT if lock_timeout is None else lock_timeout
    if not _use_lock.acquire(timeout=limit):
        raise BrowserLockTimeout(
            f"The shared browser is still in use after {limit:g}s: "
            "the crawler holding it never released it"
        )
    try:
        with _registry_lock:
            return _live_browser(**kwargs)
    except BaseException:
        _use_lock.release()
        raise


def release_browser(close: bool = False) -> None:
    """Relinquish the shared browser; ``close`` also closes and forgets it."""
    global _browser
    try:
        if close:
            with _registry_lock:
                browser, _browser = _browser, None
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    logger.debug("Error closing the shared browser", exc_info=True)
    finally:
        try:
            _use_lock.release()
        except RuntimeError:
            # Released already (the exit path forgot the browser without taking the lock).
            pass


@contextmanager
def use_browser(lock_timeout: float | None = None, **kwargs: Any) -> Generator[Browser]:
    """Borrow the shared browser for one short use; leave it running for the next one."""
    browser = acquire_browser(lock_timeout=lock_timeout, **kwargs)
    try:
        yield browser
    finally:
        release_browser(close=False)


def close_shared_browser() -> None:
    """Close and forget the process-wide browser (the ``os._exit(0)`` path uses this).

    Deliberately does not take ``_use_lock``: the process is on its way out, and waiting
    on a crawler that will never release would hang the exit.
    """
    global _browser
    with _registry_lock:
        browser, _browser = _browser, None
    if browser is not None:
        try:
            browser.close()
        except Exception:
            logger.debug("Error closing the shared browser", exc_info=True)


def has_browser() -> bool:
    return _browser is not None and _browser.active


def reset_for_tests() -> None:
    """Forget the shared browser without closing it (tests inject a fake)."""
    global _browser
    with _registry_lock:
        _browser = None


__all__ = [
    "acquire_browser",
    "close_shared_browser",
    "has_browser",
    "release_browser",
    "reset_for_tests",
    "use_browser",
]
