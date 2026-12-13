"""ReadRift (readrift.net): Chinese web novels in English, Nuxt site over a JSON API.

- Catalog: ``/api/v1/books/?format=json`` (92 books, paginated).
- Chapters: ``/api/v1/books/{id}/chapters/?format=json&page=N`` (30 per page).
  A chapter is locked when ``cost > 0`` or ``ad_unlock`` is true. Locked
  chapters are skipped before download and counted in the log. ``is_paid``
  alone is not a lock signal (paid-flagged chapters with cost 0 are free).
- Body: the API has no content. ``/book/chapter/{id}/_payload.json`` is a
  devalue-encoded Nuxt payload; the chapter object holds ``content`` (HTML).
"""

import logging
from typing import Any, ClassVar
from urllib.parse import quote

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://readrift.net"
_API = f"{_SITE}/api/v1/books"
_STATUS = {
    "releasing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "publication_stopped": NovelStatus.hiatus,
}


def _resolve_chapter(arr: list[Any]) -> dict[str, Any]:
    """Decode the devalue array: a chapter object whose values are indexes into ``arr``."""
    for item in arr:
        if isinstance(item, dict) and "content" in item and "is_paid" in item:
            return {
                k: arr[v]
                if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < len(arr)
                else v
                for k, v in item.items()
            }
    return {}


class ReadRiftCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://readrift.net/",
        "https://www.readrift.net/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[dict[str, Any]] = []

    def _catalog(self) -> list[dict[str, Any]]:
        if not self._catalog_cache:
            for page in range(1, 11):
                data = self.get_json(f"{_API}/?format=json&limit=100&page={page}")
                self._catalog_cache += data.get("results", [])
                if not data.get("next"):
                    break
        if not self._catalog_cache:
            raise LNException("ReadRift catalog is empty")
        return self._catalog_cache

    def _result(self, book: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=book["title"].strip(),
            url=f"{_SITE}/book/{book['slug']}",
            info=f"{book.get('status', '').title()} | {book.get('chapter_count', 0)} chapters",
            cover=book.get("photo"),
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        data = self.get_json(f"{_API}/?format=json&limit=50&search={quote(query)}")
        return [self._result(b) for b in data.get("results", [])[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(b) for b in self._catalog()[offset : offset + limit]]

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        book = next((b for b in self._catalog() if b["slug"] == slug), None)
        if book is None:
            raise LNException(f"ReadRift book not in catalog: {slug}")
        book_id = book["id"]
        detail = self.get_json(f"{_API}/{book_id}/?format=json")

        self.novel_title = detail["title"].strip()
        self.novel_author = (detail.get("author") or {}).get("title", "").strip()
        self.novel_cover = detail.get("photo") or None
        desc = detail.get("description") or ""
        soup = BeautifulSoup(desc, "lxml")
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        self.novel_synopsis = "\n".join(p for p in paras if p) or soup.get_text(
            " ", strip=True
        )
        self.status = _STATUS.get(detail.get("status"), NovelStatus.unknown)
        self.is_adult = bool(detail.get("is_adult"))
        self.novel_edition = (detail.get("type") or {}).get("name", "")
        self.original_publisher = (detail.get("origin") or {}).get("title") or None
        alt = (detail.get("alternative_titles") or "").strip()
        if alt:
            self.alternative_titles = [alt]
        staff = (detail.get("staff") or {}).get("title", "").strip()
        if staff:
            self.translators = [staff]
        names = [
            t["name"]
            for t in (detail.get("categories") or []) + (detail.get("tags") or [])
            if t.get("name")
        ]
        self.novel_tags = list(dict.fromkeys(names))

        rows: list[dict[str, Any]] = []
        for page in range(1, 401):
            data = self.get_json(f"{_API}/{book_id}/chapters/?format=json&page={page}")
            rows += data.get("results", [])
            if not data.get("next"):
                break
        rows.sort(key=lambda r: (float(r.get("chapter_num") or 0), r["id"]))

        locked = [r for r in rows if (r.get("cost") or 0) > 0 or r.get("ad_unlock")]
        if locked:
            logger.info(
                "%s: skipped %d locked chapters of %d", slug, len(locked), len(rows)
            )
        for row in rows:
            if (row.get("cost") or 0) > 0 or row.get("ad_unlock"):
                continue
            vol = row.get("volume_num")
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/book/chapter/{row['id']}",
                    title=(row.get("title") or "").strip(),
                    volume=vol,
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        arr = self.get_json(f"{chapter.url}/_payload.json")
        return _resolve_chapter(arr).get("content") or ""
