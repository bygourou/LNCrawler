"""NHV Novels (nhvnovels.com) - Blogus theme (WordPress), Chinese web novels, English TL.

Catalog: /novels/ (all novels on one page). Novel page lists every chapter as
``.chapter-item[data-type=free|premium]``. Bodies: ``wp/v2/chapter?slug=``.
Paywall is per novel: premium chapters are skipped and counted; most novels are free.
"""

import json
import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)
_MAX_PAGES = 5
_LOCKED_RE = re.compile(r"Premium Content|Login to access this content", re.IGNORECASE)


def _status(text: str) -> NovelStatus:
    t = (text or "").lower()
    if "complete" in t:
        return NovelStatus.completed
    if "ongoing" in t:
        return NovelStatus.ongoing
    if "hiatus" in t:
        return NovelStatus.hiatus
    return NovelStatus.unknown


class NHVNovelsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://nhvnovels.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[SearchResult] = []

    # -- listing ------------------------------------------------------- #

    def _novel_cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out: list[SearchResult] = []
        for a in soup.select('a[href*="/novels/"]'):
            url = urljoin(self.home_url, a.get("href", ""))
            if not re.fullmatch(re.escape(self.home_url) + r"novels/[^/?#]+/", url):
                continue
            img = a.find("img", alt=True)
            title = (str(img["alt"] if img else "")).strip() or a.get_text(
                " ", strip=True
            )
            if not title:
                node = a
                for _ in range(3):
                    node = cast(Tag, node.parent)
                    if (
                        node is None
                        or len(
                            {x.get("href") for x in node.select('a[href*="/novels/"]')}
                        )
                        > 1
                    ):
                        break
                    h = node.select_one("h1, h2, h3, h4, .title")
                    if h and h.get_text(strip=True):
                        title = h.get_text(" ", strip=True)
                        break
            out.append(str(SearchResult(title=title or url, url=url)))
        return out

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache:
            return self._catalog_cache
        seen: dict[str, Any] = {}
        for page in range(1, _MAX_PAGES + 1):
            url = f"{self.home_url}novels/" + (f"page/{page}/" if page > 1 else "")
            new = 0
            try:
                soup = self.get_soup(url)
            except Exception as e:
                if (
                    page > 1
                    and getattr(getattr(e, "response", None), "status_code", None)
                    == 404
                ):
                    break
                raise
            for r in self._novel_cards(soup):
                if r.url not in seen:
                    seen[r.url] = r
                    new += 1
            if not new:
                break
        self._catalog_cache = list(seen.values())
        return self._catalog_cache

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}?s={quote_plus(query)}&post_type=novel")
        seen: dict[str, Any] = {}
        for r in self._novel_cards(soup):
            seen.setdefault(r.url, r)
        return list(seen.values())[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = cast(Tag, self.get_soup(self.novel_url))
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        title = soup.select_one("h1.novel-title")
        if title is None:
            raise LNException(f"Novel title not found: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        cover = soup.select_one(".novel-image img")
        if cover is not None and cover.get("src"):
            self.novel_cover = self.absolute_url(cover["src"])

        desc = soup.select_one(".novel-description")
        if desc is not None:
            self.novel_synopsis = "\n".join(
                p.get_text(" ", strip=True) for p in desc.select("p") or [desc]
            )

        translator = soup.select_one("a.badge-author")
        if translator is not None:
            self.translators = [translator.get_text(" ", strip=True)]

        self.status = _status(
            cast(Tag, soup.select_one(".novel-details .badges > span.badge")).get_text()
            if soup.select_one(".novel-details .badges > span.badge")
            else ""
        )

        btn = soup.select_one("button[data-novel-tags]")
        if btn is not None and btn.get("data-novel-tags"):
            try:
                self.novel_tags = [
                    str(t).strip()
                    for t in json.loads(btn["data-novel-tags"])
                    if str(t).strip()
                ]
            except ValueError:
                self.novel_tags = []

        self.volumes = [Volume(id=1)]
        locked = 0
        items = soup.select(".chapters-container .chapter-item")
        for item in reversed(items):  # list is newest-first
            if item.get("data-type") != "free":
                locked += 1
                continue
            url = item.get("data-url") or ""
            link = item.select_one("a.chapter-title-link")
            url = url or (link["href"] if link else "")
            if not url:
                continue
            t = item.select_one(".chapter-title")
            self.chapters.append(
                str(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=t.get_text(" ", strip=True) if t else "",
                        url=url,
                        volume=1,
                    )
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        slug = chapter.url.rstrip("/").split("/")[-1]
        data = self.get_json(
            f"{self.home_url}wp-json/wp/v2/chapter?slug={quote_plus(slug)}&_fields=content"
        )
        if not data:
            raise LNException(f"Chapter not found: {chapter.url}")
        html = data[0]["content"]["rendered"]
        if len(html) < 600 and _LOCKED_RE.search(html):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(self.make_soup(html).body)
