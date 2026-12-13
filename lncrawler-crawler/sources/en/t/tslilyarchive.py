"""TS Lily Archive (tslilyarchive.store) - Blogus theme (WordPress), TS/yuri web novels.

Catalog: /novels/ paginated (/novels/page/N/). Novel page lists every chapter in
``#all-chapters li`` with a ``.free-span`` badge on free chapters. Bodies:
``wp/v2/chapter?slug=``. Paywall is per novel: paid chapters are skipped and counted.
"""

import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)
_MAX_PAGES = 30


def _status(text: str) -> NovelStatus:
    t = (text or "").lower()
    if "complete" in t:
        return NovelStatus.completed
    if "ongoing" in t:
        return NovelStatus.ongoing
    if "hiatus" in t:
        return NovelStatus.hiatus
    return NovelStatus.unknown


def _chapter_no(url: str) -> float:
    m = re.search(r"chapter-(\d+)", url)
    return int(m.group(1)) if m else float("inf")


class TSLilyArchiveCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://tslilyarchive.store/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[SearchResult] = []

    # -- listing ------------------------------------------------------- #

    def _novel_cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out: list[SearchResult] = []
        for a in soup.select('a[href*="/novels/"]'):
            url = urljoin(self.home_url, str(a.get("href", "")))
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
            out.append(SearchResult(title=title or url, url=url))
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
        soup = self.get_soup(self.novel_url)
        title = soup.select_one("h1.novel-title")
        if title is None:
            raise LNException(f"Novel title not found: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        cover = soup.select_one('img[alt="Cover"]')
        if cover is not None and cover.get("src"):
            self.novel_cover = self.absolute_url(cover["src"])

        desc = soup.select_one(".novel-description")
        if desc is not None:
            self.novel_synopsis = desc.get_text(" ", strip=True)

        self.status = _status(getattr(soup.select_one(".status-seal"), "text", ""))

        tags: list[Any] = []
        for e in soup.select(".novel-tags a, .novel-tags span"):
            if "section-label" in (e.get("class") or []):
                continue
            t = e.get_text(" ", strip=True)
            if t and t not in tags:
                tags.append(t)
        self.novel_tags = tags

        self.volumes = [Volume(id=1)]
        free, locked = [], 0
        for li in soup.select("#all-chapters li"):
            a = li.find_parent("a")
            if a is None or not a.get("href"):
                continue
            if li.select_one(".free-span") is None:
                locked += 1
                continue
            p = li.select_one("p")
            free.append((str(a["href"]), p.get_text(" ", strip=True) if p else ""))
        seen: set[str] = set()
        for url, chapter_title in sorted(free, key=lambda x: _chapter_no(x[0])):
            if url in seen:
                continue
            seen.add(url)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=chapter_title,
                    url=url,
                    volume=1,
                )
            )
        if locked:
            logger.info("Skipped %d paid chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        slug = chapter.url.rstrip("/").split("/")[-1]
        data = self.get_json(
            f"{self.home_url}wp-json/wp/v2/chapter?slug={quote_plus(slug)}&_fields=content"
        )
        if not data:
            raise LNException(f"Chapter not found: {chapter.url}")
        html = data[0]["content"]["rendered"]
        if len(html) < 600 and "Premium Content" in html:
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(self.make_soup(html).body)
