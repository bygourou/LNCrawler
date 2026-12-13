"""One Playwright browser per process, shared by both browser templates."""

import threading
import time
from typing import Any, cast
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from lncrawler_api.models import Job
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from typing import ClassVar, Never

from lncrawl.core.exeptions import (
    FallbackToBrowser,
    JobDeadlineExceeded,
    LNException,
)
from lncrawl.core.scraper import Scraper
from lncrawl.models import Chapter
from lncrawl.templates.browser import shared
from lncrawl.templates.browser.basic import BasicBrowserTemplate
from lncrawl.templates.browser.shared import BrowserLockTimeout


class ExampleTemplate(BasicBrowserTemplate):
    """A browser template with nothing of its own to fetch."""

    base_url = "https://example.test"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # `check_deadline` reads this, so the real check runs and only its verdict is faked.
        self.expired = False

    def deadline_exceeded(self) -> bool:
        return self.expired

    def read_novel_info_in_browser(self) -> None:
        pass

    def download_chapter_body_in_soup(self, chapter: Chapter) -> Never:
        raise FallbackToBrowser()

    def download_chapter_body_in_browser(self, chapter: Chapter) -> str:
        return "a body"


class FakeContext:
    def cookies(self) -> list[dict[str, str]]:
        return [
            {"name": "clearance", "value": "1", "domain": "example.test", "path": "/"}
        ]

    def close(self) -> None:
        pass


