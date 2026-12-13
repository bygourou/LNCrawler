import json
import logging
import re
from typing import Any, cast
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_DATA_MARKER = "window.__DATA__ = "
_TRANSLATION_STATUS = {
    "active": NovelStatus.ongoing,
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "frozen": NovelStatus.hiatus,
    "hiatus": NovelStatus.hiatus,
}


def _toc_data(soup: BeautifulSoup) -> dict[str, Any]:
    # Chapter lists are rendered by Vue from an inline JSON blob.
    for script in soup.find_all("script"):
        text = script.string or ""
        start = text.find(_DATA_MARKER)
        if start >= 0:
            try:
                data, _ = json.JSONDecoder().raw_decode(text, start + len(_DATA_MARKER))
            except ValueError:
                return {}
            return cast(dict[str, Any], data)
    return {}


class RanobesComCrawler(Crawler):
    base_url = "https://ranobes.com/"
    language = "ru"

    def initialize(self) -> None:
        # A chapter list is one request per 25 chapters; the site answers 429.
        self.init_executor(ratelimit=1)

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.submit_form_for_soup(
            self.home_url,
            data={"do": "search", "subaction": "search", "story": query},
            headers={"Referer": self.home_url},
        )
        results: list[SearchResult] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if (
                not re.match(r"^https?://ranobes\.com/ranobe/\d+", str(href or ""))
                or href in seen
            ):
                continue
            seen.add(href)
            card = a.find_parent("article") or a.find_parent(class_="story_line") or a
            figure = card.select_one(".cover")
            match = (
                re.search(r"url\((.*?)\)", str(figure.get("style") or ""))
                if figure
                else None
            )
            cover = self.absolute_url(match.group(1).strip("'\"")) if match else None
            results.append(
                SearchResult(title=a.get_text(strip=True), url=href, cover=cover)
            )
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}popular.html")
        results: list[SearchResult] = []
        for a in soup.select(".poplist-items article.popshort h2.title a[href]"):
            results.append(
                SearchResult(
                    title=a.get_text(strip=True),
                    url=self.absolute_url(a["href"]),
                )
            )
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title_tag = soup.select_one('meta[property="og:title"]')
        if isinstance(title_tag, Tag):
            self.novel_title = str(title_tag.get("content") or "").strip()
        if not self.novel_title:
            h1 = soup.select_one("h1")
            self.novel_title = h1.get_text(strip=True) if h1 else ""
        logger.info("Novel title: %s", self.novel_title)

        authors = [a.get_text(strip=True) for a in soup.select('a[href*="/authors/"]')]
        if authors:
            self.novel_author = ", ".join(authors)
        logger.info("Novel author: %s", self.novel_author)

        cover = soup.select_one('meta[property="og:image"]')
        if cover:
            self.novel_cover = str(cover.get("content", "") or "")
        logger.info("Novel cover: %s", self.novel_cover)

        synopsis = soup.select_one('meta[property="og:description"]')
        if synopsis:
            self.novel_synopsis = str(synopsis.get("content", "") or "")
        logger.info("Novel synopsis: %s", self.novel_synopsis)

        # Translation status ("Перевод: Активен"), else the original one.
        status_link = soup.select_one(
            '.r-fullstory-spec a[href*="/tags/status-trs/"]'
        ) or soup.select_one('.r-fullstory-spec a[href*="/tags/status-end/"]')
        self.status = NovelStatus.unknown
        if isinstance(status_link, Tag):
            key = str(status_link.get("href") or "").rstrip("/").split("/")[-1].lower()
            self.status = _TRANSLATION_STATUS.get(key, NovelStatus.unknown)

        genres = [
            a.get_text(strip=True)
            for a in soup.select("#mc-fs-genre .links a")
            if a.get_text(strip=True)
        ]
        if genres:
            self.novel_tags = genres

        subtitle = soup.select_one(".title .subtitle")
        if subtitle:
            self.alternative_titles = [
                t.strip()
                for t in re.split(r"[•]+", subtitle.get_text(strip=True))
                if t.strip()
            ]

        toc_url: str | None = None
        for a in soup.select("a[href]"):
            href = urljoin(self.novel_url, str(a.get("href") or ""))
            if re.match(r"^https?://ranobes\.com/chapters/[^/]+/$", href):
                toc_url = href
                break
        if not toc_url:
            return

        seen: set[str] = set()
        entries: list[tuple[str, str]] = []
        page = 1
        pages_count = 1
        while page <= min(pages_count, 300):
            url = toc_url if page == 1 else f"{toc_url}page/{page}/"
            data = _toc_data(self.get_soup(url))
            pages_count = int(data.get("pages_count") or 1)
            items = data.get("chapters") or []
            if not items:
                break
            added = 0
            for item in items:
                href = urljoin(self.home_url, item.get("link") or "")
                if not href or href in seen:
                    continue
                seen.add(href)
                entries.append(((item.get("title") or "").strip(), href))
                added += 1
            if not added:
                break
            page += 1

        for title, href in reversed(entries):
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=title, url=href)
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])
        title = soup.select_one("h1")
        if title:
            chapter["title"] = title.get_text(strip=True)
        contents = soup.select_one("article .text") or soup.select_one(".text")
        self.cleaner.clean_contents(contents)
        return str(contents)
