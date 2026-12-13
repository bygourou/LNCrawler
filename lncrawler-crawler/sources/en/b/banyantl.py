"""BanyanTL (banyantl.com) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

- Catalog: ``/wp-json/wp/v2/webnovel`` (the whole site fits in one page). Search and
  browse use it; covers come from the embedded featured media.
- Novel page ``/novels/<slug>/``: title, Chinese title (alternative), author (JSON-LD
  Book author, not the WP uploader), status badge, genre and tag links, synopsis, and
  the og:image cover. Served to the scraper without a challenge.
- Chapter list: ``admin-ajax.php`` action ``jormuntl_toc_page`` (POST, nonce from
  ``jormuntl_fresh_nonce``), one call per novel and page (50 rows per page). Sampled
  novels were flat (no volume grouping) with no locked rows; locked rows, if a novel
  ever has them, are skipped and counted.
- Body: the ``.chapter-content`` block of each chapter page. The in-content ad slot,
  the hidden "visit our site" watermark spans and the prev/next bar are removed.
"""

import logging
import re
from typing import ClassVar
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)
_STATUS_RE = re.compile(r"status-(ongoing|completed|hiatus)", re.IGNORECASE)


class BanyanTLCrawler(WPWebnovelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://banyantl.com/"]
    language = "en"
    credit_site = "banyantl"
    extra_bad_css = frozenset(
        {
            ".jt-in-content-ad",
            ".watermark-hidden",
            "[data-watermark]",
            "[style*='display:none']",
            "[style*='font-size:0']",
            ".chapter-bottom-nav",
        }
    )

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        recs = self.get_json(
            f"{self.api}webnovel?slug={quote_plus(slug)}&_fields=id,slug"
        )
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {self.novel_url}")
        novel_id = recs[0]["id"]

        soup = self.get_soup(self.novel_url)
        self._parse_novel_page(soup)
        if soup.select_one('#novel-toc[data-by-volume="true"]'):
            logger.warning("Volume-grouped TOC is not handled for %s", self.novel_url)

        self._load_toc(novel_id)

    def _parse_novel_page(self, soup: BeautifulSoup) -> None:
        h1 = soup.select_one("h1")
        if h1 is not None:
            self.novel_title = h1.get_text(" ", strip=True)
            zh = h1.find_next_sibling("p")
            zh_text = zh.get_text(" ", strip=True) if zh is not None else ""
            if zh_text and zh_text != self.novel_title:
                self.alternative_titles = [zh_text]

        book = self._book_ld(soup)
        author = book.get("author")
        if isinstance(author, dict):
            author = [author]
        if isinstance(author, list):
            names = [a.get("name", "").strip() for a in author if isinstance(a, dict)]
            self.novel_author = ", ".join(n for n in names if n)

        meta = soup.select_one('meta[property="og:image"]')
        cover = str(meta.get("content", "") or "").strip() if meta is not None else ""
        if cover and not _PLACEHOLDER_RE.search(cover):
            self.novel_cover = self.absolute_url(cover)

        syn = soup.select_one(".jt-hero-synopsis")
        if syn is not None:
            paras = [p.get_text(" ", strip=True) for p in syn.select("p")]
            self.novel_synopsis = "\n".join(x for x in paras if x)

        self.novel_tags = list(
            dict.fromkeys(
                self._field_links(soup, "Genres") + self._field_links(soup, "Tags")
            )
        )

        badge = soup.select_one(".status-badge")
        m = (
            _STATUS_RE.search(" ".join(badge.get("class") or []))
            if badge is not None
            else None
        )
        self.status = NovelStatus(m.group(1).capitalize()) if m else NovelStatus.unknown

    @staticmethod
    def _field_links(soup: BeautifulSoup, label: str) -> list[str]:
        for span in soup.select("span.jt-field-label"):
            if (
                span.get_text(strip=True).lower() == label.lower()
                and span.parent is not None
            ):
                links = [a.get_text(" ", strip=True) for a in span.parent.select("a")]
                return [x for x in links if x]
        return []

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        root = soup.select_one(".chapter-content")
        if root is None:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_credits(root)
        return self.cleaner.extract_contents(root)
