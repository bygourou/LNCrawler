"""etudetranslations.com (Etude Translations) — English translations of Chinese web novels.

Madara theme with a translation-group layer (``MadaraTLTemplate``). Novels are
served at ``/novel/<slug>/``; chapters at ``/novel/<slug>/chapter-N/``. The
chapter list comes from ``POST /novel/<slug>/ajax/chapters/`` (newest first).

Paywall: the group runs Patreon tiers. A paid tier listing is a card whose title
starts with a bracketed label (for example "[Plus] X"). Those cards are not
browsed or searched; their chapters are gated by Patreon and are counted in the
log line of the base work. A gated chapter shows a membership notice instead of
text; it is skipped.

Chapters hosted off-site are not read. Notice posts (a paused, hiatus or
announcement title) and rows with no chapter number are not chapters and are
dropped.

Cleaning: the ``TL: <name>`` credit line of each chapter is recorded as a
translator and removed from the body. Site promo blocks (rating and Discord
requests, Patreon and Ko-fi begging) are removed.
"""

import logging
import re
from collections.abc import Iterable
from typing import ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

# Patreon gate shown in place of a chapter body.
_GATE_RE = re.compile(
    r"To view this content, you must be a member|available exclusively to members|Unlock with Patreon",
    re.IGNORECASE,
)
# Short promo or watermark blocks (rating requests, Discord and Patreon
# begging, the site's own "read at" line). Matched only on short blocks.
_PROMO_RE = re.compile(
    r"(?i)(novel updates|discord\.gg|discord!|patreon\.com|ko-fi\.com|join my discord|"
    r"enjoying the story|enjoy this novel|consider reading at|etudetranslations\.com|"
    r"leave a rating|hey everyone|hi guys|release frequency|thanks for your support|"
    r"updates?:\s*\d+\s*/\s*week)"
)
_SHORT_BLOCK = 300
_TL_RE = re.compile(r"^TL\s*:\s*(.+)$", re.IGNORECASE)
_CHAPTER_NUM_RE = re.compile(r"\d")
_LAST_NUM_RE = re.compile(r"(\d+)$")
# Paid tier card: a leading bracket label, e.g. "[Plus] X" or "[Backlog] X 100-250".
_TIER_RE = re.compile(r"^\s*\[[^\]]+\]\s*")
_RANGE_TAIL_RE = re.compile(r"\s+[\d\s+\-–]+$")
# Notice-only posts (paused, hiatus, announcement): not chapters.
_NOTICE_RE = re.compile(
    r"translation (?:is )?paused|hiatus|announcement|\bnotice\b", re.IGNORECASE
)
_PLACEHOLDER_RE = re.compile(r"dflazy|^data:|placeholder|no-?image", re.IGNORECASE)


def _chapter_num(url: str) -> str:
    m = _LAST_NUM_RE.search(url.rstrip("/").rsplit("/", 1)[-1])
    return m.group(1) if m else ""


def _tier_titles(title: str) -> set[str]:
    """Base-work titles a tier card may stand for: "[Plus] X 100-250" -> {"x 100-250", "x"}."""
    core = _TIER_RE.sub("", title, count=1).strip().casefold()
    return {core, _RANGE_TAIL_RE.sub("", core)}