class FakeBrowser:
    """Records construction/close; enough of Browser for the templates to call it."""

    instances: ClassVar[list[FakeBrowser]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs: dict[str, Any] = kwargs
        self.active = True
        self.closed = False
        self.visited: list[str] = []
        self.current_url = ""
        self._context = FakeContext()
        FakeBrowser.instances.append(self)

    def visit(self, url: str, wait_until: str = "domcontentloaded") -> FakeBrowser:
        self.visited.append(url)
        return self

    def _restore_cookies(self) -> None:
        pass

    def html(self) -> str:
        return "<html><body>a novel</body></html>"

    @property
    def soup(self) -> str:
        return self.html()

    def _call(self, value: Any, timeout: Any = None) -> Any:
        return value

    def close(self) -> None:
        self.closed = True
        self.active = False


class SharedBrowserTests(SimpleTestCase):
    def setUp(self) -> None:
        FakeBrowser.instances = []
        shared.reset_for_tests()
        patcher = mock.patch.object(shared, "Browser", FakeBrowser)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shared.reset_for_tests)

    def _acquire_from_another_thread(self, lock_timeout: float = 0.5) -> dict[str, Any]:
        """Acquire and release the shared browser from a second thread.

        The use lock is an RLock, so the acquiring thread has to be a different one: the
        same thread would be let in again on a lock it never released.
        """
        outcome: dict[str, Any] = {}
        entered = threading.Event()

        def borrow() -> None:
            try:
                shared.acquire_browser(lock_timeout=lock_timeout)
            except BaseException as error:  # noqa: BLE001 - the test reports it
                outcome["error"] = error
            else:
                outcome["ok"] = True
                shared.release_browser(close=False)
            finally:
                entered.set()

        thread = threading.Thread(target=borrow, daemon=True)
        thread.start()
        thread.join(10)
        self.assertTrue(
            entered.is_set(), "the shared browser is still held by another thread"
        )
        return outcome

    def test_two_acquisitions_launch_one_browser(self) -> None:
        first = cast(FakeBrowser, shared.acquire_browser(headless=True))
        second = shared.acquire_browser(headless=False, timeout=5)
        self.assertIs(first, second)
        self.assertEqual(len(FakeBrowser.instances), 1)
        # The first acquirer's options win: replacing it would launch a second Chromium.
        self.assertEqual(first.kwargs, {"headless": True})
        shared.release_browser()
        shared.release_browser()

    def test_a_released_browser_keeps_running_for_the_next_user(self) -> None:
        first = cast(FakeBrowser, shared.acquire_browser(headless=True))
        shared.release_browser(close=False)
        with shared.use_browser(timeout=60) as second:
            self.assertIs(first, second)
        self.assertFalse(first.closed)
        self.assertEqual(len(FakeBrowser.instances), 1)

    def test_close_releases_and_the_next_user_gets_a_new_browser(self) -> None:
        first = cast(FakeBrowser, shared.acquire_browser())
        shared.release_browser(close=True)
        self.assertTrue(first.closed)
        second = shared.acquire_browser()
        self.assertIsNot(first, second)
        self.assertEqual(len(FakeBrowser.instances), 2)
        shared.release_browser(close=True)

    def test_close_shared_browser_for_the_exit_path(self) -> None:
        browser = cast(FakeBrowser, shared.acquire_browser())
        shared.close_shared_browser()
        self.assertTrue(browser.closed)
        self.assertFalse(shared.has_browser())

    def test_a_basic_template_initializes_the_browser_once(self) -> None:
        crawler = ExampleTemplate(workers=1)
        self.addCleanup(crawler.close)
        crawler.init_browser()
        first = cast(FakeBrowser, crawler.browser)
        crawler.init_browser()  # a second build must not launch a second browser
        self.assertIs(crawler.browser, first)
        self.assertEqual(len(FakeBrowser.instances), 1)
        crawler.close_browser()
        self.assertTrue(first.closed)
        self.assertFalse(shared.has_browser())

    def test_a_second_build_does_not_take_the_use_lock_twice(self) -> None:
        # `init_browser` is reentrant on its own thread, so a second build that skipped the
        # `using_browser` early return would take the lock again; the single `close_browser`
        # below would then leave it held and the next crawler in this process would wait.
        crawler = ExampleTemplate(workers=1)
        self.addCleanup(crawler.close)
        crawler.init_browser()
        crawler.init_browser()
        crawler.close_browser()
        outcome = self._acquire_from_another_thread()
        self.assertNotIn("error", outcome, outcome.get("error"))
        self.assertTrue(outcome.get("ok"))

    def test_a_raise_in_the_browser_branch_frees_the_browser(self) -> None:
        # The browser branch of `download_chapter_body` is what wedged the process before:
        # a raise between taking the use lock and `close_browser` left it held for good, so
        # every later job on this host waited forever.
        crawler = ExampleTemplate(workers=1)
        self.addCleanup(crawler.close)

        def broken(chapter: Chapter) -> Never:
            raise ValueError("the source cannot parse this page")

        crawler.download_chapter_body_in_browser = broken  # type: ignore[method-assign]  # instance stand-in for the method under test
        with self.assertRaises(ValueError):
            crawler.download_chapter_body(Chapter(1, url="https://example.test/1"))
        self.assertFalse(shared.has_browser())
        outcome = self._acquire_from_another_thread()
        self.assertNotIn("error", outcome, outcome.get("error"))
        self.assertTrue(outcome.get("ok"))

    def test_a_wedged_holder_fails_the_next_taker_instead_of_hanging(self) -> None:
        holding = threading.Event()
        release = threading.Event()

        def wedge() -> None:
            # A holder that took the lock and never released it, as a raise used to do.
            shared._use_lock.acquire()
            holding.set()
            release.wait(30)
            shared._use_lock.release()

        thread = threading.Thread(target=wedge, daemon=True)
        thread.start()
        self.addCleanup(release.set)
        self.assertTrue(holding.wait(10))

        started = time.monotonic()
        with (
            mock.patch.object(shared, "USE_LOCK_TIMEOUT", 0.05),
            self.assertRaises(LNException) as raised,
        ):
            shared.acquire_browser()
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("still in use", str(raised.exception))
        # Nothing was launched behind the wedged holder's back.
        self.assertEqual(FakeBrowser.instances, [])

    def test_a_wedged_holder_fails_the_crawl_instead_of_retrying_every_chapter(
        self,
    ) -> None:
        # The fallback loop swallows per-chapter errors to report them and move on. A page
        # whose holder wedged must not be swallowed: the loop would wait out the bound once
        # per remaining chapter and the job would never free its host.
        holding = threading.Event()
        release = threading.Event()

        def wedge() -> None:
            shared._use_lock.acquire()
            holding.set()
            release.wait(30)
            shared._use_lock.release()

        thread = threading.Thread(target=wedge, daemon=True)
        thread.start()
        self.addCleanup(release.set)
        self.assertTrue(holding.wait(10))

        crawler = ExampleTemplate(workers=1)
        self.addCleanup(crawler.close)
        first, second = (
            Chapter(1, url="https://example.test/1"),
            Chapter(2, url="https://example.test/2"),
        )
        soup_body = mock.Mock(side_effect=FallbackToBrowser())
        crawler.download_chapter_body_in_soup = soup_body  # type: ignore[method-assign]  # instance stand-in for the method under test
        browser_body = mock.Mock(side_effect=ValueError("browser"))
        crawler.download_chapter_body_in_browser = browser_body  # type: ignore[method-assign]  # instance stand-in for the method under test

        started = time.monotonic()
        with (
            mock.patch.object(shared, "USE_LOCK_TIMEOUT", 0.05),
            self.assertRaises(BrowserLockTimeout),
        ):
            list(crawler.download_chapters([first, second]))
        # One bound, not one per chapter.
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(browser_body.call_count, 0)

    def test_a_second_crawler_does_not_inherit_the_first_browser_wrapper(self) -> None:
        # A shared browser can outlive the crawler that bound its `visit` (the challenge
        # mixin leaves it running; a leak can too). The next crawler must rebind the class
        # method, or it drives its pages through the previous crawl, deadline and all.
        first = ExampleTemplate(workers=1)
        self.addCleanup(first.close)
        first.init_browser()
        browser = cast(FakeBrowser, first.browser)
        shared.release_browser(close=False)  # the page stays up for the next crawler
        first.expired = True  # the first crawl is over its deadline

        second = ExampleTemplate(workers=1)
        self.addCleanup(second.close)
        second.init_browser()
        self.assertIs(second.browser, browser)
        second.visit("https://example.test/page")
        self.assertEqual(browser.visited[-1], "https://example.test/page")

    def test_a_page_visit_past_the_deadline_stops_the_crawl(self) -> None:
        crawler = ExampleTemplate(workers=1)
        self.addCleanup(crawler.close)
        crawler.init_browser()
        crawler.expired = True
        with self.assertRaises(JobDeadlineExceeded):
            crawler.visit("https://example.test/page")
        self.assertEqual(cast(FakeBrowser, crawler.browser).visited, [])

    def test_the_challenge_mixin_uses_the_shared_browser(self) -> None:
        from lncrawl.templates.browser import challenge

        class Mixed(challenge.PassiveChallengeMixin, Scraper):
            pass

        crawler = Mixed("https://example.test/")
        self.addCleanup(crawler.close)
        with mock.patch("lncrawl.templates.browser.challenge.time.sleep"):
            self.assertTrue(crawler._pass_challenge("https://example.test/novel"))
        self.assertEqual(len(FakeBrowser.instances), 1)
        # Left running for the next borrower, not closed: the next user shares it.
        self.assertTrue(shared.has_browser())
        with shared.use_browser() as browser:
            self.assertIs(browser, FakeBrowser.instances[0])

    def test_the_plain_scraper_never_launches_one(self) -> None:
        scraper = Scraper("https://example.test/")
        self.addCleanup(scraper.close)
        self.assertFalse(shared.has_browser())


