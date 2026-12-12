"""Starlit Tales (starlit-tales.com): SPA on a JSON API (api.starlit-tales.com).

- Catalog: /api/novels?page=N&pageSize=200 (``totalPages``). Search filters it locally.
- Novel: /api/novels/<slug>; ``chapters`` lists every chapter with ``isFree``, ``freeAt``,
  ``heartsCost``. Only ``isFree`` chapters are read: hearts-locked chapters and early
  access (``isFree`` false, ``freeAt`` set) are skipped and counted.
- Body: /api/chapters/<slug>/<chapterNumber> returns ``content`` (HTML). Chapter numbers
  may be fractional (36.1), so the number is used as is.
"""

import html
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_API = "https://api.starlit-tales.com/api"
_SITE = "https://starlit-tales.com"
_PAGE_SIZE = 200
_MAX_PAGES = 20
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _num(value: Any) -> str:
    value = float(value)
    return str(int(value)) if value.is_integer() else str(value)


class StarlitTalesCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://starlit-tales.com/",
        "https://www.starlit-tales.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- catalog -----------------------------------------------------

    def _catalog(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(f"{_API}/novels?page={page}&pageSize={_PAGE_SIZE}")
            batch = data.get("items") or []
            items += [i for i in batch if not i.get("isDraft")]
            if not data.get("hasNext") or not batch:
                break
        return items

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=f"{_SITE}/novel/{n['slug']}",
            info=f"{n.get('chapterCount', 0)} chapters, {n.get('status') or 'unknown'}",
            cover=f"{_API[:-4]}{n['coverImage']}" if n.get("coverImage") else None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._catalog()
            if q in (n.get("title") or "").lower()
            or q in (n.get("rawTitle") or "").lower()
        ]
        return [self._result(n) for n in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._catalog()[offset : offset + limit]]

    # ---- novel page --------------------------------------------------

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        d = self.get_json(f"{_API}/novels/{slug}")
        if not d or not d.get("id"):
            raise LNException(f"Novel not found: {slug}")

        self.novel_title = (d.get("title") or "").strip()
        self.novel_author = (d.get("author") or "").strip()
        self.translators = [
            n
            for n in (
                (t.get("username") or "").strip() for t in d.get("translators") or []
            )
            if n
        ]
        self.novel_cover = (
            f"{_API[:-4]}{d['coverImage']}" if d.get("coverImage") else None
        )
        self.novel_synopsis = "\n".join(
            t
            for t in (
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", p))).strip()
                for p in re.findall(r"<p>(.*?)</p>", d.get("synopsis") or "", re.DOTALL)
            )
            if t
        )
        self.alternative_titles = [d["rawTitle"].strip()] if d.get("rawTitle") else []
        self.status = _STATUS.get((d.get("status") or "").lower(), NovelStatus.unknown)
        self.novel_tags = [
            t.strip()
            for t in (d.get("genres") or []) + (d.get("tags") or [])
            if t and t.strip()
        ]
        self.is_adult = bool(d.get("isAdult"))
        self.volumes = [Volume(id=1)]

        rows = sorted(d.get("chapters") or [], key=lambda c: float(c["chapterNumber"]))
        locked = 0
        for c in rows:
            if not c.get("isFree"):
                locked += 1
                continue
            num = _num(c["chapterNumber"])
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/novel/{slug}/chapter/{num}",
                    title=(c.get("title") or "").strip(),
                    volume=1,
                    extra={"api": f"{_API}/chapters/{slug}/{num}"},
                )
            )
        logger.info(
            "%s: %d free chapters, skipped %d locked", slug, len(self.chapters), locked
        )

    # ---- body --------------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        data = self.get_json((chapter.extra or {})["api"])
        content = data.get("content") or ""
        return self.cleaner.extract_contents(self.make_soup(content).body)