class EtudeTranslationsCrawler(MadaraTLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://etudetranslations.com/"]
    language = "en"

    _listing = "novel/"
    _max_pages = 5

    locked_body_re = _GATE_RE

    # -- chapters ------------------------------------------------------ #

    def parse_madara_chapters(self, soup: BeautifulSoup) -> None:
        super().parse_madara_chapters(soup)
        # Keep rows whose URL carries a chapter number and that are not notices.
        keep = [
            c
            for c in self.chapters
            if _CHAPTER_NUM_RE.search(c.url.rstrip("/").rsplit("/", 1)[-1])
            and not _NOTICE_RE.search(c.title)
        ]
        if len(keep) < len(self.chapters):
            logger.info(
                "Dropped %d notice or unnumbered row(s)", len(self.chapters) - len(keep)
            )
        self.chapters = [
            Chapter(id=i, title=ch.title, url=ch.url, volume=ch.volume)
            for i, ch in enumerate(keep, 1)
        ]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = self.select_chapter_body(soup)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        text = body.get_text(" ", strip=True)
        if _GATE_RE.search(text[:500]) and len(text) < 1500:
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        self._strip_credits_and_promo(body)
        return self.cleaner.extract_contents(body)

    def parse_summary(self, soup: BeautifulSoup) -> str:
        html = super().parse_summary(soup)
        if not html:
            return ""
        frag = self.make_soup(html).body
        if frag is None:
            return html
        for block in frag.find_all(["p", "div"]):
            text = block.get_text(" ", strip=True)
            if len(text) < _SHORT_BLOCK and _PROMO_RE.search(text):
                block.decompose()
        return self.cleaner.extract_contents(frag)

    def _strip_credits_and_promo(self, body: Tag) -> None:
        for p in body.find_all("p"):
            lines = [ln.strip() for ln in p.get_text("\n").split("\n") if ln.strip()]
            m = _TL_RE.match(lines[0]) if lines else None
            if m:
                self._add_translator(m.group(1).strip())
                p.decompose()
        for block in body.find_all(["p", "div"]):
            text = block.get_text(" ", strip=True)
            if text and len(text) < _SHORT_BLOCK and _PROMO_RE.search(text):
                block.decompose()

    def _add_translator(self, name: str) -> None:
        # A credit is a short name; anything longer, a link or promo text is not.
        if not name or len(name) > 40 or "http" in name or _PROMO_RE.search(name):
            return
        if name not in self.translators:
            self.translators.append(name)

    # -- discovery ----------------------------------------------------- #

    def select_search_items(self, query: str | BeautifulSoup) -> Iterable[Tag]:
        for tag in super().select_search_items(str(query)):
            a = tag.select_one(".post-title h3 a, .post-title a")
            if a is None or not _TIER_RE.match(a.get_text(" ", strip=True)):
                yield tag

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        for page in range(1, self._max_pages + 1):
            if len(results) >= offset + limit:
                break
            path = self._listing if page == 1 else f"{self._listing}page/{page}/"
            try:
                soup = self.get_soup(f"{self.home_url}{path}?m_orderby=views")
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Browse page %d failed: %s", page, e)
                break
            cards = [c for c in self._parse_cards(soup) if c.url not in seen]
            if not cards:
                break
            for c in cards:
                seen.add(c.url)
            results.extend(c for c in cards if not _TIER_RE.match(c.title))
        return results[offset : offset + limit]

    # -- paid tier listings ------------------------------------------- #

    def read_novel_info(self) -> None:
        super().read_novel_info()
        extra = self._paid_listing_count()
        if extra:
            logger.info(
                "Skipped %d locked chapter(s) of %s (paid tier listings)",
                extra,
                self.novel_url,
            )

    def _paid_listing_count(self) -> int:
        """Locked chapters of paid listings of this work that the free list lacks.

        Costs one search request and, per matching card, its page and chapter
        list. No chapter bodies are fetched.
        """
        base = self.novel_title.casefold()
        free = {_chapter_num(c.url) for c in self.chapters}
        nums: set[str] = set()
        saved = (self.last_soup, self.last_soup_url)
        try:
            for tag in super().select_search_items(self.novel_title):
                a = tag.select_one(".post-title h3 a, .post-title a")
                if a is None:
                    continue
                title = a.get_text(" ", strip=True)
                if not _TIER_RE.match(title) or base not in _tier_titles(title):
                    continue
                try:
                    nums |= self._card_chapter_nums(self.absolute_url(a["href"]))
                except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                    logger.info("Paid listing %s not counted: %s", title, e)
        finally:
            self.last_soup, self.last_soup_url = saved
        return len(nums - free - {""})

    def _card_chapter_nums(self, url: str) -> set[str]:
        soup = self.get_soup(url)
        saved_url = self.novel_url
        self.novel_url = url
        try:
            lst = self.fetch_chapter_list_soup(soup)
        finally:
            self.novel_url = saved_url
        out: set[str] = set()
        for li in lst.select("li.wp-manga-chapter"):
            a = li.select_one("a[href]")
            if a is None or _NOTICE_RE.search(a.get_text(" ", strip=True)):
                continue
            out.add(str(_chapter_num(str(a["href"]))))
        return out

    def _parse_cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out: list[SearchResult] = []
        for card in soup.select(".page-item-detail"):
            a = card.select_one(".item-thumb a[href]") or card.select_one(
                ".post-title a[href]"
            )
            if not a:
                continue
            title = str(a.get("title") or "").strip() or a.get_text(" ", strip=True)
            if not title:
                continue
            cover = self.image_url(card.select_one("img"))
            if cover and _PLACEHOLDER_RE.search(cover):
                cover = None
            out.append(
                SearchResult(title=title, url=self.absolute_url(a["href"]), cover=cover)
            )
        return out
