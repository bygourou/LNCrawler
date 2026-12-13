"""Passive JS-challenge bootstrap for curl_cffi sources.

Some hosts (the "hcdn" wall: ``server: hcdn``, ``/hcdn-cgi/jschallenge``,
"Checking your browser before accessing") answer curl_cffi with a 403
interstitial now and then, while a real browser passes it on its own after a
few seconds, with no click or captcha. Once a browser from the same IP passed,
plain requests work again for a while.

``PassiveChallengeMixin`` (put it first in the bases) catches such a 403,
loads the URL once in headless Chromium (Playwright, ``lncrawl.core.browser``),
waits passively until the interstitial is gone, copies the browser cookies
into the curl_cffi session and retries the request once. Interactive
challenges (Turnstile, captchas) are never solved: if the page is still the
interstitial after ``challenge_wait`` seconds, the original error is raised.
At most one browser bootstrap runs per host every ``challenge_cooldown``
seconds; other threads wait for it.
"""

import logging
import re
import threading
import time
from collections.abc import Callable, MutableMapping, Sequence
from io import BytesIO
from typing import Any
from urllib.parse import urlparse

from PIL import Image

from lncrawl.core.scraper import Scraper
from lncrawl.templates.browser import shared

logger = logging.getLogger(__name__)

_CHALLENGE_RE = re.compile(
    r"Checking your browser before accessing|hcdn-cgi/jschallenge|Just a moment\.\.\.",
    re.IGNORECASE,
)
_locks: dict[str, threading.Lock] = {}
_last_pass: dict[str, float] = {}
_guard = threading.Lock()


def is_challenge_response(response: Any) -> bool:
    if response is None or getattr(response, "status_code", 0) not in (403, 503):
        return False
    server = (response.headers.get("server") or "").lower()
    try:
        text = response.text[:6000]
    except Exception:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
        text = ""
    return "hcdn" in server or bool(_CHALLENGE_RE.search(text))


class PassiveChallengeMixin(Scraper):
    challenge_wait: int = 30
    challenge_cooldown: int = 120

    def _pass_challenge(self, url: str) -> bool:
        host = urlparse(url).hostname or ""
        with _guard:
            lock = _locks.setdefault(host, threading.Lock())
        with lock:
            if time.time() - _last_pass.get(host, 0) < self.challenge_cooldown:
                return True  # another thread just did it
            logger.info("Passing the JS challenge of %s in a headless browser", host)
            # The process-wide browser: a challenge bootstrap and a browser fallback in
            # the same process share one Chromium instead of launching a second.
            with shared.use_browser(headless=True, timeout=60) as browser:
                browser.visit(url)
                deadline = time.time() + self.challenge_wait
                passed = False
                while time.time() < deadline:
                    time.sleep(2)
                    if not _CHALLENGE_RE.search(browser.html()[:6000]):
                        passed = True
                        break
                if not passed:
                    return False
                assert browser._context is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
                cookies = browser._call(browser._context.cookies())
                for c in cookies:
                    try:
                        self.scraper.cookies.set(
                            c["name"],
                            c["value"],
                            domain=c["domain"],
                            path=c.get("path") or "/",
                        )
                    except Exception:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
                        self.scraper.cookies.set(c["name"], c["value"])
                _last_pass[host] = time.time()
                return True

    def _with_challenge(
        self,
        call: Callable[..., Any],
        url: str | Sequence[str] | None,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        try:
            return call(url, *args, **kwargs)
        except Exception as e:
            if not is_challenge_response(getattr(e, "response", None)):
                raise
            url_str = str(url[0]) if isinstance(url, (list, tuple)) else str(url or "")
            try:
                ok = self._pass_challenge(url_str)
            except Exception as be:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
                logger.debug("Browser bootstrap failed: %s", be)
                ok = False
            if not ok:
                raise
            return call(url, *args, **kwargs)

    def get_response(
        self,
        url: str | Sequence[str] | None,
        timeout: float | tuple[float, float] | None = None,
        **kwargs: Any,
    ) -> Any:
        return self._with_challenge(
            super().get_response, url, timeout=timeout, **kwargs
        )

    def post_response(
        self,
        url: str | Sequence[str] | None,
        data: MutableMapping[str, Any] | None = None,
        max_retries: int | None = 0,
        **kwargs: Any,
    ) -> Any:
        return self._with_challenge(
            super().post_response, url, data=data, max_retries=max_retries, **kwargs
        )

    def download_image(
        self, url: str, headers: MutableMapping[str, Any] | None = None, **kwargs: Any
    ) -> Image.Image:
        # The base download_image sends Origin/Referer=None, which the hcdn wall
        # answers with 403 even after the browser pass; fetch covers through
        # get_response (challenge-aware) and decode them here instead.
        if url.startswith("data:"):
            return super().download_image(url, headers=headers, **kwargs)
        from PIL import Image

        response = self.get_response(url, **kwargs)
        return Image.open(BytesIO(response.content))
