import logging
import re
from typing import ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, SearchResult

logger = logging.getLogger(__name__)


class IsotlsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://isotls.com/",
        "https://www.isotls.com/",
    ]

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(f"{self.base_url[0]}/novels/")
        query = query.lower()
        results: list[SearchResult] = []
        for a in soup.select("a[href]"):
            href = str(a["href"]).split("?")[0]
            if not re.match(r"^/novel/[0-9a-f]+/?$", href):
                continue
            title = a.text.strip()
            if title and query in title.lower():
                results.append(
                    {
                        "title": title,
                        "url": self.absolute_url(href),
                        "cover": self.image_url(a.select_one("img")),
                    }
                )
        return results[:10]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}novels/")
        results: list[SearchResult] = []
        for a in soup.select("a[href]"):
            href = str(a["href"]).split("?")[0]
            if not re.match(r"^/novel/[0-9a-f]+/?$", href):
                continue
            title = a.text.strip()
            if not title:
                continue
            results.append(SearchResult(title=title, url=self.absolute_url(href)))
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        possible_cover = soup.select_one("img.novel-cover") or soup.select_one(
            'meta[property="og:image"]'
        )
        if possible_cover:
            self.novel_cover = self.absolute_url(
                possible_cover.get("src") or possible_cover.get("content")
            )

        possible_title = soup.select_one('meta[property="og:title"]')
        assert possible_title, "No novel title"  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        self.novel_title = possible_title["content"]

        possible_novel_author = soup.select_one('meta[name="twitter:data1"]')
        if possible_novel_author:
            self.novel_author = possible_novel_author["content"]

        synopsis = soup.select_one("#synopsis .flow-md") or soup.select_one("#synopsis")
        if synopsis:
            self.novel_synopsis = self.cleaner.extract_contents(synopsis)

        for a in soup.select("main section:nth-child(3) nav ul li a"):
            chap_id = len(self.chapters) + 1
            title = a.text.strip()
            prefix = f"{self.novel_title} - "
            title = title.removeprefix(prefix)
            self.chapters.append(
                {
                    "id": chap_id,
                    "title": title,
                    "url": self.absolute_url(a["href"]),
                }
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])
        contents = soup.select_one("div.content")
        return self.cleaner.extract_contents(contents)
