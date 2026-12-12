"""storiesrealm.com (Stories Realm) — Madara translation-group theme.

Novels are served at ``/manga/<slug>/``; chapters at ``/manga/<slug>/chapter-N/``.
The chapter list comes from ``POST /manga/<slug>/ajax/chapters/`` (one page per
novel). Coin-locked rows are skipped and counted in the log; a novel with no
locked rows is fully free.

Per-novel paywall measurement (2026-12, top 30 novels of the views listing,
pages 1-3, full ajax list each; free / total chapters):
    8 novels 100 percent free (9, 9, 78, 118, 122, 136, 286, 344 chapters)
    1 novel 80 percent free (351 of 438)
    21 novels partly locked, 9 to 73 percent free
Nine of thirty novels are at least 80 percent free, which clears the live rule
(at least 3 novels, or at least 20 percent of the sample, mostly free).

Cards and search results use ``.manga__content_item`` rather than the usual
Madara ``.page-item-detail``. Genre chips "Free to Read" and "Web Novel" are
type labels, not tags, and are dropped.
"""

import logging
import re
from collections.abc import Generator
from typing import ClassVar
from urllib.parse import urlencode

from bs4 import BeautifulSoup, Tag

from lncrawl.models import SearchResult
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

# Type labels shown as genre chips, not real tags.
_TYPE_LABEL = re.compile(
    r"^((free to read|web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?|cn|kr|jp|en)$",
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(r"dflazy|^data:", re.IGNORECASE)
_CARD = ".manga__content_item, .page-item-detail"


class StoriesRealmCrawler(MadaraTLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://storiesrealm.com/"]
    language = "en"

    _listing = "manga/"
    _per_page = 10
    _max_pages = 30

    # -- metadata ------------------------------------------------------ #

    def read_novel_info(self) -> None:
        super().read_novel_info()
        self.novel_tags = [t for t in self.novel_tags if not _TYPE_LABEL.match(t)]

    def parse_summary(self, soup: BeautifulSoup) -> str:
        # the site wraps each synopsis paragraph in <p>; emit plain text, one line per paragraph
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, .manga-excerpt"
        )
        if not tag:
            return ""
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.extract()
        lines = [
            re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            for p in tag.find_all("p")
        ]
        if not any(lines):
            lines = [line.strip() for line in tag.get_text("\n").split("\n")]
        return "\n".join(line for line in lines if line)

    # -- discovery ----------------------------------------------------- #

    def select_search_items(self, query: str | BeautifulSoup) -> Generator[Tag]:
        params = {
            "s": query,
            "post_type": "wp-manga",
            "op": "",
            "author": "",
            "artist": "",
            "release": "",
            "adult": "",
        }
        soup = self.get_soup(f"{self.home_url}?{urlencode(params)}")
        yield from soup.select(_CARD)

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        page = offset // self._per_page + 1
        skip = offset - (page - 1) * self._per_page
        wanted = skip + limit
        results: list[SearchResult] = []
        seen = set()
        for _ in range(self._max_pages):
            if len(results) >= wanted:
                break
            path = self._listing if page == 1 else f"{self._listing}page/{page}/"
            try:
                soup = self.get_soup(f"{self.home_url}{path}?m_orderby=views")
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Browse page %d failed: %s", page, e)
                break
            fresh = [c for c in self._parse_cards(soup) if c.url not in seen]
            if not fresh:
                break
            for c in fresh:
                seen.add(c.url)
            results.extend(fresh)
            page += 1
        return results[skip:wanted]

    def _parse_cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out: list[SearchResult] = []
        for card in soup.select(_CARD):
            a = card.select_one(".post-title a[href]")
            if not a:
                continue
            title = a.get_text(" ", strip=True) or str(a.get("title") or "").strip()
            if not title:
                continue
            cover = self.image_url(card.select_one("img"))
            if cover and _PLACEHOLDER_RE.search(cover):
                cover = None
            out.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(a["href"]),
                    cover=cover,
                )
            )
        return out
