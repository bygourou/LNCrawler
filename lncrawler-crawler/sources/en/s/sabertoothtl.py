"""Sabertooth Translations (sabertoothtl.com) — English web novels.

Stock Fictioneer site: stories at ``/story/<slug>/``. The catalog is the WP
REST ``fcn_story`` collection (one request, every published story; the home
page cards miss some). If that REST call is challenged, browse reads the
home-page cards instead. Search reads the search-result cards.
The host sometimes answers 403 "Checking your browser" (server: hcdn); the
PassiveChallengeMixin passes it in a headless browser, no clicks.

Chapter rows: 696 of 725 rows are free. The other 29 are premium (coin price
in ``span.premium-badge``, marked ``_future``, not published); they are skipped
and counted, never fetched.

The header name links to the WordPress account (``/author/<slug>/``) and the
blurb has no author line, so no real author is shown: ``novel_author`` stays
empty.
"""

import logging
from typing import ClassVar

from bs4 import BeautifulSoup

from lncrawl.models import SearchResult
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)


class SabertoothTLCrawler(PassiveChallengeMixin, FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://sabertoothtl.com/"]
    language = "en"
    rest_story_catalog = True
    # card fallback reads the home page (see module docstring)
    stories_path = ""

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        try:
            return self._browse_rest_catalog(offset, limit)
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning(
                "REST story list unavailable (%s); reading the home-page cards", e
            )
        self.rest_story_catalog = False
        try:
            return super().browse_novels(offset, limit)
        finally:
            self.rest_story_catalog = True

    def read_novel_info(self) -> None:
        super().read_novel_info()
        self.novel_author = ""

    def parse_chapter_groups(self, soup: BeautifulSoup) -> None:
        premium = len(soup.select("li.chapter-group__list-item .premium-badge"))
        if premium:
            logger.info(
                "Skipped %d premium chapter(s) (not published) of %s",
                premium,
                self.novel_url,
            )
        super().parse_chapter_groups(soup)
