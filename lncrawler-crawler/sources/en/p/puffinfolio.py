"""PuffinFolio (puffinfolio.com) — human English translations of Chinese and Japanese web novels.

Astro-rendered HTML, no public API. ``/browse`` lists every novel with its
cover and status in one page. Each novel page lists all of its chapters as
links (no pagination), so the table of contents costs one request per novel.
Chapter bodies are the ``<p>`` blocks inside ``div.reader-prose``.

The site's own search box filters tags only, so ``search_novel`` matches the
titles listed on ``/browse`` instead.
Some novels are only partly hosted: the novel page can state that earlier
chapters live elsewhere, and then only the chapters listed on the site are
read.
"""

import json
import logging
import re
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_CHAPTER_HREF_RE = re.compile(r"/chapter/(\d+)/?$")
_STATUS_MAP = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_STATUS_RE = re.compile(r"\b(Ongoing|Completed|Hiatus)\b")
_PAYWALL_RE = re.compile(r"isn.t unlocked yet|unlock early", re.IGNORECASE)


def _ld_book(soup: BeautifulSoup) -> dict[str, Any]:
    """The schema.org ``Book`` block (JSON-LD) of a novel page, or {}."""
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "Book":
                return item
    return {}


def _ld_names(value: Any) -> list[str]:
    """Names from a JSON-LD ``author`` value: one person, a list, or strings."""
    people = value if isinstance(value, list) else [value]
    names: list[Any] = []
    for person in people:
        name = person.get("name") if isinstance(person, dict) else person
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


class PuffinFolioCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://www.puffinfolio.com/",
        "https://puffinfolio.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _browse_cards(self) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}browse")
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select('a[href^="/novel/"]'):
            href = str(a.get("href", "") or "")
            if "/chapter/" in href or href in seen:
                continue
            seen.add(href)
            img = a.select_one("img")
            title = str((img.get("alt") if img else "") or a.get_text(" ", strip=True))
            status = _STATUS_RE.search(a.get_text(" ", strip=True))
            results.append(
                SearchResult(
                    title=title.strip(),
                    url=self.absolute_url(href),
                    info=status.group(1) if status else "",
                    cover=self.image_url(img) if img else None,
                )
            )
        return results

    @staticmethod
    def _chapter_title(anchor: Tag) -> str:
        span = anchor.select_one("span.truncate")
        if not span:
            return ""
        # The chapter number sits in a leading span.font-mono; drop it.
        for num in span.select("span.font-mono"):
            num.extract()
        return span.get_text(" ", strip=True)

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        words = [w.lower() for w in query.split() if w]
        return [
            r for r in self._browse_cards() if all(w in r.title.lower() for w in words)
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._browse_cards()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        h1 = cast(Tag, soup.select_one("h1"))
        assert h1 is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if not h1:
            raise LNException(f"No novel header found at {self.novel_url}")
        self.novel_title = h1.get_text(" ", strip=True)
        parent = h1.parent
        assert parent is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        header = parent.parent
        assert header is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker

        subtitle = header.select_one("p.text-ink-faint")
        if subtitle:
            # "十贯娘子 · Shi Guan Niangzi": original script, then romanisation.
            parts = [p.strip() for p in subtitle.get_text(" ", strip=True).split("·")]
            self.alternative_titles = [
                p for p in parts[:2] if p and p != self.novel_title
            ]

        cover = soup.select_one("img.cover-art")
        if cover:
            self.novel_cover = self.image_url(cover)

        status_el = header.find(
            "span", string=lambda s: bool(s) and s.strip().lower() in _STATUS_MAP
        )
        if status_el:
            self.status = _STATUS_MAP[status_el.get_text(strip=True).lower()]

        book = _ld_book(soup)
        authors = _ld_names(book.get("author"))
        if authors:
            self.novel_author = ", ".join(authors)

        # The blurb is split over several paragraphs, and the last one is cut at
        # "… Read more". The JSON-LD description is the whole blurb.
        description = str(book.get("description") or "").strip()
        if description:
            self.novel_synopsis = description
        else:
            synopsis = header.select_one("p.text-ink-soft")
            if synopsis:
                text = synopsis.get_text(" ", strip=True)
                self.novel_synopsis = re.sub(r"\s*…?\s*Read more\s*$", "", text)

        tags: list[Any] = []
        for a in header.select("div.flex-wrap.gap-2 a"):
            tag = a.get_text(" ", strip=True)
            if tag and tag not in tags:
                tags.append(tag)
        self.novel_tags = tags

        # The full chapter list is on the novel page. Chapter 1 is the first link.
        numbered: dict[Any, Any] = {}
        for a in soup.select(f'a[href*="{self._novel_path()}/chapter/"]'):
            m = _CHAPTER_HREF_RE.search(str(a.get("href", "") or ""))
            if not m:
                continue
            number = int(m.group(1))
            if number in numbered:
                continue
            numbered[number] = a

        skipped = 0
        for number in sorted(numbered):
            a = numbered[number]
            if a.select_one("svg[aria-label*=lock i]") or re.search(
                r"locked|patreon", a.get_text(" ", strip=True), re.IGNORECASE
            ):
                skipped += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=self.absolute_url(a.get("href", "")),
                    title=self._chapter_title(a) or f"Chapter {number}",
                )
            )

        if skipped:
            logger.info("Skipped %d locked chapter(s) of %s", skipped, self.novel_title)
        if not self.chapters:
            logger.warning("No readable chapters found for %s", self.novel_url)

    def _novel_path(self) -> str:
        # "/novel/<slug>" for the current novel, used to scope chapter links.
        path = self.novel_url.split("puffinfolio.com", 1)[-1].rstrip("/")
        return path

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        prose = soup.select_one("div.reader-prose")
        if not prose:
            raise LNException(f"No chapter body at {chapter.url}")
        if _PAYWALL_RE.search(soup.get_text(" ", strip=True)[:2000]):
            raise LockedChapter(f"Chapter is locked: {chapter.url}")
        return self.cleaner.extract_contents(prose)
