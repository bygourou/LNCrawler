"""NobadNovel (nobadnovel.com): Astro site of translated novels, same layout as akknovel.com.

- Catalog: /series/page/N (24 per page). No working search: ?q= returns the unfiltered list.
- Novel: /series/<slug> is server rendered; chapters in #chapter-list, grouped by volume
  (h4 + ol.chapter-list).
- Chapter: body paragraphs p.para.
- Per-novel locks were measured on 15 novels x 5 chapters: no lock marker in lists or
  bodies, all sampled bodies full. Locked rows (if any) are skipped and counted.
"""

import logging  # noqa: I001 -- see code
import re
import time
from typing import ClassVar, cast

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult
from bs4 import Tag

logger = logging.getLogger(__name__)

_SITE = "https://www.nobadnovel.com"
_MAX_PAGES = 40
_SLUG = re.compile(r"/series/([^/?#]+)$")
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class NobadNovelCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://www.nobadnovel.com/",
        "https://nobadnovel.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _page_series(self, page: int) -> list[SearchResult]:
        soup = self.get_soup(f"{_SITE}/series/page/{page}?")
        out: list[SearchResult] = []
        seen = set()
        for card in soup.select("h4"):
            a = cast(Tag, card.find("a", href=True))
            m = _SLUG.search(str(a["href"]).split("?")[0]) if a else None
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            img = card.find_previous("img")
            out.append(
                SearchResult(
                    title=a.get_text(" ", strip=True),
                    url=f"{_SITE}/series/{m.group(1)}",
                    info="",
                    cover=self.image_url(img) if img else None,
                )
            )
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        """No usable site search (?q= is ignored); returns nothing."""
        return []

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        need = offset + limit
        found: list[SearchResult] = []
        urls = set()
        for page in range(1, _MAX_PAGES + 1):
            batch = [r for r in self._page_series(page) if r.url not in urls]
            if not batch:
                break
            for r in batch:
                urls.add(r.url)
            found.extend(batch)
            if len(found) >= need:
                break
            time.sleep(0.5)
        return found[offset:need]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        h1 = soup.select_one("h1")
        self.novel_title = h1.get_text(strip=True) if h1 else ""
        author = soup.select_one('a[href*="/series?author="]')
        if author:
            self.novel_author = author.get_text(" ", strip=True)
        cover = soup.select_one('img[src*="cdn.nobadnovel.com"]')
        if cover:
            self.novel_cover = self.image_url(cover)
        intro = soup.select_one("#intro .content")
        if intro:
            self.novel_synopsis = self.cleaner.extract_contents(intro)
        badge = h1.find_next("div") if h1 else None
        if badge:
            self.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown
            )

        locked = 0
        for vol_index, block in enumerate(soup.select("#chapter-list #table > div"), 1):
            vol_title = (
                cast(Tag, block.find("h4")).get_text(" ", strip=True)
                if block.find("h4")
                else ""
            )
            for li in block.select("li"):
                if li.select_one("svg, [class~=lock], [class*=locked]"):
                    locked += 1
                    continue
                a = li.select_one("a[href]")
                if not a:
                    continue
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        url=self.absolute_url(a["href"]),
                        title=a.get_text(" ", strip=True),
                        volume=vol_index,
                        volume_title=vol_title or None,
                    )
                )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", self.novel_url, locked)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        paras = soup.select("p.para")
        return "".join(str(p) for p in paras)
