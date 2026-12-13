import logging
import re
from typing import cast

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, SearchResult

logger = logging.getLogger(__name__)


class BiXianGeCrawler(Crawler):
    base_url = "https://www.bixiange.top/"
    language = "zh"

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.submit_form_for_soup(
            self.absolute_url("/e/search/indexpage.php"),
            data={
                "keyboard": query.encode("gb2312", "ignore"),
                "show": "title",
                "classid": "0",
            },
            headers={"Referer": self.home_url},
            encoding="gb18030",
        )
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            title = a.get_text(strip=True)
            if not title or href in seen:
                continue
            if not re.match(r"^/[a-z0-9]+/\d+$", str(href or "")):
                continue
            seen.add(href)
            li = a.find_parent("li")
            cover = li.select_one(".cover img") if li else None
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(href),
                    cover=self.image_url(cover),
                )
            )
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        page = 1
        while len(results) < offset + limit:
            path = "/sort/" if page == 1 else f"/sort/index_{page}.html"
            soup = self.get_soup(self.absolute_url(path), encoding="gb18030")
            items = soup.select(".list li .title a[href]")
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
            if page > 100:
                break
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url, encoding="gb18030")

        h1 = cast(Tag, soup.select_one("h1"))
        self.novel_title = re.sub(
            r"[（(].*?[)）]\s*$", "", h1.get_text(strip=True)
        ).strip()
        logger.info("Novel title: %s", self.novel_title)

        author = re.search(
            r"作者[:：]\s*([^_|，,]+)",
            (soup.title.get_text(strip=True) if soup.title else ""),
        )
        if author:
            self.novel_author = author.group(1).strip()
        logger.info("Novel author: %s", self.novel_author)

        cover = soup.select_one(".info-left .cover img")
        if cover:
            self.novel_cover = self.absolute_url(cover.get("src") or "")

        synopsis = soup.select_one(".descInfo")
        if synopsis:
            self.novel_synopsis = self.cleaner.extract_contents(synopsis)

        categories = [
            a.get_text(strip=True)
            for a in soup.select(".sNav a")
            if re.match(r"^/[a-z0-9]+/$", str(a.get("href", "") or ""))
        ]
        if categories:
            self.novel_tags = categories

        # chapters are /<section>/<novel id>/<n>.html or /<section>/<novel id>/index/<n>.html;
        # the "在线阅读" button also points to chapter 1. Novel URLs come as /<section>/<id>.html
        # or /<section>/<id> (search and browse).
        book = re.search(r"/([a-z0-9]+)/(\d+)(?:\.html)?$", self.novel_url)
        seen = set()
        for a in soup.select("a[href]"):
            href = a["href"]
            title = a.get_text(strip=True)
            if not book or not title or title == "在线阅读" or href in seen:
                continue
            if not re.match(
                rf"^/{book.group(1)}/{book.group(2)}/(?:index/)?\d+\.html$", str(href)
            ):
                continue
            seen.add(href)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1, title=title, url=self.absolute_url(href)
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"], encoding="gb18030")
        contents = soup.select_one("#mycontent") or soup.select_one(".content")
        assert contents is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        # the site puts empty <p></p> spacers between paragraphs
        for p in contents.select("p"):
            if not p.get_text(strip=True):
                p.decompose()
        self.cleaner.clean_contents(contents)
        return str(contents)
