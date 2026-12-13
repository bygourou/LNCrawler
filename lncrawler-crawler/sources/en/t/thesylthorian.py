"""thesylthorian.com — original English web novels by The Sylthorian.

The site runs on Squarespace (not WordPress), so there is no REST API. Each
novel is a page under ``/web-novels-1/<slug>``. That page groups the chapter
links under volume headings, so volumes are read in page order. Chapter text
is in the ``.sqs-html-content`` blocks of ``/latest-chapters/<slug>-N``.

A chapter whose page has no readable text is treated as locked and skipped.
Each skipped chapter is logged. The novel page does not mark locked chapters, so
this can only be seen when the chapter is downloaded.
"""

import logging
import re
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

AUTHOR = "The Sylthorian"
VOLUME_RE = re.compile(r"Volume\s*(\d+)", re.IGNORECASE)
COPYRIGHT_RE = re.compile(r"©\s*Copyright", re.IGNORECASE)
SYNOPSIS_LABEL = "Synopsis:"
TAGS_LABEL = "Tags:"
TAGS_RE = re.compile(r"^Tags:", re.IGNORECASE)
DIMENSIONS_RE = re.compile(r"^(\d+)x(\d+)$")
# Longer side, in px. A cover is never this small; the "es" page shows a
# 389x280 open-book icon instead of a cover.
MIN_COVER_SIDE = 500


def _synopsis_text(soup: BeautifulSoup) -> str:
    """Paragraphs between the "Synopsis:" label and the "Tags:" line."""
    lines: list[str] = []
    inside = False
    for el in soup.find_all(["p", "h3"]):
        if el.name == "h3":
            if inside:
                break  # the first volume heading ends the synopsis
            continue
        text = el.get_text(" ", strip=True)
        if not inside:
            inside = text == SYNOPSIS_LABEL
            continue
        if TAGS_RE.match(text):
            break
        if text:
            lines.append(text)
    return "\n".join(lines)


def _tags(soup: BeautifulSoup) -> list[str]:
    """Comma-separated tags in the paragraph after the "Tags:" label."""
    texts = [el.get_text(" ", strip=True) for el in soup.find_all("p")]
    for i, text in enumerate(texts[:-1]):
        if text == TAGS_LABEL:
            return [t.strip() for t in texts[i + 1].split(",") if t.strip()]
    return []


def _cover_img(soup: BeautifulSoup) -> Tag | None:
    """The book cover: the first large image above the first volume heading."""
    for el in soup.find_all(["img", "h3"]):
        if el.name == "h3":
            if VOLUME_RE.search(el.get_text(" ", strip=True)):
                break
            continue
        m = DIMENSIONS_RE.match(str(el.get("data-image-dimensions") or ""))
        if m and max(int(m.group(1)), int(m.group(2))) >= MIN_COVER_SIDE:
            return el
    return None


class ThesylthorianCrawler(Crawler):
    base_url = "https://thesylthorian.com/"
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _series_links(self) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}web-novels-1")
        results: list[SearchResult] = []
        seen: set[str] = set()
        for a in soup.select('a[href*="/web-novels-1/"]'):
            href = str(a.get("href") or "")
            slug = href.rstrip("/").split("/web-novels-1/")[-1]
            if not slug or "/" in slug or slug in seen:
                continue
            seen.add(slug)
            title = a.get_text(" ", strip=True)
            if not title:
                continue
            results.append(
                SearchResult(title=title, url=f"{self.home_url}web-novels-1/{slug}")
            )
        return results

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        words = [w.lower() for w in query.split() if w]
        return [
            r for r in self._series_links() if all(w in r.title.lower() for w in words)
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._series_links()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        soup = self.get_soup(f"{self.home_url}web-novels-1/{slug}")

        title = soup.select_one("h1, h2")
        if title is None:
            raise LNException(f"No novel page found for slug '{slug}'")
        self.novel_title = title.get_text(" ", strip=True)
        self.novel_author = AUTHOR
        self.novel_synopsis = _synopsis_text(soup)
        self.novel_tags = _tags(soup)
        cover = _cover_img(soup)
        if cover is not None:
            self.novel_cover = self.image_url(cover)

        # Walk headings and chapter links in document order.
        volume_id = 1
        volumes: dict[int, Volume] = {}
        chapter_links: list[tuple[str, str, int]] = []
        for el in soup.select("h1, h2, h3, h4, a[href]"):
            if el.name != "a":
                heading = el.get_text(" ", strip=True)
                m = VOLUME_RE.search(heading)
                if m:
                    volume_id = int(m.group(1))
                    volumes.setdefault(volume_id, Volume(id=volume_id, title=heading))
                continue
            href = str(el.get("href") or "")
            if "/latest-chapters/" not in href or href.rstrip("/").endswith(
                "latest-chapters"
            ):
                continue
            url = self.absolute_url(href)
            if any(url == u for u, _, _ in chapter_links):
                continue
            chapter_links.append((url, el.get_text(" ", strip=True), volume_id))
            volumes.setdefault(
                volume_id, Volume(id=volume_id, title=f"Volume {volume_id}")
            )

        if not chapter_links:
            raise LNException(f"No chapters found on '{slug}'")

        for i, (url, text, vol) in enumerate(chapter_links, start=1):
            self.chapters.append(
                Chapter(id=i, volume=vol, title=text or f"Chapter {i}", url=url)
            )
        self.volumes = [volumes[k] for k in sorted(volumes)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        blocks: list[Tag] = []
        for block in soup.select(".sqs-html-content"):
            text = block.get_text(" ", strip=True)
            if not text or COPYRIGHT_RE.search(text):
                continue
            blocks.append(block)

        if not blocks:
            logger.info("Skipped locked or empty chapter: %s", chapter.url)
            raise LockedChapter(f"Locked or empty chapter: {chapter.url}")

        body = "".join(str(b) for b in blocks)
        return self.cleaner.extract_contents(self.make_soup(body))
