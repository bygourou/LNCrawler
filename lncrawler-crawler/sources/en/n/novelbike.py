"""novelbike.com (NovelBike) — English translations of Chinese web novels.

Madara theme with a translation-group layer (``MadaraTLTemplate``). Novels are
served at ``/manga/<slug>/``; chapters at ``/manga/<slug>/chapter-N/`` (some with
a title suffix). The chapter list comes from ``POST /manga/<slug>/ajax/chapters/``.

Per-novel paywall measurement (2026-12, top 30 novels of the views listing,
pages 1-3, full ajax list each; free / total chapters):
    13 novels 100 percent free (for example the-path-of-revenge-after-rebirth 31,
        billionaires-gold-digger 149, after-i-was-gone-mr-song-said-he-loved-me 103)
    2 novels 80 to 92 percent free (his-little-temptress 122 of 134,
        doll-survival-game 157 of 170)
    15 novels 20 to 73 percent free (so-im-the-villainess 125 of 171 is highest;
        daddy-mommy-ran-away 51 of 240 is 21 percent)
15 of thirty novels are at least 80 percent free, which clears the live rule
(at least 3 novels, or at least 20 percent of the sample, mostly free).
Locked rows are skipped and counted in the log. The ajax list is oldest-first.
Rows whose URL is the broken slug .../n-a/ (daddy-mommy-ran-away) cannot be
mapped to a chapter number, so they are dropped and logged.

Cleaning: type labels ("Web Novel") are dropped from the tags.
"""

import logging
import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.models import Chapter, SearchResult, Volume
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

# Type labels shown as genre/tag chips, not real tags.
_TYPE_LABEL = re.compile(
    r"^((web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?|cn|kr|jp|en)$",
    re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(r"dflazy|^data:", re.IGNORECASE)


class NovelBikeCrawler(MadaraTLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://novelbike.com/"]
    language = "en"

    _listing = "manga/"
    _per_page = 16
    _max_pages = 30

    # -- chapter list -------------------------------------------------- #

    @staticmethod
    def list_is_newest_first(entries: Any) -> bool:
        # The ajax list is oldest-first on this site (checked: Chapter 1 is the
        # first row), so the base must never reverse it.
        return False

    def parse_madara_chapters(self, soup: BeautifulSoup) -> None:
        super().parse_madara_chapters(soup)
        # absolute_url() drops the trailing slash, so match "/n-a" at the end.
        keep = [c for c in self.chapters if not c.url.rstrip("/").endswith("/n-a")]
        if len(keep) < len(self.chapters):
            logger.info(
                "Dropped %d chapter(s) with a broken /n-a/ URL",
                len(self.chapters) - len(keep),
            )
        # Keep only volumes that still have chapters, renumbered in reading order.
        used = [v for v in self.volumes if any(c.volume == v.id for c in keep)]
        remap = {v.id: i for i, v in enumerate(used, 1)}
        self.volumes = [Volume(id=remap[v.id], title=v.title) for v in used]
        self.chapters = [
            Chapter(
                id=i,
                title=ch.title,
                url=ch.url,
                volume=remap[ch.volume] if ch.volume is not None else None,
            )
            for i, ch in enumerate(keep, 1)
        ]

    # -- metadata ------------------------------------------------------ #

    def read_novel_info(self) -> None:
        super().read_novel_info()
        seen = set()
        tags: list[Any] = []
        for t in self.novel_tags:
            key = t.casefold()
            if _TYPE_LABEL.match(t) or key in seen:
                continue
            seen.add(key)
            tags.append(t)
        self.novel_tags = tags

    # -- discovery ----------------------------------------------------- #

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
        for card in soup.select(".page-item-detail"):
            a = card.select_one(".post-title a[href]") or card.select_one(
                ".item-thumb a[href]"
            )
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
