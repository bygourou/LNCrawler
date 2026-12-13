"""abysswhispers.in — English translations, WordPress (Lightnovel theme).

Novels at /novels/<slug>/ with the chapter list in .eplister (newest first) and
bodies in .entry-content. Some chapters are members-only: an anonymous GET is
redirected to /login/, so they are raised as LockedChapter and skipped. Other
locked rows only carry the site's own "Restricted content" label, with no lock
icon and an empty body; they are dropped from the list, and a body that reads
"Restricted content" is treated as locked too.

Synopses are returned as plain text, one paragraph per line.
"""

import logging
import re
from collections.abc import Generator
from typing import ClassVar
from urllib.parse import urlencode

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter
from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

_RESTRICTED = "restricted content"
_EXTRA_RE = re.compile(r"^ch\.?\s*extra\b", re.IGNORECASE)


class AbyssWhispersCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://abysswhispers.in/"]
    language = "en"
    browse_path = "novels/"

    def _search_url(self, query: str) -> str:
        return f"{self.home_url}novels/?{urlencode({'s': query})}"

    def parse_summary(self, soup: BeautifulSoup) -> str:
        html = super().parse_summary(soup)
        root = self.make_soup(html or "")
        paragraphs = [p.get_text(" ", strip=True) for p in root.find_all("p")]
        if not paragraphs:
            paragraphs = [root.get_text(" ", strip=True)]
        return "\n".join(p for p in paragraphs if p)

    def select_chapter_tags(self, parent: Tag) -> Generator[Tag]:
        skipped = 0
        for link in super().select_chapter_tags(parent):
            row = link.find_parent("li")
            num = row.select_one(".epl-num") if row is not None else None
            if num is not None and _EXTRA_RE.match(num.get_text(" ", strip=True)):
                continue
            if row is not None and _RESTRICTED in row.get_text(" ", strip=True).lower():
                skipped += 1
                continue
            yield link
        if skipped:
            logger.info(
                "Skipped %d restricted chapter(s) of %s", skipped, self.novel_url
            )

    def download_chapter_body_in_soup(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if self._is_login_wall(soup):
            raise LockedChapter(f"login required: {chapter.url}")
        body = self.parse_chapter_body(self.select_chapter_body(soup))
        text = " ".join(self.make_soup(body or "").get_text(" ", strip=True).split())
        if not text or text.lower() == _RESTRICTED:
            raise LockedChapter(f"restricted content: {chapter.url}")
        return body

    @staticmethod
    def _is_login_wall(soup: BeautifulSoup) -> bool:
        return (soup.title.get_text() if soup.title else "").startswith("Login")
