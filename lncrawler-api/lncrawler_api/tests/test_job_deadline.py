"""`Crawler.job_deadline`: past it the crawl stops and the job fails."""

from unittest import mock

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from typing import Any, ClassVar, Never, cast

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import (
    FallbackToBrowser,
    JobDeadlineExceeded,
)
from lncrawl.core.scraper import Scraper
from lncrawl.models import Chapter
from lncrawl.templates.browser import shared
from lncrawl.templates.browser.basic import BasicBrowserTemplate


class SleepyCrawler(Crawler):
    """A crawler whose chapter bodies always succeed: nothing but the deadline can fail."""

    base_url = "https://example.test"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.body_calls = 0

    def read_novel_info(self) -> None:
        pass

    def download_chapter_body(self, chapter: Chapter) -> str:
        self.body_calls += 1
        return "a body"


class CountingSession:
    """A curl_cffi session that fails the test if the deadline let a request through."""

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}
        self.calls = 0

    def get(self, url: str, **kwargs: Any) -> Never:
        self.calls += 1
        raise AssertionError("the request should have been refused by the deadline")

    def close(self) -> None:
        pass


class JobDeadlineTests(SimpleTestCase):
    def tearDown(self) -> None:
        from lncrawl.core import taskman

        taskman.reset_slowdown()

    def test_a_crawler_is_fresh_by_default(self) -> None:
        crawler = SleepyCrawler()
        self.addCleanup(crawler.close)
        self.assertEqual(crawler.job_deadline, 21600)
        self.assertFalse(crawler.deadline_exceeded())

    def test_the_deadline_fires_between_chapters(self) -> None:
        # The deadline has to come from `Crawler.check_deadline` itself: the bodies below
        # all succeed, so a crawl that only fails because a body raised would not be a test
        # of the per-chapter check at all.
        crawler = SleepyCrawler(workers=1)
        self.addCleanup(crawler.close)
        crawler.job_deadline = 30
        crawler.started_at -= 31
        self.assertTrue(crawler.deadline_exceeded())
        chapters = [
            Chapter(1, url="https://example.test/1"),
            Chapter(2, url="https://example.test/2"),
        ]
        collected = []
        with self.assertRaises(JobDeadlineExceeded):
            collected = list(crawler.download_chapters(chapters))
        # Every chapter body succeeded; the collection is cut short by the deadline itself.
        self.assertEqual(collected, [])

    def test_the_deadline_fires_before_a_request(self) -> None:
        crawler = SleepyCrawler(workers=1)
        self.addCleanup(crawler.close)
        crawler.job_deadline = 30
        crawler.started_at -= 31
        session = CountingSession()
        crawler.scraper = cast(Any, session)
        with (
            mock.patch("lncrawl.core.scraper._host_is_public", return_value=True),
            self.assertRaises(JobDeadlineExceeded),
        ):
            crawler.get_response("https://example.test/novel", max_retries=0)
        self.assertEqual(session.calls, 0)

    def test_a_request_within_the_deadline_is_made(self) -> None:
        crawler = SleepyCrawler(workers=1)
        self.addCleanup(crawler.close)
        crawler.job_deadline = 30
        session = CountingSession()
        crawler.scraper = cast(Any, session)
        with (
            mock.patch("lncrawl.core.scraper._host_is_public", return_value=True),
            self.assertRaises(AssertionError),
        ):
            crawler.get_response("https://example.test/novel", max_retries=0)
        self.assertEqual(session.calls, 1)

    def test_zero_disables_the_deadline(self) -> None:
        crawler = SleepyCrawler(workers=1)
        self.addCleanup(crawler.close)
        crawler.job_deadline = 0
        crawler.started_at -= 10**6
        self.assertFalse(crawler.deadline_exceeded())

    def test_the_plain_scraper_has_no_deadline(self) -> None:
        scraper = Scraper("https://example.test/")
        self.addCleanup(scraper.close)
        self.assertFalse(hasattr(scraper, "job_deadline"))
        scraper._check_job_deadline()  # no crawler attributes, no exception

    def test_the_job_process_reads_it_as_a_site_failure(self) -> None:
        # `_run_download_process` fails the job on an expected crawler error, and a deadline
        # is one: no retry, no issue report, the job ends `failed`.
        from lncrawler_api.services.downloader_helpers import _is_expected_crawler_error

        self.assertTrue(_is_expected_crawler_error(JobDeadlineExceeded("late")))

    def test_a_deadline_error_is_not_a_rate_limit(self) -> None:
        crawler = SleepyCrawler(workers=1)
        self.addCleanup(crawler.close)
        crawler.job_deadline = 30
        crawler.started_at -= 31
        with (
            mock.patch("lncrawl.core.scraper._host_is_public", return_value=True),
            self.assertRaises(JobDeadlineExceeded),
        ):
            crawler.get_response("https://example.test/novel", max_retries=0)
        self.assertFalse(crawler.rate_limited)


