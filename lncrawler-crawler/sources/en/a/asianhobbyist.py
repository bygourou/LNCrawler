import html
import logging
import re
from typing import Any, ClassVar

from bs4 import Tag

from lncrawl.core import body_migrations
from lncrawl.core.crawler import Crawler
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

# Scan running heads ("Kampfer – Volume 4") copied into the chapter text from
# the printed book.
_SCAN_LINE_RE = re.compile(r"^.{1,80}\s[–-]\sVolume\s\d+(?:\.\d+)?$")

# Page numbers copied from the printed book. Only dropped as the first or last
# paragraph of a chapter, so dialogue such as "7" or "1984" is kept.
_PAGE_NUMBER_RE = re.compile(r"^\d{1,4}$")

# Labelled lines of the series description that are not part of the blurb.
_META_LINE_RE = re.compile(
    r"^(?:Author|Illustrator|Status|Type|Genres?|Tags?)\s*:", re.IGNORECASE
)


def _drop_scan_noise(root: Any) -> None:
    paragraphs = root.select("p")
    for index, p in enumerate(paragraphs):
        text = p.get_text(" ", strip=True)
        is_edge = index in (0, len(paragraphs) - 1)
        if _SCAN_LINE_RE.match(text) or (is_edge and _PAGE_NUMBER_RE.match(text)):
            p.decompose()


def _synopsis_html(text: str) -> str:
    blurb = re.split(r"\bTags\s*:", text, maxsplit=1)[0]
    if re.search(r"\bSynopsis\s*:", blurb):
        blurb = re.split(r"\bSynopsis\s*:", blurb, maxsplit=1)[1]
    lines = [
        line.strip()
        for line in blurb.split("\n")
        if line.strip() and not _META_LINE_RE.match(line.strip())
    ]
    if lines and re.match(r"^The Synopsis is\s*:?$", lines[0], re.IGNORECASE):
        lines = lines[1:]
    return "".join(f"<p>{html.escape(line, quote=False)}</p>" for line in lines)


class AsianHobbyistCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://www.asianhobbyist.com/"]
    language = "en"
    version = 2
    body_migrations: ClassVar[dict[int, str]] = {2: "_migrate_v2"}

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(self.home_url, params={"s": query})
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select('a[href*="/series/"]'):
            href = a.get("href", "")
            if not re.match(r"^https?://[^/]+/series/[^/]+/?$", str(href or "")):
                continue
            url = self.absolute_url(href)
            title = a.get_text(" ", strip=True)
            if not title or url in seen:
                continue
            seen.add(url)
            card = a.find_parent(class_="vote-novel") or a.find_parent("li")
            cover = self.image_url(card.select_one("img") if card else None)
            results.append(SearchResult(title=title, url=url, cover=cover))
        return results[:20]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        soup = self.get_soup(self.absolute_url("/ranking/"))
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href*='/series/']"):
            title = a.get_text(" ", strip=True)
            if not title:
                continue
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)
            results.append(SearchResult(title=title, url=url))
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title = soup.select_one(".entry-title") or soup.select_one("h1")
        if title:
            self.novel_title = title.get_text(strip=True)
        logger.info("Novel title: %s", self.novel_title)

        cover = soup.select_one(".thumb img") or soup.select_one(".background img")
        if cover:
            self.novel_cover = self.absolute_url(
                cover.get("data-src") or cover.get("src")
            )
        logger.info("Novel cover: %s", self.novel_cover)

        description = soup.select_one(".description")
        if description:
            text = description.get_text("\n", strip=True)

            author = re.search(r"\bAuthor\s*:\s*([^\n]+)", text)
            if author:
                self.novel_author = author.group(1).strip()

            edition = re.search(
                r"\bType\s*:\s*([^\n]*?)[ \t]*(?:Genres\s*:|$)", text, re.MULTILINE
            )
            if edition and edition.group(1).strip():
                self.novel_edition = edition.group(1).strip()

            status = re.search(r"\bStatus\s*:\s*([^\n]+)", text)
            if status:
                self.status = (
                    parse_status(status.group(1).strip().lower()) or NovelStatus.unknown
                )

            self.novel_synopsis = _synopsis_html(text)

            genres = re.search(
                r"\bGenres\s*:\s*([^\n]*?)[ \t]*(?:\bSynopsis\s*:|$)",
                text,
                re.MULTILINE,
            )
            if genres:
                self.genres = [
                    tag.strip() for tag in genres.group(1).split(",") if tag.strip()
                ]
            tags = re.search(r"\bTags\s*:\s*([^\n]+)", text)
            if tags:
                self.novel_tags = [
                    tag.strip() for tag in tags.group(1).split(",") if tag.strip()
                ]
        logger.info("Novel author: %s", self.novel_author)

        # The chapter table lists every chapter, even when a chapter URL does
        # not share the series slug.
        links: list[Tag] = list(soup.select(".tableBody a[href]"))
        if not links:
            slug = self.novel_url.rstrip("/").split("/")[-1]
            pattern = re.compile(rf"^https?://[^/]+/{re.escape(slug)}/[^/]+/?$")
            links = [
                a
                for a in soup.select("a[href]")
                if pattern.match(str(a.get("href", "") or ""))
            ]

        chapters: dict[str, Any] = {}
        for a in links:
            href = a.get("href", "")
            link_text = a.get_text(" ", strip=True)
            if not link_text or link_text.lower().startswith("read "):
                continue
            chapters[self.absolute_url(href)] = link_text

        for index, url in enumerate(chapters):
            self.chapters.append(Chapter(id=index + 1, title=chapters[url], url=url))

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])
        contents = soup.select_one(".entry-content") or soup.select_one("article")
        if contents is not None:
            _drop_scan_noise(contents)
        return self.cleaner.extract_contents(contents)

    def _migrate_v2(self, body: str, chapter: Chapter) -> str:
        soup = body_migrations.parse(body)
        # The cleaner drops empty paragraphs, so a stored end may not be the page's end.
        ends = soup.select("p")[:1] + soup.select("p")[-1:]
        if any(_PAGE_NUMBER_RE.match(p.get_text(" ", strip=True)) for p in ends):
            return ""
        _drop_scan_noise(soup)
        return str(soup)
