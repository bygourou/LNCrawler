"""Razure (razure.org). WordPress "series" CPT, theme cn-/cr-. Same theme as hoxionia.com.

Catalog: the series listing filtered to Type=Novel (?format=novel), which
excludes manga adaptations and avoids duplicate REST entries. Chapter rows on the series page
(a.cn-chapter-row) with data-premium="1" are timer/coin locked: skipped and
counted. Bodies are in article .cr-full-prose of each chapter page.
"""

import logging
import re
from typing import ClassVar
from urllib.parse import quote_plus

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)


class RazureCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://razure.org/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _listing(self, query: str = "") -> list[SearchResult]:
        """Novel-type series from the site's own Type filter. Pages end at the first empty page."""
        out: list[SearchResult] = []
        seen = set()
        extra = f"&search={quote_plus(query)}" if query else ""
        for page in range(1, 51):
            path = "series/" if page == 1 else f"series/page/{page}/"
            soup = self.get_soup(f"{self.home_url}{path}?format=novel{extra}")
            cards = soup.select("article.wtr-arc-card")
            if not cards:
                break
            for card in cards:
                link = card.select_one("a.wtr-arc-card__hit[href]")
                if link is None or link["href"] in seen:
                    continue
                seen.add(link["href"])
                title = card.select_one(".wtr-arc-card__over-title")
                img = card.select_one("img")
                out.append(
                    str(
                        SearchResult(
                            title=title.get_text(" ", strip=True)
                            if title
                            else (img.get("alt", "") if img else ""),
                            url=link["href"],
                            cover=self.image_url(img) if img else None,
                        )
                        or ""
                    )
                )
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        return self._listing(query)[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._listing()[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        h1 = soup.select_one("h1.cn-novel-title")
        if h1 is None:
            raise LNException(f"No novel title (h1.cn-novel-title) at {self.novel_url}")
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
            # Fall back to the row itself so a row without a title node is kept.
            title = row.select_one(".cn-chapter-title") or row
            for extra in title.select(".cn-row-lock, .cn-unlock-date-pill"):
                extra.extract()
            self.chapters.append(
                str(
                    Chapter(
                        id=len(self.chapters) + 1,
                        volume=1,
                        url=url,
                        title=" ".join(title.get_text(" ", strip=True).split()),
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
