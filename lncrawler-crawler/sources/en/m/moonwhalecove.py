"""moonwhalecove.com — Laravel + Alpine reader ("cove" theme), English fan translations.

Story pages server-render the whole chapter list (one ``div.chapter-row`` per
chapter), so one request gives the table of contents. Advance chapters carry a
``span.chapter-lock`` badge ("Free on <date>" / "5 Shells") and are skipped and
counted. Bodies are plain ``<p>`` blocks inside ``article.rv-sheet``. No login.

Browse uses ``/stories?page=N`` (18 per page, default order); search uses
``/stories?q=``.
"""

import logging
from typing import ClassVar, cast
from urllib.parse import quote

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

PAGE_CAP = 30  # 18 stories per listing page; 155 stories at triage time
SEARCH_PAGE_CAP = 3

_STATUS = {
    "completed": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
}


class MoonWhaleCoveCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://moonwhalecove.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        results: list[SearchResult] = []
        for card in soup.select("article.story-row"):
            link = card.select_one("a.story-row__title")
            if not isinstance(link, Tag) or not link.get("href"):
                continue
            by = card.select_one("p.story-row__by")
            img = card.select_one("a.story-row__cover img")
            cover = img.get("src") if isinstance(img, Tag) else None
            results.append(
                SearchResult(
                    title=link.get_text(" ", strip=True),
                    url=self.absolute_url(link["href"]),
                    info=" ".join(by.get_text(" ").split()) if by else None,
                    cover=self.absolute_url(cover) if cover else None,
                )
            )
        return results

    def search_novel(self, query: str) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        for page in range(1, SEARCH_PAGE_CAP + 1):
            url = f"{self.home_url}stories?q={quote(query)}&page={page}"
            cards = [c for c in self._cards(self.get_soup(url)) if c.url not in seen]
            if not cards:
                break
            for c in cards:
                seen.add(c.url)
            results.extend(cards)
        return results[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        page = 1
        while len(results) < offset + limit and page <= PAGE_CAP:
            cards = [
                c
                for c in self._cards(
                    self.get_soup(f"{self.home_url}stories?page={page}")
                )
                if c.url not in seen
            ]
            if not cards:
                break
            for c in cards:
                seen.add(c.url)
            results.extend(cards)
            page += 1
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title = soup.select_one("#story-title")
        self.novel_title = title.get_text(" ", strip=True) if title else ""

        cover = soup.select_one(".story-cover img")
        if isinstance(cover, Tag) and cover.get("src"):
            self.novel_cover = self.absolute_url(cover["src"])

        # "Author · Translated by Translator"; the byline omits the second part when there is none.
        by = soup.select_one("p.story-info__by")
        byline = " ".join(by.get_text(" ").split()) if by else ""
        author, _, translator = byline.partition(" · Translated by ")
        self.novel_author = author.strip()
        self.translators = [translator.strip()] if translator.strip() else []

        status = soup.select_one(".story-status")
        word = status.get_text(" ", strip=True).lstrip("✦ ").lower() if status else ""
        self.status = _STATUS.get(word, NovelStatus.unknown)

        rating = cast(Tag, soup.select_one(".story-age-rating"))
        self.is_adult = bool(rating) and rating.get_text(strip=True).lower() in (
            "mature",
            "adult",
        )

        self.novel_tags = [
            a.get_text(strip=True) for a in soup.select(".story-info__genres a")
        ]
        self.novel_synopsis = "\n\n".join(
            p.get_text(" ", strip=True)
            for p in soup.select(".synopsis-body p")
            if p.get_text(strip=True)
        )

        chapters: list[Chapter] = []
        seen = set()
        locked = 0
        for row in soup.select("div.chapter-row"):
            link = row.select_one("a.chapter-row__link")
            if not isinstance(link, Tag) or not link.get("href"):
                continue
            url = self.absolute_url(link["href"])
            if url in seen:
                continue
            seen.add(url)
            if row.select_one(".chapter-lock"):
                locked += 1
                continue
            name = row.select_one(".chapter-row__title")
            chapters.append(
                Chapter(
                    id=len(chapters) + 1,
                    url=url,
                    title=name.get_text(" ", strip=True) if name else "",
                )
            )
        logger.info(
            "moonwhalecove: %d free chapters, %d locked advance chapters skipped",
            len(chapters),
            locked,
        )
        self.chapters = chapters

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        article = soup.select_one("article.rv-sheet")
        if not isinstance(article, Tag):
            return ""
        paras = [
            p
            for p in article.find_all("p")
            if not p.find_parent(class_="ad-native-banner")
        ]
        return "".join(str(p) for p in paras)
