import logging  # noqa: I001 -- see code
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, SearchResult
from bs4 import Tag

logger = logging.getLogger(__name__)


class DMTranslations(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://dmtranslationscn.com/",
    ]

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(f"{self.base_url[0]}/novels/")
        query = query.lower()
        results, seen = [], set()
        for a in soup.select("a[href]"):
            title = a.text.strip()
            path = urlparse(str(a["href"])).path
            if not title or path.count("/") != 2 or path == "/novels/":
                continue
            if query not in title.lower():
                continue
            url = self.absolute_url(a["href"])
            key = urlparse(url).path.rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            results.append(SearchResult(title=title, url=url))
        return results[:10]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        soup = self.get_soup(self.absolute_url("/novels/"))
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            title = a.get_text(strip=True)
            path = urlparse(str(a["href"])).path
            if not title or path.count("/") != 2 or path == "/novels/":
                continue
            url = self.absolute_url(a["href"])
            key = urlparse(url).path.rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            results.append(SearchResult(title=title, url=url))
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        logger.debug("Visiting %s", self.novel_url)
        soup = self.get_soup(self.novel_url)

        possible_title = soup.select_one(".entry-title")
        assert possible_title, "No novel title"  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        self.novel_title = possible_title.text.strip()
        logger.info("Novel title: %s", self.novel_title)

        possible_image = soup.select_one("div.entry-content p img")
        if possible_image:
            self.novel_cover = self.absolute_url(possible_image["src"])
        logger.info("Novel cover: %s", self.novel_cover)

        # The novel page names no author; the site only credits its own translation group.
        logger.info("Novel author: %s", self.novel_author)

        content = soup.find("div", {"class": "entry-content"})
        synopsis: list[Any] = []
        if content:
            # The "Synopsis:" label is bold on some novels and plain text on others.
            marker = content.find(
                string=lambda t: (
                    t is not None and t.strip().rstrip(":").strip() == "Synopsis"
                )
            )
            node = (marker.find_parent("p") or marker.parent) if marker else None
            if node is not None:
                for sib in node.find_next_siblings():
                    if sib.name != "p":
                        continue
                    if sib.find("strong"):
                        break
                    text = sib.get_text(" ", strip=True)
                    if text:
                        synopsis.append(text)
        self.novel_synopsis = "\n".join(synopsis)
        logger.info("Novel synopsis: %s", self.novel_synopsis)

        chapters = content.find_all("a") if content else []
        seen_urls = set()

        for a in chapters:
            url = self.absolute_url(a["href"])
            if url in seen_urls:
                continue
            seen_urls.add(url)
            chap_id = len(self.chapters) + 1
            self.chapters.append(
                Chapter(
                    id=chap_id, url=url, title=a.text.strip() or (f"Chapter {chap_id}")
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])

        body_parts = cast(Tag, soup.select_one("div.entry-content"))

        for content in body_parts.select("p"):
            for bad in ["Translator- DM", "Previous Chapter", "Next Chapter"]:
                if bad in content.text:
                    content.extract()

        return self.cleaner.extract_contents(body_parts)
