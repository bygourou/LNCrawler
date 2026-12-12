"""AkkNovel (akknovel.com): Astro site of translated novels, same layout as nobadnovel.com.

- Catalog: /series/page/N (16 per page). No working search: ?q= returns the unfiltered list.
- Novel: /series/<slug> is server rendered; chapters in #chapters .chapter-item.
- Chapter: body in #content-box, paragraphs p.para.
- Per-novel locks were measured on 15 novels x 5 chapters: no lock marker in lists or
  bodies, all sampled bodies full. Locked rows (if any) are skipped and counted.
"""

import logging
import re
import time
from typing import ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://www.akknovel.com"
_PER_PAGE = 16
_MAX_PAGES = 80
_SLUG = re.compile(r"/series/([^/?#]+)$")
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class AkkNovelCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://www.akknovel.com/",
        "https://akknovel.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _page_series(self, page: int) -> list[SearchResult]:
        soup = self.get_soup(f"{_SITE}/series/page/{page}?")
        out: list[SearchResult] = []
        seen = set()
        for a in soup.select('a[href*="/series/"]'):
            m = _SLUG.search(str(a.get("href", "") or "").split("?")[0])
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            title = a.get_text(" ", strip=True) or (a.get("title") or "")
            img = a.find("img")
            out.append(
                str(
                    SearchResult(
                        title=title or m.group(1).replace("-", " ").title(),
                        url=f"{_SITE}/series/{m.group(1)}",
                        info="",
                        cover=self.image_url(img) if img else None,
                    )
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
        author = soup.select_one('a[href*="?author="]')
        if author:
            self.novel_author = author.get_text(" ", strip=True)
        cover = soup.select_one('img[src*="cdn.akknovel.com"]')
        if cover:
            self.novel_cover = self.image_url(cover)
        intro = soup.select_one("#intro")
        if intro:
            self.novel_synopsis = self.cleaner.extract_contents(intro)
        badge = h1.find_next("div") if h1 else None
        if badge:
            self.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown
            )

        locked = 0
        for item in soup.select("#chapters .chapter-item"):
            if item.select_one("svg, [class~=lock], [class*=locked]"):
                locked += 1
                continue
            a = item.select_one("a[href]")
            if not a:
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=self.absolute_url(a["href"]),
                    title=a.get_text(" ", strip=True),
                )
            )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", self.novel_url, locked)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        box = soup.select_one("#content-box")
        paras = box.select("p.para") if box else []
        return "".join(str(p) for p in paras)
