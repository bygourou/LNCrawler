"""Blooming Translation (bloomingtranslation.home.blog) - WordPress.com-hosted, human TL.

Catalog: /category/toc/ lists one TOC post per novel (cover, synopsis, dated links
to each chapter post). Bodies are plain ``.entry-content``. All free.
Non-novel posts (glossaries, etc.) are excluded by title.
"""

import logging
import re
from difflib import SequenceMatcher
from typing import Any, ClassVar, cast
from urllib.parse import urljoin

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)
_NAV = re.compile(r"^\W*(Previous|Prev)\b.*\bNext\b", re.IGNORECASE)
_DATED = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")
# Non-novel posts: a glossary, index, about or contact page, or a title that is only 'Characters' / 'Character List'.
_NOT_NOVEL = re.compile(
    r"\b(?:glossary|index|about|contact)\b|^\W*characters?(?:\s+(?:list|guide|profiles?|introductions?))?\W*$",
    re.IGNORECASE,
)
# Labelled credit in a paragraph: 'Author: X Raws: Y', 'Translator: A Editor: B'. A value ends at the next 'Label:'.
_FIELD = re.compile(r"(Author|Translator|Editor)\s*:\s*(.+?)(?=\s+[A-Z][\w /]*:|$)")
# Chapter table pasted into a synopsis: "Chapter 21: ... Part 1 Part 2".
_TOC_ROW = re.compile(r"Chapter\s*\d+\s*:.*\bPart\s*\d", re.DOTALL | re.IGNORECASE)
# Hidden (white-text) site watermark at the end of a story paragraph.
_WATERMARK = re.compile(r"Won.t you please come read at our site\?.*", re.DOTALL)


def _key(text: str) -> str:
    """Letters and digits only, lower case: 'Who Moved My\xa0Mountain!' -> 'whomovedmymountain'."""
    return re.sub(r"[\W_]+", "", text or "").lower()


def _is_title(text: str, title: str) -> bool:
    """A heading or paragraph that is the novel's title: same letters, or a near-identical wording (one word off)."""
    a, b = _key(text), _key(title)
    return (
        bool(a and b)
        and len(a) <= len(b) * 1.5
        and SequenceMatcher(None, a, b).ratio() >= 0.9
    )


class BloomingTranslationCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://bloomingtranslation.home.blog/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[SearchResult] = []

    # -- listing ------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        if not self._catalog_cache:
            soup = self.get_soup(f"{self.home_url}category/toc/")
            seen: dict[str, Any] = {}
            for a in soup.select("a[href]"):
                url = urljoin(self.home_url, a["href"]).split("?")[0].split("#")[0]
                if not url.startswith(self.home_url) or not _DATED.search(url):
                    continue
                title = a.get_text(" ", strip=True)
                if not title:
                    title = (
                        re.sub(
                            r"^\d{4}/\d{2}/\d{2}/", "", url.split(self.home_url, 1)[1]
                        )
                        .strip("/")
                        .replace("-", " ")
                        .title()
                    )
                if _NOT_NOVEL.search(title) or _NOT_NOVEL.search(url):
                    continue
                seen.setdefault(url, SearchResult(title=title, url=url))
            self._catalog_cache = list(seen.values())
        return self._catalog_cache

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [r for r in self._catalog() if q in r.title.lower()][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title = soup.select_one("h1.entry-title, h1")
        if title is None:
            raise LNException(f"Novel title not found: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        body = soup.select_one(".entry-content")
        if body is None:
            raise LNException(f"Novel content not found: {self.novel_url}")

        cover = body.select_one("img")
        if cover is not None and (cover.get("data-orig-file") or cover.get("src")):
            # src is a resized copy (?w=159&h=223); data-orig-file is the upload itself.
            self.novel_cover = self.absolute_url(
                cover.get("data-orig-file") or cover["src"]
            )

        author, self.translators, self.editors = "", [], []
        paras: list[Any] = []
        for p in body.select("p"):
            t = p.get_text(" ", strip=True)
            if len(t) <= 200:
                for role, name in _FIELD.findall(t):
                    name = name.strip()
                    if role == "Author" and not author:
                        author = name
                    elif role == "Translator" and name not in self.translators:
                        self.translators.append(name)
                    elif role == "Editor" and name not in self.editors:
                        self.editors.append(name)
            if (
                len(t) < 60
                or p.select_one('a[href*="/20"]')
                or _TOC_ROW.search(t)
                or re.match(
                    r"(Translator|Original|Author|Illustrator)", t, re.IGNORECASE
                )
            ):
                continue
            paras.append(t)
        self.novel_synopsis = "\n".join(paras[:6])
        if author:
            self.novel_author = author

        self.volumes = [Volume(id=1)]
        seen = set()
        for a in body.select("a[href]"):
            url = urljoin(self.home_url, a["href"]).split("#")[0]
            title = cast(Tag, a.get_text(" ", strip=True))
            if (
                url in seen
                or not _DATED.search(url)
                or not url.startswith(self.home_url)
                or _NOT_NOVEL.search(title)
            ):
                continue
            seen.add(url)
            self.chapters.append(
                str(
                    Chapter(
                        id=len(self.chapters) + 1, title=title or url, url=url, volume=1
                    )
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"Chapter content not found: {chapter.url}")
        for el in content.find_all(["p", "div"]):
            t = el.get_text(" ", strip=True)
            if len(t) < 120 and _NAV.search(t):
                el.decompose()
        # The running book title is an <h1> repeating the novel's title (the chapter <h2> is left alone).
        title = getattr(self, "novel_title", "")
        for el in content.find_all(["h1", "p"]):
            if _is_title(el.get_text(" ", strip=True), title):
                el.decompose()
        for node in content.find_all(string=_WATERMARK):
            node.replace_with(_WATERMARK.sub("", node))
        return self.cleaner.extract_contents(content)
