"""Hoxionia (hoxionia.com). WordPress "series" CPT, theme cn-/cr- Same theme as razure.org.

Catalog: REST /wp-json/wp/v2/series. Chapter rows on the series page
(a.cn-chapter-row) with data-premium="1" are timer/coin locked: skipped and
counted. Bodies are in article .cr-full-prose of each chapter page.
"""

import logging  # noqa: I001 -- see code
import re
from html import unescape
from typing import Any, ClassVar, cast

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from bs4 import Tag

logger = logging.getLogger(__name__)


class HoxioniaCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://hoxionia.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _series(self, query: str = "") -> list[dict[str, Any]]:
        out: list[Any] = []
        for page in range(1, 11):
            data = self.get_json(
                f"{self.home_url}wp-json/wp/v2/series?per_page=100&page={page}"
                f"&_fields=slug,link,title{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    def _result(self, s: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(s["title"]["rendered"]).strip(), url=s["link"]
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        return [self._result(s) for s in self._series(f"&search={query}")][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(s) for s in self._series()][offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        h1 = cast(Tag, soup.select_one("h1.cn-novel-title"))
        for badge in h1.select(".cn-format-badge"):
            badge.extract()
        self.novel_title = h1.get_text(" ", strip=True)

        raw = soup.select_one(".cn-novel-raw-title")
        if raw:
            self.alternative_titles = [raw.get_text(" ", strip=True)]
        cover = soup.select_one(".cn-series-cover-img")
        self.novel_cover = self.image_url(cover) if cover else None

        for item in soup.select(".cn-meta-item"):
            label = item.select_one(".cn-meta-label")
            if not label:
                continue
            key = (
                re.sub(r"[^A-Za-z ]", "", label.get_text(" ", strip=True))
                .strip()
                .lower()
            )
            value = item.get_text(" ", strip=True)[
                len(label.get_text(" ", strip=True)) :
            ].strip()
            if not value:
                continue
            if key == "author":
                self.novel_author = value
            elif key == "serialization":
                self.original_publisher = value
            elif key == "status":
                self.status = self._status(value)

        syn = soup.select_one(".cn-synopsis-content")
        if syn:
            self.novel_synopsis = "\n".join(
                p.get_text(" ", strip=True)
                for p in syn.select("p")
                if p.get_text(strip=True)
            ) or syn.get_text(" ", strip=True)
        self.novel_tags = [
            a.get_text(strip=True) for a in soup.select(".cn-genres-pills a")
        ]

        locked = 0
        seen = set()
        for row in soup.select("a.cn-chapter-row"):
            url = row.get("href")
            if row.get("data-premium") == "1":
                locked += 1
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            title = cast(Tag, row.select_one(".cn-chapter-title"))
            for extra in title.select(".cn-row-lock, .cn-unlock-date-pill"):
                extra.extract()
            self.chapters.append(
                str(
                    Chapter(
                        id=len(self.chapters) + 1,
                        volume=1,
                        url=url,
                        title=title.get_text(" ", strip=True),
                    )
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        self.volumes = [Volume(id=1)]

    @staticmethod
    def _status(text: str) -> NovelStatus:
        t = text.lower()
        if "complet" in t:
            return NovelStatus.completed
        if "ongoing" in t:
            return NovelStatus.ongoing
        if "hiatus" in t:
            return NovelStatus.hiatus
        return NovelStatus.unknown

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("article .cr-full-prose")
        if body is None or soup.select_one(".cr-premium-card"):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(body)
