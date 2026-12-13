import hashlib
import logging
from abc import abstractmethod
from collections.abc import Callable, Generator, Iterable
from concurrent.futures import Future
from typing import Any

from lncrawl.core.browser import Browser, By  # noqa: F401  (By re-exported for sources)
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import (
    FallbackToBrowser,
    JobDeadlineExceeded,
    RetryErrorGroup,
    ScraperErrorGroup,
)
from lncrawl.models import Chapter
from lncrawl.models.search_result import SearchResult
from lncrawl.templates.browser import shared
from lncrawl.templates.browser.shared import BrowserLockTimeout

logger = logging.getLogger(__name__)


class BasicBrowserTemplate(Crawler):
    """Attempts to crawl using the native request backend first, then the browser."""

    can_use_browser: bool = True
    headless: bool = True
    _browser: Browser | None = None
    _visit: Callable[..., Any]

    def __init__(
        self,
        headless: bool = True,
        timeout: int | None = 120,
        workers: int | None = None,
        parser: str | None = None,
    ) -> None:
        self.timeout = timeout
        self.headless = headless
        super().__init__(workers=workers, parser=parser)

    @property
    def using_browser(self) -> bool:
        browser = self._browser
        return browser is not None and browser.active

    def __del__(self) -> None:
        try:
            self.close_browser()
        except Exception:  # noqa: BLE001, S110 -- cleanup/teardown is best-effort and must not mask the crawl outcome
            pass
        super().__del__()

    @property
    def browser(self) -> Browser:
        """A Playwright based browser."""
        self.init_browser()
        assert self._browser is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return self._browser

    def init_browser(self) -> None:
        if not self.can_use_browser:
            raise RuntimeError("Browser usage is disabled for this source")
        if self.using_browser:
            return
        # A single shared page cannot be driven by several threads at once.
        self._max_workers = self.workers
        self.init_executor(1)
        # One browser per process: another template in this process gets this instance.
        self._browser = shared.acquire_browser(
            headless=self.headless,
            timeout=self.timeout,
            user_agent=self.user_agent,
            soup_maker=self,
        )
        # The class method, not `self._browser.visit`: a shared browser may still carry the
        # previous crawler's wrapper, and binding that would route this crawl through it.
        self._visit = type(self._browser).visit.__get__(self._browser)
        setattr(self._browser, "visit", self.visit)  # noqa: B010 -- monkeypatch the shared browser instance so its visit routes through this crawler

    def visit(self, url: str) -> None:
        # The page loads are all a browser-only crawl does, so the deadline has to be checked
        # here too: without it a table-of-contents loop in the browser never ends.
        self.check_deadline()
        self._visit(url)
        assert self._browser is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        self._browser._restore_cookies()
        self._harvest_browser_cookies()
        self.last_soup_url = self._browser.current_url or url

    def _harvest_browser_cookies(self) -> None:
        """Copy cookies the browser just earned into the native session.

        A site that serves a JS/Cloudflare challenge to curl_cffi (but loads in
        the browser) drops a clearance cookie during that page load. Once the
        browser has it, the native curl_cffi session can reuse it and fetch the
        remaining chapters itself — the browser is then only paid for one page.
        """
        browser = getattr(self, "_browser", None)
        if browser is None:
            return
        for cookie in getattr(browser, "cookies_snapshot", []) or []:
            name = cookie.get("name")
            value = cookie.get("value")
            if not name or value is None:
                continue
            try:
                self.scraper.cookies.set(
                    name,
                    value,
                    domain=cookie.get("domain"),
                    path=cookie.get("path") or "/",
                )
            except Exception:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
                try:
                    self.scraper.cookies.set(name, value)
                except Exception:
                    logger.debug("Failed to harvest cookie %s", name, exc_info=True)

    def close_browser(self) -> None:
        browser = getattr(self, "_browser", None)
        if browser is None:
            return
        # Closes only if this crawler holds it; a shared instance is the process's own.
        shared.release_browser(close=True)
        self._browser = None
        self.init_executor(getattr(self, "_max_workers", None))

    # -- entrypoints --------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        try:
            return list(self.search_novel_in_soup(query))
        except JobDeadlineExceeded:
            # The deadline outranks the browser fallback: a crawl past it fails.
            raise
        except ScraperErrorGroup as e:
            logger.debug("Failed search novel in soup: %s", e)
            self.init_browser()
            return list(self.search_novel_in_browser(query))
        finally:
            self.close_browser()

    def read_novel_info(self) -> None:
        try:
            self.read_novel_info_in_soup()
        except JobDeadlineExceeded:
            # The deadline outranks the browser fallback: a crawl past it fails.
            raise
        except ScraperErrorGroup as e:
            logger.debug("Failed read_novel_info in soup: %s", e)
            self.init_browser()
            self.volumes.clear()
            self.chapters.clear()
            self.read_novel_info_in_browser()
        finally:
            self.close_browser()

    def download_chapters(
        self,
        chapters: list[Chapter],
    ) -> Generator[Chapter]:
        # Native backend first: it can batch chapters in parallel, but keep the
        # number of in-flight futures bounded so large novels do not pin every
        # completed body in memory.
        from collections import deque

        window = max(self.workers, 1) * 2
        queue: deque[tuple[Chapter, Future[str]]] = deque()
        # Exceptions from the native batch pass, keyed by id(chapter), so the
        # fallback loop can tell backend failures from other errors.
        native_errors: dict[int, BaseException] = {}

        def _collect(chapter: Chapter, future: Future[str]) -> Chapter:
            result: str | None = None
            try:
                result = future.result()
            except JobDeadlineExceeded:
                # The job deadline outranks this chapter: the job must fail.
                raise
            except Exception as e:
                if isinstance(e, KeyboardInterrupt):
                    raise
                native_errors[id(chapter)] = e
                logger.warning("%s: %s", type(e).__name__, e)
            chapter.body = result or ""
            chapter.images = {}
            if result:
                self.extract_chapter_images(chapter)
            chapter.success = bool(result)
            return chapter

        for chapter in chapters:
            self.check_deadline()
            queue.append(
                (
                    chapter,
                    self.executor.submit(self.download_chapter_body_in_soup, chapter),
                )
            )
            if len(queue) >= window:
                yield _collect(*queue.popleft())
        while queue:
            yield _collect(*queue.popleft())

        # Fall back to the browser for the chapters the native backend missed.
        remaining = [ch for ch in chapters if not ch.get("success")]
        try:
            for chapter in remaining:
                self.check_deadline()
                chapter.body = ""
                chapter.images = {}
                try:
                    err = native_errors.get(id(chapter))
                    if err is not None and not isinstance(err, ScraperErrorGroup):
                        # Not a backend failure the browser can fix (for example a
                        # parser bug). Handle it the same way as before.
                        raise err
                    # The batch pass already tried the native backend for this
                    # chapter, so go straight to the browser.
                    self.init_browser()
                    chapter.body = self.download_chapter_body_in_browser(chapter)
                    self.extract_chapter_images(chapter)
                    chapter.success = True
                except JobDeadlineExceeded, BrowserLockTimeout:
                    # Both outrank the per-chapter report: a crawl past its deadline
                    # fails, and a page whose holder wedged must fail this job too — one
                    # swallowed here would sit out the bound again for every later chapter.
                    raise
                except Exception as e:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
                    # Expected transport/5xx failures are noise for the issue
                    # reporter; only unexpected errors are worth reporting.
                    if isinstance(e, RetryErrorGroup):
                        logger.warning("Failed to get chapter body: %s", e)
                    else:
                        # One report per source and exception type, not per chapter.
                        logger.error(
                            "Failed to get chapter body from %s (%s): %s",
                            self.source_name,
                            chapter.url,
                            e,
                            extra={
                                "github_fingerprint": hashlib.sha1(  # noqa: S324 -- non-cryptographic hash used only for file names/fingerprints
                                    f"{self.source_name}:chapter-body:{type(e).__name__}".encode()
                                ).hexdigest()[:12]
                            },
                        )
                    if isinstance(e, KeyboardInterrupt):
                        break
                finally:
                    yield chapter
        finally:
            self.close_browser()

    def download_chapter_body(self, chapter: Chapter) -> str:
        try:
            return self.download_chapter_body_in_soup(chapter)
        except JobDeadlineExceeded:
            # The deadline outranks the browser fallback: a crawl past it fails.
            raise
        except ScraperErrorGroup as e:
            logger.debug("Failed chapter body in soup: %s", e)
            self.init_browser()
            try:
                return self.download_chapter_body_in_browser(chapter)
            finally:
                # The browser phase holds the process-wide page: a raise in here must
                # release it, or every later job on this host waits on a dead holder.
                self.close_browser()

    def close(self) -> None:
        self.close_browser()
        super().close()

    # -- defaults ------------------------------------------------------ #

    def search_novel_in_soup(self, query: str) -> Iterable[SearchResult]:
        raise FallbackToBrowser()

    def search_novel_in_browser(self, query: str) -> Iterable[SearchResult]:
        yield from ()

    def read_novel_info_in_soup(self) -> None:
        raise FallbackToBrowser()

    @abstractmethod
    def read_novel_info_in_browser(self) -> None:
        raise NotImplementedError()

    def download_chapter_body_in_soup(self, chapter: Chapter) -> str:
        raise FallbackToBrowser()

    @abstractmethod
    def download_chapter_body_in_browser(self, chapter: Chapter) -> str:
        raise NotImplementedError()
