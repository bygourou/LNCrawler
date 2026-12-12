"""lovelyblossoms.com — English translations of Chinese/Korean romance and BL web novels.

Madara theme with a translation-group layer (``MadaraTLTemplate``). Novels are
at ``/manga/<slug>/``; the chapter list comes from
``POST /manga/<slug>/ajax/chapters/``. Free rows carry ``free-chap``; coin-locked
rows ("Released on ...", ``coin-N``) are skipped and counted in the log.

Search is the stock Madara search (``?s=&post_type=wp-manga``). Browse reads a
catalog cached on disk (``cached_catalog``), built by ``warm_catalog`` from the
``/manga/?m_orderby=views`` listing (cards are ``.page-item-detail``). The
listing states its own total ("N results"); the walk must account for every card.

Cleaning: Ko-fi / "support me on Patreon" promo paragraphs and links are removed
from chapter bodies. Type labels ("Free to Read", "Novel", "Web Novel") are
dropped from the tags.
"""

import logging
import random
import re
import time
from collections.abc import Iterable
from datetime import timedelta
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.exeptions import LNException
from lncrawl.models import SearchResult
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_CATALOG_TTL = timedelta(days=7)
# Type labels shown as genre/tag chips, not real tags.
_TYPE_LABEL = re.compile(
    r"^(free to read|web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?$",
    re.IGNORECASE,
)
# Support promo paragraphs (scoped flags so the pattern can join the cleaner's regex).
_PROMO_TEXT = r"(?i:\bko-?fi\b|support (?:me|us) on (?:patreon|ko-?fi)|buy me a coffee)"
_PLACEHOLDER_RE = re.compile(r"dflazy|^data:|placeholder|no-?image", re.IGNORECASE)


def _title_link(card: Tag) -> Tag | None:
    """The novel's own title link, or None when the card has none.

    The genre badges in the same title block are relative links ("18+ BL"),
    the title link is absolute, so only absolute hrefs count.
    """
    for a in card.select(".post-title a[href]"):
        if str(a["href"]).startswith(("http://", "https://")):
            return a
    return None


class LovelyBlossomsCrawler(MadaraTLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://lovelyblossoms.com/"]
    language = "en"

    _listing = "manga/"
    _max_pages = 200  # safety cap; the views listing has 126 pages today
    _results_re = re.compile(r"(\d[\d,]*)\s+results\b", re.IGNORECASE)

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(["a[href*='ko-fi.com']"])
        self.cleaner.bad_text_regex.add(_PROMO_TEXT)

    # -- metadata ------------------------------------------------------ #

    def read_novel_info(self) -> None:
        super().read_novel_info()
        self.novel_tags = [t for t in self.novel_tags if not _TYPE_LABEL.match(t)]

    def parse_summary(self, soup: BeautifulSoup) -> str:
        # The blurb sits in .summary__content on this theme, not .description-summary.
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, "
            ".summary__content, .manga-excerpt"
        )
        if not tag:
            return ""
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.extract()
        return self.cleaner.extract_contents(tag)

    # -- search -------------------------------------------------------- #

    def select_search_items(self, query: str | BeautifulSoup) -> Iterable[Tag]:
        # A card without a title link is no novel: drop it before parse_search_item.
        for tag in super().select_search_items(str(query)):
            if _title_link(tag) is not None:
                yield tag

    def parse_search_item(self, tag: Tag) -> SearchResult:
        # MadaraTemplate reads .latest-chap and .rating unguarded and crashes on cards without them.
        a = _title_link(tag)
        assert a is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        parts: list[Any] = []
        latest = tag.select_one(".latest-chap .chapter a")
        if latest:
            parts.append(latest.get_text(" ", strip=True))
        votes = tag.select_one(".rating .total_votes")
        if votes:
            parts.append(f"Rating: {votes.get_text(' ', strip=True)}")
        return SearchResult(
            title=a.get_text(" ", strip=True),
            url=self.absolute_url(a["href"]),
            info=" | ".join(parts),
            cover=self.image_url(tag.select_one(".tab-thumb img")),
        )

    # -- discovery ----------------------------------------------------- #

    def warm_catalog(self) -> int:
        """Build the catalog on disk. Called by the scheduler, never by browse."""
        return len(self._catalog(build=True))

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            SearchResult(title=r["title"], url=r["url"], cover=r.get("cover"))
            for r in self._catalog()[offset : offset + limit]
        ]

    def _catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            "lovelyblossoms_novels", self._crawl_catalog, ttl=_CATALOG_TTL, build=build
        )

    def _crawl_catalog(self) -> list[dict[str, Any]]:
        """Walk the views listing once, deduplicated by URL.

        Raises instead of returning a partial catalog: every card on the
        listing must be either kept or skipped and counted.
        """
        novels: list[dict[str, Any]] = []
        seen = set()
        site_total: int | None = None
        per_page = pages = last_page_cards = cards_seen = skipped = 0

        for page in range(1, self._max_pages + 1):
            if page > 1:
                time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            path = self._listing if page == 1 else f"{self._listing}page/{page}/"
            try:
                soup = self.get_soup(f"{self.home_url}{path}?m_orderby=views")
            except Exception as e:
                # Past the last page the site answers 404; any other error is a real failure.
                if (
                    page > 1
                    and getattr(getattr(e, "response", None), "status_code", None)
                    == 404
                ):
                    break
                raise
            cards = soup.select(".page-item-detail")
            if page == 1:
                site_total = self._site_total(soup)
                per_page = len(cards)
            if not cards:
                break
            pages, last_page_cards = page, len(cards)
            cards_seen += len(cards)
            for card in cards:
                a = _title_link(card)
                title = a.get_text(" ", strip=True) if a is not None else ""
                if a is None or not title:
                    skipped += 1
                    continue
                url = self.absolute_url(a["href"])
                if url in seen:
                    continue
                seen.add(url)
                novels.append(
                    {"title": title, "url": url, "cover": self._card_cover(card)}
                )
        else:
            raise LNException(
                f"Listing has more than {self._max_pages} pages; catalog not built"
            )

        if not pages or site_total is None:
            raise LNException("Listing is empty; catalog not built")
        if len(novels) < site_total:
            raise LNException(
                f"Catalog incomplete: {len(novels)} of {site_total} listed novels"
            )
        expected = (pages - 1) * per_page + last_page_cards
        if expected != site_total or len(novels) != site_total:
            logger.warning(
                "Catalog: listing says %d, pages hold %d cards, %d unique novels",
                site_total,
                expected,
                len(novels),
            )
        logger.info(
            "Catalog: %d novels from %d pages (%d cards skipped, no title link)",
            len(novels),
            pages,
            skipped,
        )
        return novels

    def _site_total(self, soup: BeautifulSoup) -> int:
        m = self._results_re.search(" ".join(soup.get_text(" ").split()))
        if not m:
            raise LNException("Listing has no results count")
        return int(m.group(1).replace(",", ""))

    def _card_cover(self, card: Tag) -> str | None:
        cover = self.image_url(card.select_one("img"))
        if cover and _PLACEHOLDER_RE.search(cover):
            return None
        return cover
