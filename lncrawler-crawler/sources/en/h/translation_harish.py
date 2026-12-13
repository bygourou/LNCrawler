"""Translation Harish (translation.harish.id) — fan translations of web novels.

Custom PHP site with server-rendered HTML:

    /                      catalog of all novels (10 cards, one request)
    /webnovel/<slug>       novel page; full chapter list in #chapterList
    /webnovel/<slug>/<n>-<title>   chapter body in #content

Chapter rows are newest first. Rows marked with a "*" (early access) have no
link and are skipped; the log records how many were skipped. The site has no
search endpoint, so search filters the home-page catalog by title.
"""

import logging
import re
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

_BASE = "https://translation.harish.id/"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class TranslationHarishCrawler(Crawler):
    base_url: ClassVar[list[Any]] = [_BASE]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog: list[SearchResult] | None = None

    def _load_catalog(self) -> list[SearchResult]:
        if self._catalog is not None:
            return self._catalog
        soup = self.get_soup(_BASE)
        results: list[SearchResult] = []
        seen = set()
        for link in soup.select('h4 a[href^="/webnovel/"]'):
            href = link.get("href") or ""
            if not re.fullmatch(r"/webnovel/[^/]+", str(href)):
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)

            card = link.find_parent("div", class_="content") or link.parent
            author = ""
            latest = ""
            if isinstance(card, Tag):
                author_div = card.select_one("div.col-sm.small")
                if author_div:
                    author = _clean(author_div.get_text(" "))
                latest_span = card.find("span", title="Early access only")
                if latest_span:
                    latest = _clean(latest_span.get_text(" ")).split(" ")[0]
            info_parts: list[Any] = []
            if author:
                info_parts.append(author)
            if latest:
                info_parts.append(f"Latest: {latest}")
            results.append(
                SearchResult(
                    title=_clean(link.get_text(" ")),
                    url=url,
                    info=" · ".join(info_parts) or None,
                )
            )
        if not results:
            raise ValueError("Catalog is empty; the home page layout may have changed")
        self._catalog = results
        return results

    def search_novel(self, query: str) -> list[SearchResult]:
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        if not words:
            return []
        return [
            item
            for item in self._load_catalog()
            if all(w in item.title.lower() for w in words)
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        return self._load_catalog()[offset : offset + limit]

    def read_novel_info(self) -> None:
        self.novel_edition = ""
        soup = self.get_soup(self.novel_url)

        title = soup.select_one("h1")
        if not title:
            raise ValueError(f"Novel page has no title: {self.novel_url!r}")
        self.novel_title = _clean(title.get_text(" "))

        alt: list[str] = []
        publisher = None
        author = ""
        for label in soup.find_all("div", class_="h6"):
            text = _clean(label.get_text(" "))
            if text == "Author:":
                value = label.find_next_sibling("div")
                author = _clean(value.get_text(" ")) if value else ""
            elif text == "Original Posts (Raw):":
                value = label.find_next_sibling("div")
                if value:
                    alt.append(_clean(value.get_text(" ")))
                    if value.find("a", href=re.compile(r"ncode\.syosetu\.com")):
                        publisher = "Syosetu"
            elif text == "Alternative Title(s):":
                sib = label.find_next_sibling()
                while isinstance(sib, Tag) and "small" in (sib.get("class") or []):
                    alt.append(_clean(sib.get_text(" ")))
                    sib = sib.find_next_sibling()
        self.novel_author = author
        self.alternative_titles = [t for t in dict.fromkeys(alt) if t]
        self.original_publisher = publisher

        # The blurb is the first plain block in #content that is not a labelled field.
        content = soup.select_one("#content")
        if isinstance(content, Tag):
            for block in content.find_all("div", class_="mb-3", recursive=False):
                lines = [_clean(x) for x in block.get_text("\n").split("\n")]
                lines = [x for x in lines if x]
                if not lines or re.match(
                    r"(Author:|Original Posts|Alternative Title|Latest)", lines[0]
                ):
                    continue
                self.novel_synopsis = "".join(f"<p>{x}</p>" for x in lines)
                break

        # The cover shown on the page is the Ko-fi logo, a site placeholder.
        self.novel_cover = None
        self.genres = []
        self.tags = []
        self.novel_tags = []

        self._list_chapters(soup)

    def _list_chapters(self, soup: BeautifulSoup) -> None:
        rows = soup.select("#chapterList .chapter-item")
        locked = 0
        stray = 0
        chapters: list[Chapter] = []
        seen_urls = set()
        for row in reversed(rows):  # site lists newest first
            link = row.find("a", href=True)
            if link is None:
                locked += 1
                continue
            # The list ends with an "Oldest Chapter" placeholder row labelled
            # "Chapter CHAPTER" that repeats an earlier chapter as "246: ...".
            # Real rows read "Chapter <number>"; anything else is not a chapter.
            label_el = row.select_one(".text-light")
            label = _clean(label_el.get_text(" ")) if label_el else ""
            if not re.match(r"Chapter\s+\d", label):
                stray += 1
                continue
            url = self.absolute_url(link["href"])
            if url in seen_urls:
                continue
            seen_urls.add(url)
            label_tag = cast(Tag, row.select_one(".link-text"))
            title = _clean((label_tag or link).get_text(" "))
            chapters.append(
                Chapter(id=len(chapters) + 1, url=url, title=title, volume=1)
            )

        self.chapters = chapters
        if chapters:
            self.volumes = [Volume(id=1, title="Volume 1")]
        if locked:
            logger.info("Skipped %d early-access chapters", locked)
        if stray:
            logger.info("Skipped %d placeholder row(s) without a chapter number", stray)
        logger.info("Found %d free chapters", len(chapters))

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("#content")
        if not isinstance(body, Tag):
            return ""
        return self.cleaner.extract_contents(body)
