"""Pie Novels (pienovels.com) - Blogus theme (WordPress), Chinese web novels, English TL.

Catalog: the novel feed ``/novels/feed/`` (all novels, 10 per page, paged until
404). The /novels/ grid shows only part of the list and truncates titles, so it
is not used. The catalog is cached on disk and built by ``warm_catalog``; search and
browse only read it. Novel page splits chapters into a "Free Content" and a "Paid
Content" dropdown (paid = pie coins). Bodies: ``wp/v2/chapter?slug=``. Paywall
is per novel: paid chapters are skipped and counted.
"""

import logging
import random
import re
import time
from datetime import timedelta
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)
_CATALOG_KEY = "pienovels_novels"
_MAX_PAGES = 100
_MIN_NOVELS = 5
_WEEKDAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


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


class PieNovelsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://pienovels.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- listing ------------------------------------------------------- #

    def warm_catalog(self) -> int:
        return len(self._catalog(build=True))

    def _catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            _CATALOG_KEY,
            self._download_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def _download_catalog(self) -> list[dict[str, Any]]:
        novel_re = re.escape(self.home_url) + r"novels/[^/?#]+/"
        seen: dict[str, dict[str, Any]] = {}
        for page in range(1, _MAX_PAGES + 1):
            if page > 1:
                time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            url = f"{self.home_url}novels/feed/" + (
                f"?paged={page}" if page > 1 else ""
            )
            try:
                text = self.get_response(url).text
            except Exception as e:
                if (
                    page > 1
                    and getattr(getattr(e, "response", None), "status_code", None)
                    == 404
                ):
                    break
                raise
            items = re.findall(r"<item>(.*?)</item>", text, re.DOTALL)
            if not items:
                break
            for item in items:
                link = re.search(r"<link>\s*(.*?)\s*</link>", item, re.DOTALL)
                title = re.search(r"<title>\s*(.*?)\s*</title>", item, re.DOTALL)
                if not link or not title or not re.fullmatch(novel_re, link.group(1)):
                    continue
                seen.setdefault(
                    link.group(1),
                    {"title": unescape(title.group(1)).strip(), "url": link.group(1)},
                )
        if len(seen) < _MIN_NOVELS:
            raise LNException("Pie Novels catalog too small; not stored")
        return list(seen.values())

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        return [SearchResult(**r) for r in self._catalog() if q in r["title"].lower()][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [SearchResult(**r) for r in self._catalog()[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title = soup.select_one("h1.single-novel-title")
        if title is None:
            raise LNException(f"Novel title not found: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        cover = soup.select_one("img.main-img-single")
        if cover is not None and cover.get("src"):
            self.novel_cover = self.absolute_url(cover["src"])

        desc = soup.select_one(".description")
        if desc is not None:
            self.novel_synopsis = desc.get_text(" ", strip=True)

        for h4 in soup.select("h4"):
            if h4.get_text(strip=True).lower() == "tl:" and h4.parent is not None:
                name = h4.parent.select_one('a[href*="/author/"]')
                if name is not None and name.get_text(strip=True):
                    self.translators = [name.get_text(" ", strip=True)]
                break

        top = soup.select_one(".top-content")
        self.status = _status(top.get_text(" ") if top else "")

        self.novel_tags = [
            t.get_text(" ", strip=True)
            for t in soup.select(".single-novel-tags .single-tags")
            if t.get_text(strip=True).lower() not in _WEEKDAYS
        ]

        self.volumes = [Volume(id=1)]
        free: list[tuple[str, str]] = []
        locked = 0
        for dd in soup.select("details.dropdown"):
            summary = dd.select_one("summary")
            is_free = summary is not None and "free" in summary.get_text(" ").lower()
            for a in dd.select('a[href*="/chapters/"]'):
                if not is_free:
                    locked += 1
                    continue
                p = a.select_one("p")
                free.append((str(a["href"]), p.get_text(" ", strip=True) if p else ""))
        seen: set[str] = set()
        for url, chap_title in sorted(free, key=lambda x: _chapter_no(x[0])):
            if url in seen:
                continue
            seen.add(url)
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=chap_title, url=url, volume=1)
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
