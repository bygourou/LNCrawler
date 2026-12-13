"""Greenz (greenz.com): English translations on a public JSON API.

- Catalog: ``api.greenz.com/api/v1/novels`` (one request, 77 novels). The search
  parameter is ignored by the API, so search filters the catalog locally.
- Novel: ``/novels/{id}`` gives title, author, synopsis, genres, tags, status.
- Chapters: ``/chapters?novelId=`` lists every chapter with ``isPremium``.
  Premium chapters have no body on the API (content is empty), so they are
  skipped before download and counted in the log.
- Body: ``/chapters/{id}`` returns ``content`` (HTML paragraphs).
"""

import logging
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://greenz.com"
_API = "https://api.greenz.com/api/v1"
_STATUS = {
    "ONGOING": NovelStatus.ongoing,
    "COMPLETED": NovelStatus.completed,
    "HIATUS": NovelStatus.hiatus,
}


class GreenzCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://greenz.com/",
        "https://www.greenz.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[dict[str, Any]] = []

    def _catalog(self) -> list[dict[str, Any]]:
        if not self._catalog_cache:
            for page in range(1, 6):
                data = self.get_json(f"{_API}/novels?page={page}&limit=100")["data"]
                self._catalog_cache += data["items"]
                if not data["meta"]["hasNextPage"]:
                    break
        if not self._catalog_cache:
            raise LNException("Greenz catalog is empty")
        return self._catalog_cache

    def _cover(self, novel: dict[str, Any]) -> str | None:
        cover = (novel.get("cover") or {}).get("url")
        return f"{_SITE}{cover}" if cover else None

    def _result(self, novel: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=novel["name"].strip(),
            url=f"{_SITE}/novels/{novel['slug']}",
            info=f"{novel.get('status', '').title()} | {novel.get('premiumChapterCount', 0)} premium chapters",
            cover=self._cover(novel),
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        hits = [
            n
            for n in self._catalog()
            if q in n["name"].lower() or q in (n.get("alternativeNames") or "").lower()
        ]
        return [self._result(n) for n in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._catalog()[offset : offset + limit]]

    def read_novel_info(self) -> None:
        novel_id = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        slug = novel_id
        catalog = {n["slug"]: n for n in self._catalog()}
        if slug in catalog:
            novel_id = str(catalog[slug]["id"])
        novel = self.get_json(f"{_API}/novels/{novel_id}")["data"]

        self.novel_title = novel["name"].strip()
        self.novel_author = (novel.get("author") or "").strip() or ""
        self.novel_cover = self._cover(novel)
        self.novel_synopsis = (novel.get("description") or "").strip()
        self.status = _STATUS.get(novel.get("status"), NovelStatus.unknown)
        self.is_adult = bool(novel.get("isAgeRestricted"))
        alt = (novel.get("alternativeNames") or "").strip()
        if alt and alt != self.novel_title:
            self.alternative_titles = [alt]
        self.novel_tags = [
            t["name"]
            for t in novel.get("genres", []) + novel.get("tags", [])
            if t.get("name")
        ]

        rows: list[dict[str, Any]] = []
        for page in range(1, 21):
            data = self.get_json(
                f"{_API}/chapters?novelId={novel['id']}&page={page}&limit=100"
            )["data"]
            rows += data["items"]
            if not data["meta"]["hasNextPage"]:
                break
        locked = [r for r in rows if r.get("isPremium")]
        if locked:
            logger.info(
                "%s: skipped %d premium chapters of %d", slug, len(locked), len(rows)
            )
        for row in sorted(rows, key=lambda r: r.get("position") or 0):
            if row.get("isPremium"):
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_API}/chapters/{row['id']}",
                    title=(
                        row.get("name") or f"Chapter {row.get('chapterNumber')}"
                    ).strip(),
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        data = self.get_json(chapter.url)["data"]
        return data.get("content") or ""
