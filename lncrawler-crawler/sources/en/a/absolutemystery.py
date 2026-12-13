"""AbsoluteMystery (absolutemystery.com): Nuxt SSR site of translated novels.

- Catalog: /api/platform/novels returns every novel in one unpaged JSON list. No site
  search: search filters that list on the name.
- Novel: /series/<slug> is server rendered. Its __NUXT_DATA__ payload (devalue format)
  holds the chapter list under data["novel-<slug>"]["chapters"].
- Chapters with isLocked / no access (coin-locked, placeholders) are skipped and counted.
- Bodies: the chapter page's payload carries pinia.series.chapterContent.content (HTML).
- The site shows no author, genre or translator per novel; those fields stay empty.
"""

import json
import logging
import re
from html import escape
from typing import Any, ClassVar, cast

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.utils.devalue import devalue_loads

logger = logging.getLogger(__name__)

_SITE = "https://absolutemystery.com"
_NUXT_DATA = re.compile(
    r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _nuxt_payload(html: str) -> dict[str, Any]:
    """Hydrated __NUXT_DATA__ of a page. Values are flat-indexed (devalue): each
    object or list holds indexes into the flat array, negative indexes are null."""
    match = _NUXT_DATA.search(html)
    if not match:
        raise LNException("Nuxt payload not found")
    return cast(dict[str, Any], devalue_loads(json.loads(match.group(1))))


class AbsoluteMysteryCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://absolutemystery.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _catalog(self) -> list[dict[str, Any]]:
        novels = self.get_json(f"{_SITE}/api/platform/novels") or []
        return [n for n in novels if n.get("slug") and n.get("chaptersCount")]

    def _result(self, n: dict[str, Any]) -> SearchResult:
        info = f"{n.get('status') or 'unknown'}, {n['chaptersCount']} chapters"
        return SearchResult(
            title=(n.get("name") or "").strip(),
            url=f"{_SITE}/series/{n['slug']}",
            info=info,
            cover=self.absolute_url(n["imageUrl"]) if n.get("imageUrl") else None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        return [
            self._result(n)
            for n in self._catalog()
            if q in (n.get("name") or "").lower()
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._catalog()[offset : offset + limit]]

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        data = _nuxt_payload(self.get_response(self.novel_url).text)["data"]
        entry = data.get(f"novel-{slug}") or {}
        novel = entry.get("novel")
        if not novel:
            raise LNException(f"Novel not found: {slug}")

        self.novel_title = (novel.get("name") or "").strip()
        if novel.get("imageUrl"):
            self.novel_cover = self.absolute_url(novel["imageUrl"])
        self.novel_synopsis = self.cleaner.extract_contents(
            self.make_soup(novel.get("description") or "").body
        )
        self.status = _STATUS.get(novel.get("status"), NovelStatus.unknown)

        keep: list[dict[str, Any]] = []
        locked = 0
        for c in entry.get("chapters") or []:
            if c.get("isLocked") or not c.get("hasAccess") or c.get("isPlaceholder"):
                locked += 1
            else:
                keep.append(c)
        keep.sort(key=lambda c: c.get("sequence") or 0)
        for c in keep:
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/series/{slug}/chapter/{c['slug']}",
                    title=(c.get("name") or "").strip(),
                )
            )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", slug, locked)

    def download_chapter_body(self, chapter: Chapter) -> str:
        page = _nuxt_payload(self.get_response(chapter.url).text)
        content = ((page.get("pinia") or {}).get("series") or {}).get(
            "chapterContent"
        ) or {}
        if content.get("isLocked") or not content.get("content"):
            raise LockedChapter(f"Chapter is locked: {chapter.url}")
        body = content["content"]
        if "<p" not in body:
            # some chapters are stored as plain text with line breaks
            body = "".join(
                f"<p>{escape(line)}</p>" for line in body.splitlines() if line.strip()
            )
        return cast(str, body)
