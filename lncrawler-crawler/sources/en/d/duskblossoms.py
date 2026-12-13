"""duskblossoms.com (Dusk Blossoms) — English translations, Madara with coins.

Novels are at ``/novel/<slug>/``; the chapter list comes from
``POST /novel/<slug>/ajax/chapters/`` (every row of the list, newest first).
Free rows carry ``free-chap``; coin-locked and early-access rows
(``to_be_free premium coin-N``, ``href="#"``) are skipped and counted in the
log, never fetched.

Paywall, measured per novel over the whole catalog (1059 novels, ajax chapter
list each, 2026-12-07): 708 novels are fully free, 790 have at least 80 percent
free chapters, and 85489 chapter rows are 16 percent locked overall. Locked
share is per novel, from 0 to 100 percent.

The site sits behind an hcdn passive JS challenge (bare curl_cffi gets 403);
``PassiveChallengeMixin`` passes it headless once and reuses the cookies.

Catalog: ``/novel/`` lists 12 cards per page; ``/novel/page/N/`` walks it,
``?m_orderby=views`` orders by popularity (browse). Search is the stock Madara
search (``/?s=<q>&post_type=wp-manga``).

Metadata: the novel page shows Rank (view count, skipped), Genre(s), Tag(s),
Chapters (count, skipped), Status and sometimes Type. No author, translator or
alternative-title field is shown on this theme, so those stay empty. ``R18`` /
``R19`` genres and the 18+ badge set ``is_adult`` per novel and are not kept as
tags. Covers are lazy-loaded (``data-src``); a novel without a real cover shows
an SVG data URI, which becomes no cover (the page's og:image is the same
placeholder family, so it is dropped too).
"""

import logging
import re
from collections.abc import Sequence
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.models import SearchResult
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

# Rating labels shown as genres; they set is_adult instead of being tags.
_ADULT_LABEL = re.compile(
    r"^(r-?1[89]|r-?18\+?|18\+|adult|mature|smut)$", re.IGNORECASE
)
# Type / rating chips that are not real tags.
_TYPE_LABEL = re.compile(
    r"^(web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?$", re.IGNORECASE
)
_PLACEHOLDER_RE = re.compile(
    r"^data:|dflazy|placeholder|no-?image|/default", re.IGNORECASE
)
# Image shortcodes left in chapter text: [sc name="add_image" image_url="..."][/sc]
_SHORTCODE_RE = re.compile(r"\[sc\s+name=.*?\](?:\s*\[/sc\])?", re.DOTALL)
# Translator boilerplate pasted at the top of every synopsis.
_SUMMARY_BOILERPLATE = re.compile(
    r"<p>~ As long as neither the novel page.*?</p>|<p>~ I’m just not exactly The Flash.*?</p>|<p>\(ﾉ◕ヮ◕\)ﾉ\*:･ﾟ✧</p>",
    re.DOTALL,
)
# Ezoic ad slots and their injected scripts, plus the Madara promo badges.
_AD_CSS = [
    "[data-inserter]",
    "[id^='ezoic-pub-ad']",
    "[class*='ezoic']",
    "[class*='adsbygoogle']",
]


class DuskBlossomsCrawler(PassiveChallengeMixin, MadaraTLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://duskblossoms.com/"]
    language = "en"

    _listing = "novel/"
    _max_pages = 100  # 12 cards per page; the catalog has about 90 pages

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(_AD_CSS)

    # -- novel page ---------------------------------------------------- #

    def parse_summary(self, soup: BeautifulSoup) -> str:
        text = super().parse_summary(soup) or ""
        return _SUMMARY_BOILERPLATE.sub("", text).strip()

    def select_chapter_body(self, soup: BeautifulSoup) -> Tag:
        body = super().select_chapter_body(soup)
        if isinstance(body, Tag):
            for node in body.find_all(string=_SHORTCODE_RE):
                node.replace_with(_SHORTCODE_RE.sub("", str(node)))
        return body

    def get_soup(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> BeautifulSoup:
        soup = super().get_soup(url, *args, **kwargs)
        if url == getattr(self, "novel_url", None):
            self._novel_soup = soup
        return soup

    def read_novel_info(self) -> None:
        super().read_novel_info()

        soup = getattr(self, "_novel_soup", None)
        raw_tags = list(self.novel_tags)
        self.is_adult = bool(
            any(_ADULT_LABEL.match(t) for t in raw_tags)
            or (soup is not None and soup.select_one(".manga-title-badges.adult"))
        )
        self.novel_tags = [
            t
            for t in raw_tags
            if not _ADULT_LABEL.match(t) and not _TYPE_LABEL.match(t)
        ]

        if soup is not None:
            kind = self._type_value(soup)
            if kind:
                self.novel_edition = kind

    def _type_value(self, soup: BeautifulSoup) -> str:
        for item in soup.select(".post-content_item"):
            head = item.select_one(".summary-heading")
            body = item.select_one(".summary-content")
            if not head or not body:
                continue
            if head.get_text(" ", strip=True).rstrip(":").strip().lower() == "type":
                return body.get_text(" ", strip=True)
        return ""

    def parse_cover(self, soup: BeautifulSoup) -> str:
        url = super().parse_cover(soup)
        return "" if not url or _PLACEHOLDER_RE.search(url) else url

    # -- search and browse --------------------------------------------- #

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        wanted = offset + limit
        results: list[SearchResult] = []
        seen = set()
        for page in range(1, self._max_pages + 1):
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
        return results[offset:wanted]

    def _parse_cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out: list[SearchResult] = []
        for card in soup.select(".page-item-detail"):
            a = card.select_one(".post-title h3 a, .post-title h2 a, .post-title a")
            if not a or not a.get("href"):
                continue
            title = a.get_text(" ", strip=True) or str(a.get("title") or "").strip()
            if not title:
                continue
            cover = self.image_url(card.select_one("img"))
            if cover and _PLACEHOLDER_RE.search(cover):
                cover = None
            out.append(
                SearchResult(title=title, url=self.absolute_url(a["href"]), cover=cover)
            )
        return out
