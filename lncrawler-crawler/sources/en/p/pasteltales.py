"""pasteltales.com (Pastel Tales) — English translations of romance web novels, many 18+.

Madara theme with a translation-group layer (``MadaraTLTemplate``). Novels are
at ``/series/<slug>/``; the chapter list comes from
``POST /series/<slug>/ajax/chapters/``. Free rows carry ``free-chap``; advance
rows ("Unlocks on ...", ``coin-N``) are skipped and counted in the log.

Search is the stock Madara search (``?s=&post_type=wp-manga``). Browse walks the
``/series/?m_orderby=views`` listing, cards are ``.page-item-detail``.

Metadata: the page shows no author, only the translator link under
``.manga-authors``; it goes to ``translators``. Status is a badge, not a
``.post-content_item`` row. The R18/R19 rating drives ``is_adult`` and is not
kept as a genre.

Paywall: about a third of the catalog is at least 80% free, above the live
threshold, so the site is live. Paid rows are skipped and counted in the log.

Password-protected novels (WordPress title prefix "Protected:") are listed in
search and browse with their public metadata and no chapters: their bodies are
empty without the site password, and their rows are counted in the log.

Cleaning: Ko-fi / "support me on Patreon" promo paragraphs and links are removed
from chapter bodies. Type labels ("Free to Read", "Novel", "Web Novel") are
dropped from the tags.
"""

import logging
import re
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.models import NovelStatus, SearchResult
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

# Type labels shown as genre/tag chips, not real tags.
_TYPE_LABEL = re.compile(
    r"^(free to read|web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?$",
    re.IGNORECASE,
)
# Age ratings shown as a genre chip ("R19", "R18", "18+"); they set is_adult instead.
_RATING = re.compile(r"^(r-?1[89]|18\+)$", re.IGNORECASE)
# Support promo paragraphs (scoped flags so the pattern can join the cleaner's regex).
_PROMO_TEXT = r"(?i:\bko-?fi\b|support (?:me|us) on (?:patreon|ko-?fi)|buy me a coffee)"
_PLACEHOLDER_RE = re.compile(r"dflazy|^data:|placeholder|no-?image", re.IGNORECASE)
# WordPress prefixes the title of a password-protected post with "Protected: ".
_PROTECTED = re.compile(r"^protected:\s*", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class PasteltalesCrawler(MadaraTLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://pasteltales.com/"]
    language = "en"

    _listing = "series/"
    _max_pages = 30

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(["a[href*='ko-fi.com']"])
        self.cleaner.bad_text_regex.add(_PROMO_TEXT)

    # -- metadata ------------------------------------------------------ #

    def read_novel_info(self) -> None:
        super().read_novel_info()
        # super() fetched the novel page last, so its soup is still on the scraper.
        soup = self.last_soup
        if soup is not None and soup.select_one(".post-title"):
            if not self.translators:
                self.translators = [
                    a.get_text(" ", strip=True)
                    for a in soup.select(".manga-authors a")
                    if a.get_text(strip=True)
                ]
            if not getattr(self, "status", None):
                for badge in soup.select(".manga-title-badges"):
                    word = badge.get_text(" ", strip=True).lower()
                    if word in _STATUS:
                        self.status = _STATUS[word]
                        break
        self.novel_tags = [
            t
            for t in self.novel_tags
            if not _TYPE_LABEL.match(t) and not _RATING.match(t)
        ]
        if _PROTECTED.match(self.novel_title or ""):
            self.novel_title = _PROTECTED.sub("", self.novel_title).strip()
            locked = len(self.chapters)
            self.chapters = []
            logger.info(
                "%d locked (password-protected) chapter(s) of %s",
                locked,
                self.novel_url,
            )

    def parse_summary(self, soup: BeautifulSoup) -> str:
        # The blurb sits in .manga-summary on this theme.
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, "
            ".summary__content, .manga-summary, .manga-excerpt"
        )
        if not tag:
            return ""
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.extract()
        return self.cleaner.extract_contents(tag)

    # -- search -------------------------------------------------------- #

    def parse_search_item(self, tag: Tag) -> SearchResult:
        # MadaraTemplate reads .latest-chap and .rating unguarded and crashes on cards without them.
        a = cast(
            Tag, tag.select_one(".post-title h3 a, .post-title h2 a, .post-title a")
        )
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
                if getattr(getattr(e, "response", None), "status_code", None) == 404:
                    break  # past the last listing page
                logger.warning("Browse page %d failed: %s", page, e)
                break
            cards = self._parse_cards(soup)
            fresh = [c for c in cards if c.url not in seen]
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
                SearchResult(
                    title=title,
                    url=self.absolute_url(a["href"]),
                    cover=cover,
                )
            )
        return out
