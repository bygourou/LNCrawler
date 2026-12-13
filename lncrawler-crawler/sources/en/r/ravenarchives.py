"""Ravenarchives (ravenarchives.com) — English translated web novels, custom PHP site.

- Catalog: ``/search`` lists every book in one page (``a.sr-card``); no pagination.
- Novel: ``/book/<slug>``. Title ``.book-info h1``, translator ``.book-info h2``
  ("Translated by"), cover ``img.book-cover-img``, genres ``.genre-pill``,
  status ``#book-status``, synopsis ``#synopsisContent``. A schema.org Book
  block (JSON-LD) carries the same title/cover/genres/description.
- Chapters: all rows in one server-rendered list (``a.chapter-item``) with
  ``data-chapter-number``, ``data-title`` and ``data-locked``.
- Paywall (per novel): rows with ``data-locked="true"`` are coin-locked. They are
  skipped before download and counted in the log. Free rows are read in full.
- Body: ``div.chapter-content``.
"""

import logging
import re
from typing import Any, cast

from bs4 import BeautifulSoup, Comment, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

# A word that mixes Latin and Cyrillic letters carries a stray Cyrillic lookalike.
# Drop the Cyrillic letters from such words. Pure Latin or pure Cyrillic words are kept.
_MIXED_SCRIPT_WORD = re.compile(r"\w*(?:[A-Za-z]\w*[Ѐ-ӿ]|[Ѐ-ӿ]\w*[A-Za-z])\w*")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")


def _drop_stray_cyrillic(text: str) -> str:
    return _MIXED_SCRIPT_WORD.sub(lambda m: _CYRILLIC.sub("", m.group(0)), text)


# The body opens with a "Chapter N: Title" line that repeats the reader heading.
_TITLE_HEAD_RE = re.compile(
    r"^(chapter\s+\d+)\s*[:.\-–—]?\s*(.*)$", re.IGNORECASE | re.DOTALL
)
_BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "blockquote",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", text).lower().split())


def _drop_title_heading(body: Tag, title: str) -> None:
    """Drop the first text block of the body when it is a short "Chapter N: Title"
    line that repeats the chapter title. Only the first block is looked at."""
    want = _norm(title or "")
    if not want:
        return
    first = next(
        (
            s
            for s in body.find_all(string=True)
            if s.strip() and not isinstance(s, Comment)
        ),
        None,
    )
    if first is None:
        return
    block = first.parent
    assert block is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
    while (
        block is not body and block.name not in _BLOCK_TAGS and block.parent is not None
    ):
        block = block.parent
        assert block is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
    if block is body:
        return
    text = " ".join(block.get_text(" ", strip=True).split())
    match = _TITLE_HEAD_RE.match(text)
    if (
        len(text) <= 160
        and match
        and want in {_norm(match.group(1)), _norm(match.group(2)), _norm(text)}
    ):
        block.decompose()


_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class RavenArchivesCrawler(Crawler):
    base_url = "https://ravenarchives.com/"
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- listings ------------------------------------------------------ #

    def _cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        results: list[SearchResult] = []
        for card in soup.select("a.sr-card[href^='/book/']"):
            title = card.select_one(".sr-title")
            img = card.select_one("img")
            status = card.select_one(".sr-status")
            results.append(
                SearchResult(
                    title=title.get_text(" ", strip=True) if title else "",
                    url=self.absolute_url(card["href"]),
                    info=status.get_text(" ", strip=True) if status else None,
                    cover=self.image_url(img) if img else None,
                )
            )
        return results

    def search_novel(self, query: str) -> list[SearchResult]:
        # The catalog is one page, so search filters it by title.
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        soup = self.get_soup(f"{self.home_url}search")
        hits = [
            r for r in self._cards(soup) if all(w in r.title.lower() for w in words)
        ]
        return hits[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}search")
        return self._cards(soup)[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        info = cast(Tag, soup.select_one(".book-info"))
        assert info is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if info is None or info.select_one("h1") is None:
            raise LNException(f"Not a Ravenarchives book page: {self.novel_url}")
        self.novel_title = cast(Tag, info.select_one("h1")).get_text(" ", strip=True)

        translator = info.select_one("h2 .author-link")
        if translator:
            self.translators = [translator.get_text(" ", strip=True)]

        cover = soup.select_one("img.book-cover-img")
        if cover is not None:
            self.novel_cover = self.image_url(cover)

        synopsis = soup.select_one("#synopsisContent")
        if synopsis is not None:
            text = self.cleaner.extract_contents(synopsis)
            self.novel_synopsis = _drop_stray_cyrillic(text)

        self.novel_tags = list(
            dict.fromkeys(
                g.get_text(" ", strip=True) for g in soup.select(".genre-pill")
            )
        )

        status = soup.select_one("#book-status")
        if status:
            self.status = _STATUS.get(
                status.get_text(" ", strip=True).lower(), NovelStatus.unknown
            )

        self._read_chapters(soup)

    def _read_chapters(self, soup: BeautifulSoup) -> None:
        rows: list[Any] = []
        locked = 0
        for a in soup.select("a.chapter-item[href^='/book/chapter/']"):
            if a.get("data-locked") == "true":
                locked += 1
                continue
            try:
                number = int(str(a.get("data-chapter-number", "0") or ""))
            except ValueError:
                number = 0
            title = a.get("data-title") or ""
            title = re.sub(r"^Chapter\s+\d+:\s*", "", str(title)).strip()
            rows.append((number, self.absolute_url(a["href"]), title))
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        rows.sort(key=lambda r: r[0])
        seen = set()
        for number, url, title in rows:
            if url in seen:
                continue
            seen.add(url)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=title or f"Chapter {number}",
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.chapter-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        _drop_title_heading(body, chapter.title)
        return self.cleaner.extract_contents(body)
