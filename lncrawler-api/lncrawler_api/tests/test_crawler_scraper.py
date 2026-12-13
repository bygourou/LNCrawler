"""The crawler's default Origin/Referer header values must stay Latin-1 safe."""

from collections.abc import Iterable
from typing import Any, cast
from unittest import mock

from curl_cffi.requests.exceptions import HTTPError
from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core import taskman
from lncrawl.core.scraper import Scraper, _header_url


class HeaderUrlTests(SimpleTestCase):
    def test_ascii_url_is_unchanged(self) -> None:
        url = "https://example.com/novel/a%20b?x=1&y=%C3%A9#top"
        self.assertEqual(_header_url(url), url)

    def test_non_ascii_path_is_percent_encoded(self) -> None:
        self.assertEqual(
            _header_url("https://example.com/novel/é"),
            "https://example.com/novel/%C3%A9",
        )

    def test_existing_percent_escapes_are_kept(self) -> None:
        self.assertEqual(
            _header_url("https://example.com/é%20x"),
            "https://example.com/%C3%A9%20x",
        )

    def test_idn_host_becomes_punycode(self) -> None:
        self.assertEqual(
            _header_url("https://bücher.de/x"),
            "https://xn--bcher-kva.de/x",
        )

    def test_port_is_preserved_with_idn_host(self) -> None:
        self.assertEqual(
            _header_url("https://bücher.de:8443/x"),
            "https://xn--bcher-kva.de:8443/x",
        )


# --- rate_limited ------------------------------------------------------


class FakeResponse:
    """Enough of a curl_cffi response for `raise_for_status` and the Retry-After wait."""

    def __init__(self, status_code: int, headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self.encoding = "utf8"

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise HTTPError(f"HTTP {self.status_code}", response=self)


class FakeSession:
    """A curl_cffi Session stand-in: answers the given statuses in order, then 200."""

    def __init__(self, statuses: Iterable[int]) -> None:
        self.statuses = list(statuses)
        self.calls = 0
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls += 1
        status = self.statuses.pop(0) if self.statuses else 200
        # A Retry-After of 0 keeps a retried request instant.
        return FakeResponse(status, {"Retry-After": "0"})

    def close(self) -> None:
        pass


class RateLimitedTests(SimpleTestCase):
    """A request that still ends on 429/503 after its retries marks the crawl."""

    def make_scraper(self, *statuses: int) -> Scraper:
        # The rate-limit gate learns from the fake 429/503 answers and spaces the next request
        # to the host; each test starts from a host with no learnt delay.
        taskman.reset_slowdown()
        self.addCleanup(taskman.reset_slowdown)
        scraper = Scraper("https://example.test/")
        self.addCleanup(scraper.close)
        scraper.scraper = cast(Any, FakeSession(statuses))
        return scraper

    def fetch(self, scraper: Scraper, **kwargs: Any) -> Any:
        with mock.patch("lncrawl.core.scraper._host_is_public", return_value=True):
            return scraper.get_response("https://example.test/novel", **kwargs)

    def test_a_429_that_ends_the_request_is_recorded(self) -> None:
        scraper = self.make_scraper(429)
        with self.assertRaises(HTTPError):
            self.fetch(scraper, max_retries=0)
        self.assertTrue(scraper.rate_limited)

    def test_a_503_that_ends_the_request_is_recorded(self) -> None:
        scraper = self.make_scraper(503, 503)
        with self.assertRaises(HTTPError):
            self.fetch(scraper, max_retries=1)  # one retry, both 503
        self.assertTrue(scraper.rate_limited)
        self.assertEqual(cast(FakeSession, scraper.scraper).calls, 2)

    def test_a_429_the_retry_then_gets_past_is_not_recorded(self) -> None:
        scraper = self.make_scraper(429, 200)
        self.fetch(scraper, max_retries=1)
        self.assertFalse(scraper.rate_limited)

    def test_another_error_is_not_a_rate_limit(self) -> None:
        for status in (404, 403, 500):
            with self.subTest(status=status):
                scraper = self.make_scraper(status)
                with self.assertRaises(HTTPError):
                    self.fetch(scraper, max_retries=0)
                self.assertFalse(scraper.rate_limited)

    def test_the_flag_is_per_crawl_not_global(self) -> None:
        first = self.make_scraper(429)
        with self.assertRaises(HTTPError):
            self.fetch(first, max_retries=0)
        self.assertTrue(first.rate_limited)
        self.assertFalse(self.make_scraper().rate_limited)

    def test_a_429_teaches_the_host_gate_a_delay(self) -> None:
        # The gate the request went through: the next request to this host waits.
        scraper = self.make_scraper(429, 200)
        self.fetch(scraper, max_retries=1)
        self.assertEqual(taskman._SLOWDOWN.interval("example.test"), 1)
        # Ten clean answers halve it back down to nothing.
        for _ in range(10):
            taskman._SLOWDOWN.record("example.test", 200)
        self.assertEqual(taskman._SLOWDOWN.interval("example.test"), 0)