class FakePage:
    """Enough of `Browser` to run a browser phase: a page, a class `visit`, a close."""

    instances: ClassVar[list[FakePage]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.active = True
        self.visited: list[str] = []
        self.cookies_snapshot: list[Any] = []
        self.current_url = ""
        FakePage.instances.append(self)

    def visit(self, url: str, wait_until: str = "domcontentloaded") -> FakePage:
        self.visited.append(url)
        return self

    def _restore_cookies(self) -> None:
        pass

    def close(self) -> None:
        self.active = False


class SteppedTemplate(BasicBrowserTemplate):
    """A browser template whose deadline passes when the test says so.

    `deadline_exceeded` is the predicate `Crawler.check_deadline` reads, so overriding it
    keeps the real `check_deadline` and therefore tests the call sites, not the check.
    """

    base_url = "https://example.test"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.expired = False
        self.soup_bodies = 0
        self.browser_bodies = 0

    def deadline_exceeded(self) -> bool:
        return self.expired

    def read_novel_info_in_browser(self) -> None:
        for number in range(1, 4):
            # The deadline passes while the browser accumulates the table of contents.
            self.expired = number > 1
            self.visit(f"https://example.test/page/{number}")

    def download_chapter_body_in_soup(self, chapter: Chapter) -> Never:
        self.soup_bodies += 1
        raise FallbackToBrowser()

    def download_chapter_body_in_browser(self, chapter: Chapter) -> str:
        self.browser_bodies += 1
        return "a body"


class BrowserTemplateDeadlineTests(SimpleTestCase):
    """The browser templates are where a crawl can run with no deadline check at all."""

    def setUp(self) -> None:
        FakePage.instances = []
        shared.reset_for_tests()
        self.addCleanup(shared.reset_for_tests)
        patcher = mock.patch.object(shared, "Browser", FakePage)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_deadline_in_the_soup_phase_fails_instead_of_falling_back(self) -> None:
        class Template(SteppedTemplate):
            pass

        crawler = Template(workers=1)
        self.addCleanup(crawler.close)
        crawler.expired = True

        def soup(chapter: Chapter) -> Never:
            raise JobDeadlineExceeded("past 6 h")

        chapter = Chapter(1, url="https://example.test/1")
        with (
            mock.patch.object(crawler, "download_chapter_body_in_soup", soup),
            self.assertRaises(JobDeadlineExceeded),
        ):
            crawler.download_chapter_body(chapter)
        # No browser phase: a crawl past its deadline must not spend the browser on it.
        self.assertEqual(crawler.browser_bodies, 0)
        self.assertEqual(FakePage.instances, [])

    def test_a_deadline_in_the_soup_toc_fails_instead_of_falling_back(self) -> None:
        crawler = SteppedTemplate(workers=1)
        self.addCleanup(crawler.close)
        crawler.expired = True
        with (
            mock.patch.object(
                crawler,
                "read_novel_info_in_soup",
                mock.Mock(side_effect=JobDeadlineExceeded("past 6 h")),
            ),
            self.assertRaises(JobDeadlineExceeded),
        ):
            crawler.read_novel_info()
        self.assertEqual(FakePage.instances, [])

    def test_a_browser_only_toc_loop_aborts_past_the_deadline(self) -> None:
        crawler = SteppedTemplate(workers=1)
        self.addCleanup(crawler.close)
        with self.assertRaises(JobDeadlineExceeded):
            crawler.read_novel_info()
        # One page was loaded, then the deadline stopped the loop.
        self.assertEqual(FakePage.instances[0].visited, ["https://example.test/page/1"])

    def test_the_soup_chapter_loop_checks_the_deadline(self) -> None:
        crawler = SteppedTemplate(workers=1)
        self.addCleanup(crawler.close)
        crawler.expired = True
        with self.assertRaises(JobDeadlineExceeded):
            list(crawler.download_chapters([Chapter(1, url="https://example.test/1")]))
        self.assertEqual(crawler.soup_bodies, 0)

    def test_the_browser_chapter_loop_checks_the_deadline(self) -> None:
        crawler = SteppedTemplate(workers=1)
        self.addCleanup(crawler.close)

        def soup(chapter: Chapter) -> Never:
            # The native pass fails the only chapter, and the deadline passes right after.
            crawler.expired = True
            raise FallbackToBrowser()

        with (
            mock.patch.object(crawler, "download_chapter_body_in_soup", soup),
            self.assertRaises(JobDeadlineExceeded),
        ):
            list(crawler.download_chapters([Chapter(1, url="https://example.test/1")]))
        # The browser never got the chapter the soup pass already paid for.
        self.assertEqual(crawler.browser_bodies, 0)
