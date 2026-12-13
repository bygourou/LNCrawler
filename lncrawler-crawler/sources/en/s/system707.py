"""system707.com (System 707) — English translations of Korean/Chinese novels.

Madara theme with a translation-group layer (``MadaraTLTemplate``). Novels are
served at ``/novel/<slug>/``; chapters sit under ``/novel/<slug>/chapter-N/`` or
``/novel/<slug>/<group>/chapter-N/``. The chapter list comes from
``POST /novel/<slug>/ajax/chapters/``, grouped into volumes (``li.parent``).

Locked rows (coin/premium, ``to_be_free``, no ``free-chap``) are skipped and
counted in the log. Some novels lock a large share, including older chapters,
so the share is logged per novel.

Cleaning: the ``.chapter-warning`` notice box (for example "One chapter unlocks
every wednesday") is removed, and so are any Ko-fi / "System Notification" /
"review on NU" paragraphs. Type labels ("Webnovel") are dropped from the tags.
"""

import logging
import re
from typing import ClassVar

from bs4 import BeautifulSoup

from lncrawl.models import SearchResult
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

# Type labels shown as genre/tag chips, not real tags.
_TYPE_LABEL = re.compile(
    r"^((web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?|cn|kr|jp|en)$",
    re.IGNORECASE,
)
# Site promo paragraphs (scoped flags so the pattern can join the cleaner's regex).
_PROMO_TEXT = (
    r"(?i:ko-?fi|system notification|support us on|review (?:it |this )?(?:on|at) nu\b)"
)
# dflazy: Madara's default; lazy.png / lazy-WxH.png: the site's own 'no cover yet' image.
_PLACEHOLDER_RE = re.compile(
    r"dflazy|/lazy(-\d+x\d+)?\.(png|jpe?g|webp)|^data:", re.IGNORECASE
)


class System707Crawler(MadaraTLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://system707.com/"]
    language = "en"

    _listing = "novel/"
    _per_page = 12
    _max_pages = 30

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".chapter-warning"])
        self.cleaner.bad_text_regex.add(_PROMO_TEXT)

    # -- metadata ------------------------------------------------------ #

    def parse_cover(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(".summary_image img")
        candidates = [self.image_url(tag) if tag else None]
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            candidates.append(self.absolute_url(og["content"]))
        for url in candidates:
            if url and not _PLACEHOLDER_RE.search(url):
                return url
        return ""

    def read_novel_info(self) -> None:
        super().read_novel_info()
        self.novel_tags = [t for t in self.novel_tags if not _TYPE_LABEL.match(t)]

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
