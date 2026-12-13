import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)


class NovgoCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://novgo.net/",
        "https://allnovelfull.com/",
    ]
    language = "en"
    version = 2

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}search?keyword={quote_plus(query)}")
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            if not re.match(r"^/[a-z0-9\-]+\.html$", str(href or "")):
                continue
            url = self.absolute_url(href)
            title = a.get_text(" ", strip=True)
            if not title or url in seen:
                continue
            seen.add(url)
            card = a.find_parent(class_="li")
            cover = self.image_url(card.select_one(".pic img")) if card else None
            results.append(SearchResult(title=title, url=url, cover=cover))
        return results[:20]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        page = 1
        while len(results) < offset + limit:
            soup = self.get_soup(f"{self.home_url}most-popular?page={page}")
            items = soup.select(".col-truyen-main .li-row .tit a[href]")
            if not items:
                break
            for a in items:
                results.append(
                    SearchResult(
                        title=a.get_text(strip=True),
                        url=self.absolute_url(a["href"]),
                    )
                )
            page += 1
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title = soup.select_one(".m-desc .tit") or soup.select_one("h1")
        if title:
            self.novel_title = title.get_text(strip=True)
        logger.info("Novel title: %s", self.novel_title)

        cover = soup.select_one(".m-imgtxt .pic img") or soup.select_one(
            ".m-imgtxt img"
        )
        if cover:
            self.novel_cover = self.absolute_url(
                cover.get("src") or cover.get("data-src")
            )
        logger.info("Novel cover: %s", self.novel_cover)

        author = soup.select_one(".m-info a[href*='/author/']")
        if author:
            self.novel_author = author.get_text(strip=True)
        logger.info("Novel author: %s", self.novel_author)

        synopsis = soup.select_one(".m-desc .txt")
        if synopsis:
            self.novel_synopsis = self.cleaner.extract_contents(synopsis)
        logger.info("Novel synopsis: %s", self.novel_synopsis)

        self.genres = [
            a.get_text(strip=True)
            for a in soup.select(".m-imgtxt .txt a[href*='/genre/']")
            if a.get_text(strip=True)
        ]
        logger.info("Novel genres: %s", self.genres)
        self.is_adult = "Adult" in self.genres

        status = soup.select_one(".m-imgtxt .txt span[title='Status']")
        if status and status.parent:
            value = status.parent.get_text(" ", strip=True).lower()
            if "completed" in value:
                self.status = NovelStatus.completed
            elif "hiatus" in value:
                self.status = NovelStatus.hiatus
            elif "ongoing" in value:
                self.status = NovelStatus.ongoing

        last_page = 1
        for a in soup.select('a[href*="page="]'):
            match = re.search(r"page=(\d+)", str(a.get("href", "") or ""))
            if match:
                last_page = max(last_page, int(match.group(1)))

        found: dict[str, Any] = {}
        for page in range(1, last_page + 1):
            page_soup = (
                soup
                if page == 1
                else self.get_soup(self.novel_url, params={"page": page})
            )
            for a in page_soup.select('a.con[href*="/chapter-"]'):
                url = self.absolute_url(a["href"])
                if url not in found:
                    title = str(a.get("title") or a.get_text(" ", strip=True) or "")
                    assert title is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
                    title = cast(Tag, " ".join(title.replace("\u200b", "").split()))
                    found[url] = re.sub(r"^Chapter\s*[–-]\s*(\d)", r"Chapter \1", title)

        # The number comes from the title: decimal chapters (392.1) have
        # "3921" in their URL.
        def order(item: Any) -> float:
            match = re.match(r"Chapter (\d+(?:\.\d+)?)", item[1])
            return float(match.group(1)) if match else float("inf")

        for index, (url, title) in enumerate(sorted(found.items(), key=order)):
            # "Chapter 2165 (END) - Title" -> "Chapter 2165 (END): Title"
            title = cast(
                Tag, re.sub(r"^(Chapter \d+(?:\.\d+)?(?: \(END\))?) - ", r"\1: ", title)
            )
            self.chapters.append(str(Chapter(id=index + 1, title=title, url=url)))

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])
        # .m-read also holds the reader settings, navigation and comments
        contents = (
            soup.select_one(".fwn-reader-txt")
            or soup.select_one(".m-read")
            or soup.select_one("main")
        )
        return self.cleaner.extract_contents(contents)
