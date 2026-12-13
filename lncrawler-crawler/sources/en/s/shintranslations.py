"""Shin Translations (shintranslations.com) — English translations, Fictioneer theme.

Hierarchy: the series index ``/series/`` (paged ``/series/page/N/``) lists
blog-style articles, one per series. Each series page (``fcn_collection``) lists
its volumes as cards; each volume page (``fcn_story``) lists its chapter rows.
One novel = one series; its volumes become the novel's volumes.

The REST ``fcn_story`` collection is not used: the HTML series/volume pages carry
everything needed, and the series pages are open to anonymous clients.

Chapter rows: a row with the lock icon or a password/premium class is skipped
and counted, never fetched. Rows that link off the site are not followed and
are counted too. Folded "Show N more" toggles are not chapters.

The volume byline is the group's WordPress account ("by Shin Team"); it is not
a real author. The author is read from the synopsis ``Author:`` line, if any.
The Jetpack subscribe footer that ends synopses and chapter bodies is removed.
"""

import logging
import re
from typing import Any, ClassVar
from urllib.parse import urlparse

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

_MAX_INDEX_PAGES = 50
_LOCKED_ROW = re.compile(r"(^|\s)_(password|premium|private)(\s|$)")
_UNRELEASED_ROW = re.compile(r"(^|\s)_(scheduled|future|draft)(\s|$)")
# the value sits on the line after "Author:" (get_text("\n")); at most one break, never a next label
_AUTHOR_LINE = re.compile(
    r"^[ \t]*Author:[ \t]*\n?[ \t]*(?![\w ]+:)(.+?)[ \t]*$", re.MULTILINE
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "canceled": NovelStatus.cancelled,
    "cancelled": NovelStatus.cancelled,
}
_ADULT_RATINGS = {"adult", "mature"}
_VOL_NUM = re.compile(r"\bvol(?:ume)?\.?\s*(\d+)", re.IGNORECASE)


class ShinTranslationsCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://shintranslations.com/"]
    language = "en"
    stories_path = "series/"
    has_mtl = False

    def initialize(self) -> None:
        super().initialize()
        # the Jetpack subscribe footer ends synopses and chapter bodies
        self.cleaner.bad_text_regex.add("Discover more from Shin Translations")
        self.cleaner.bad_text_regex.add(
            "Subscribe to get the latest posts sent to your email."
        )

    # -- series index -------------------------------------------------- #

    _series_index: list[SearchResult] | None = None

    def _index_series(self) -> list[SearchResult]:
        if self._series_index is not None:
            return self._series_index
        out: list[SearchResult] = []
        seen = set()
        for page in range(1, _MAX_INDEX_PAGES + 1):
            url = f"{self.home_url}series/" + (f"page/{page}/" if page > 1 else "")
            try:
                soup = self.get_soup(url)
            except Exception as e:
                # 404 marks the end of the paged index; anything else is a real failure
                if getattr(getattr(e, "response", None), "status_code", None) == 404:
                    break
                raise
            links = soup.select("main article.post h2.post__title a[href]")
            if not links:
                break
            for a in links:
                href = self.absolute_url(a["href"])
                if href in seen:
                    continue
                seen.add(href)
                out.append(SearchResult(title=a.get_text(" ", strip=True), url=href))
        if out:
            self._series_index = out
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [r for r in self._index_series() if q in r.title.lower()][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._index_series()[offset : offset + limit]

    # -- series ------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title = soup.select_one("main h1")
        if not title:
            raise LNException(f"Not a series page: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        img = soup.select_one("main img[src]")
        if img is not None:
            self.novel_cover = self.image_url(img)

        content = soup.select_one(".collection__content")
        if content is not None:
            text = content.get_text("\n", strip=True)
            m = _AUTHOR_LINE.search(text)
            if m:
                self.novel_author = m.group(1).strip()
            footer = text.find("Discover more from")
            synopsis = text[:footer] if footer > 0 else text
            self.novel_synopsis = synopsis.strip()

        for stat in soup.select("[class*=status]"):
            label = stat.get_text(" ", strip=True).lower()
            if label in _STATUS:
                self.status = _STATUS[label]
                break

        # the series page lists volumes newest first; read them oldest first
        cards: list[Any] = []
        for card in soup.select("li.card"):
            a = card.select_one(".card__title a[href]")
            if a is not None and "/volume/" in a["href"]:
                cards.append(
                    (a.get_text(" ", strip=True), self.absolute_url(a["href"]))
                )
        if not cards:
            raise LNException(f"No volumes on {self.novel_url}")
        numbers = [_VOL_NUM.search(t) for t, _ in cards]
        if all(numbers):
            matched = [(n, c) for n, c in zip(numbers, cards) if n is not None]
            ordered = sorted(matched, key=lambda x: int(x[0].group(1)))
            urls = [url for _, (_, url) in ordered]
        else:
            urls = [url for _, url in cards]

        for vol_url in dict.fromkeys(urls):
            self._read_volume(vol_url)

        if not self.chapters:
            logger.warning("No free chapters: %s", self.novel_url)
        if len(self.volumes) == 1:
            self.volumes[0].title = ""

    def _read_volume(self, url: str) -> None:
        soup = self.get_soup(url)
        article = soup.select_one("article[data-age-rating]")
        if (
            article is not None
            and (str(article.get("data-age-rating") or "")).lower() in _ADULT_RATINGS
        ):
            self.is_adult = True
        name = soup.select_one("h1")
        vol_title = name.get_text(" ", strip=True) if name else ""

        vol_id = len(self.volumes) + 1
        used = False
        locked = 0
        off_site = 0
        seen = set()
        for li in soup.select("li.chapter-group__list-item"):
            classes = " ".join(li.get("class") or [])
            if "_folding-toggle" in classes or _UNRELEASED_ROW.search(classes):
                continue
            a = li.select_one("a.chapter-group__list-item-link[href]")
            if a is None:
                continue
            if _LOCKED_ROW.search(classes) or li.select_one(".fa-lock"):
                locked += 1
                continue
            chap_url = self.absolute_url(a["href"])
            if urlparse(chap_url).netloc != urlparse(self.home_url).netloc:
                off_site += 1
                continue
            if chap_url in seen:
                continue
            seen.add(chap_url)
            if not used:
                self.volumes.append(Volume(id=vol_id, title=vol_title))
                used = True
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=a.get_text(" ", strip=True),
                    url=chap_url,
                    volume=vol_id,
                )
            )
        if locked or off_site:
            logger.info(
                "%s: skipped %d locked and %d off-site chapter row(s)",
                url,
                locked,
                off_site,
            )
