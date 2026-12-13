import json
import logging
import re
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup
from PIL import Image

from lncrawl.core.crawler import Crawler
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

search_url = "%ssearch?q=%s"


class MangaBuddyCrawler(Crawler):
    has_manga = True
    base_url: ClassVar[str | list[str]] = ["https://comizy.io/"]

    @staticmethod
    def __next_data(soup: BeautifulSoup) -> dict[str, Any]:
        tag = soup.find("script", id="__NEXT_DATA__")
        if not tag or not tag.string:
            return {}
        return cast(
            dict[str, Any], json.loads(tag.string).get("props", {}).get("pageProps", {})
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        query = query.lower().replace(" ", "+")
        soup = self.get_soup(search_url % (self.home_url, query))
        page = self.__next_data(soup)

        results: list[SearchResult] = []
        for book in page.get("ssrItems") or []:
            results.append(
                SearchResult(
                    title=book["name"].strip(),
                    url=self.absolute_url(book["url"]),
                    cover=self.absolute_url(book.get("cover")),
                )
            )

        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        page = 1
        while len(results) < offset + limit:
            soup = self.get_soup(f"{self.home_url}popular?page={page}")
            items = self.__next_data(soup).get("items") or []
            if not items:
                break
            for item in items:
                results.append(
                    SearchResult(
                        title=item["name"].strip(),
                        url=self.absolute_url(item["url"]),
                    )
                )
            page += 1
            if page > 40:
                break
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        page = self.__next_data(soup)
        manga = page.get("initialManga") or {}

        self.novel_title = manga.get("name", "").strip()
        logger.info("Novel title: %s", self.novel_title)

        cover = manga.get("cover")
        if cover:
            self.novel_cover = self.absolute_url(cover)
        logger.info("Novel cover: %s", self.novel_cover)

        self.novel_author = ", ".join(
            [a["name"].strip() for a in manga.get("authors") or []]
        )
        logger.info("Novel author: %s", self.novel_author)

        # The summary ends with store links ("[Original Webtoon](...)",
        # "Official Translations"), which are not part of the blurb.
        summary = manga.get("summary") or ""
        self.novel_synopsis = re.split(
            r"\n\s*(?:\[Original |\*\*Official Translations)", summary, maxsplit=1
        )[0].strip()

        self.status = (
            parse_status(str(manga.get("status") or "").strip().lower())
            or NovelStatus.unknown
        )
        self.is_adult = bool(manga.get("isAdult"))

        self.novel_tags = [g["name"].strip() for g in manga.get("genres") or []]

        self.alternative_titles = [
            a["name"].strip()
            for a in manga.get("altNames") or []
            if a.get("name") and a["name"].strip() != self.novel_title
        ]

        chapters = manga.get("chapters") or []
        if manga.get("id"):
            api_url = page.get("siteConfig", {}).get("apiUrl")
            data = self.get_json(
                f"{api_url}/titles/{manga['id']}/chapters?cv={manga.get('cv', '')}"
            )
            chapters = (data.get("data") or {}).get("chapters") or chapters

        for chapter in reversed(chapters):
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=chapter["name"].strip(),
                    url=self.absolute_url(chapter["url"]),
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])
        page = self.__next_data(soup)
        images = (page.get("initialChapter") or {}).get("images") or []

        image_urls = [f'<img src="{img}">' for img in images]

        return "<p>" + "</p><p>".join(image_urls) + "</p>"

    def download_image(
        self, url: str, headers: Any = None, **kwargs: Any
    ) -> Image.Image:
        return super().download_image(
            url,
            headers={
                "referer": self.home_url,
                "accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            },
        )