class RunCrawlerJobExitTests(TestCase):
    """The search exit path closes the browser before `os._exit(0)`, which skips finally."""

    def setUp(self) -> None:
        ensure_crawler_on_path()
        shared.reset_for_tests()
        self.addCleanup(shared.reset_for_tests)
        self.order: list[Any] = []

        def _close() -> None:
            self.order.append("close")

        def _exit(code: int) -> Never:
            self.order.append(("exit", code))
            raise SystemExit(code)

        self.patches = [
            mock.patch(
                "lncrawler_api.services.job_lease.current_attempt",
                return_value=None,
            ),
            mock.patch(
                "lncrawler_api.services.downloader_service.DownloaderService.run_job"
            ),
            mock.patch(
                "lncrawl.templates.browser.shared.close_shared_browser",
                side_effect=_close,
            ),
            mock.patch("os._exit", side_effect=_exit),
            # The real ones would tear down the test runner's logging and connection.
            mock.patch("logging.shutdown"),
            mock.patch("django.db.connections.close_all"),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_search_job_closes_the_browser_before_exiting(self) -> None:
        job = Job.objects.create(job_type=Job.JOB_TYPE_SEARCH, query="q")
        with self.assertRaises(SystemExit):
            call_command("run_crawler_job", str(job.pk), Job.JOB_TYPE_SEARCH, "")
        self.assertEqual(self.order, ["close", ("exit", 0)])

    def test_a_download_job_records_health_and_returns(self) -> None:
        job = Job.objects.create(job_type=Job.JOB_TYPE_DOWNLOAD, query="q")
        with mock.patch(
            "lncrawler_api.services.source_health.finish_download_job"
        ) as finish:
            call_command(
                "run_crawler_job",
                str(job.pk),
                Job.JOB_TYPE_DOWNLOAD,
                "https://x.example/a",
            )
        finish.assert_called_once_with(str(job.pk), None)
        self.assertEqual(self.order, ["close"])  # no os._exit for a download job
