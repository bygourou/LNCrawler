"""Yume Neiji's Works (yumeneijiworks.com) - WordPress.com-hosted, human TL.

Catalog: /novels/ lists one TOC post per novel (dated links to each chapter post).
Bodies are plain ``.entry-content``. All free. Index posts are excluded by title.
"""

import logging
import re
from typing import Any, ClassVar
from urllib.parse import urljoin

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)
_NAV = re.compile(r"^\W*(Previous|Prev)\b.*\bNext\b", re.IGNORECASE)
_DATED = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")
_ALIAS = re.compile(r"^https?://yumeineijiworks\.wordpress\.com/")
_NOT_NOVEL = re.compile(r"\bindex\b|glossary|about|contact|character", re.IGNORECASE)
# Credit line some chapters end with (white text in a paragraph); not story text.
_CREDIT = re.compile(r"^\W*This is translated by Yume Neiji\b", re.IGNORECASE)


class YumeNeijiWorksCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://yumeneijiworks.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[SearchResult] = []

    # -- listing ------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        if not self._catalog_cache:
            soup = self.get_soup(f"{self.home_url}novels/")
            seen: dict[str, SearchResult] = {}
            for a in soup.select("a[href]"):
                url = (
                    _ALIAS.sub(self.home_url, urljoin(self.home_url, str(a["href"])))
                    .split("?")[0]
                    .split("#")[0]
                )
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
        if cover is not None and cover.get("src"):
            self.novel_cover = self.absolute_url(cover["src"])

        paras: list[Any] = []
        for p in body.select("p"):
            t = p.get_text(" ", strip=True)
            if (
                len(t) < 60
                or p.select_one('a[href*="/20"]')
                or re.match(
                    r"(Translator|Original|Author|Illustrator)", t, re.IGNORECASE
                )
            ):
                continue
            paras.append(t)
        self.novel_synopsis = "\n".join(paras[:6])

        self.volumes = [Volume(id=1)]
        seen: set[str] = set()
        for a in body.select("a[href]"):
            url = _ALIAS.sub(
                self.home_url, urljoin(self.home_url, str(a["href"]))
            ).split("#")[0]
            if (
                url in seen
                or not _DATED.search(url)
                or not url.startswith(self.home_url)
            ):
                continue
            seen.add(url)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=a.get_text(" ", strip=True) or url,
                    url=url,
                    volume=1,
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"Chapter content not found: {chapter.url}")
        for el in content.find_all(["p", "div"]):
            t = el.get_text(" ", strip=True)
            if len(t) < 120 and _NAV.search(t) or len(t) < 200 and _CREDIT.search(t):
                el.decompose()
        return self.cleaner.extract_contents(content)
