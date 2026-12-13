"""nitsikan.com — Supabase-backed SPA, built on SupabaseSPATemplate.

Novels are served at ``/novel/<slug>``; chapters at ``/novel/<slug>/chapter/<n>``.
The page reads the novel row, its ``chapters`` (with ``content``) and its
``volumes`` straight from PostgREST using the site's public anon key. That key is
not stored here: it is read from the site bundle at runtime (see the template).

Locks: a novel with ``chapters_locked`` set is skipped, and so is any chapter with
``is_free=false``. Triage (2026-12): 97 novels, 2,121 chapters, all ``is_free``;
two novels have ``chapters_locked=true`` and are skipped entirely.

Metadata: ``publisher`` is the English publisher, ``licensor`` the original one.
``content_rating`` "Rated R" or "Adults Only (18+)" sets ``is_adult``.
"""

import logging
import re
from typing import Any, ClassVar
from urllib.parse import quote

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume
from lncrawl.templates.supabase_spa import SupabaseSPATemplate

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_LIST_COLS = "id,title,slug,cover_url,author_name,status,view_count"
_NOVEL_COLS = (
    "id,title,slug,synopsis,cover_url,genres,tags,status,author_name,translator,editor,"
    "publisher,licensor,content_rating,chapters_locked"
)
_ADULT_RATINGS = {"rated r", "adults only (18+)"}


class NitsikanCrawler(SupabaseSPATemplate):
    base_url: ClassVar[str | list[str]] = ["https://nitsikan.com/"]
    language = "en"
    chapter_table = "chapters"
    body_column = "content"

    def _novel_url(self, n: dict[str, Any]) -> str:
        return f"{self.home_url}novel/{quote(n.get('slug') or n['id'])}"

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self._novel_url(n),
            info=f"{n.get('status') or 'unknown'} · {n.get('author_name') or 'unknown author'}",
            cover=n.get("cover_url") or None,
        )

    # -- search / browse --------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower().strip()
        rows = self.rest_all(
            "novels", f"select={_LIST_COLS}&status=neq.draft&order=id.asc"
        )
        hits = [
            n
            for n in rows
            if q in (n.get("title") or "").lower()
            or q in (n.get("author_name") or "").lower()
        ]
        return [self._result(n) for n in hits][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        rows = self.rest(
            "novels",
            f"select={_LIST_COLS}&status=neq.draft&order=view_count.desc,id.asc&limit={limit}&offset={offset}",
        )
        return [self._result(n) for n in rows]

    # -- novel --------------------------------------------------------- #

    def _find_novel(self, slug: str) -> dict[str, Any]:
        rows = self.rest(
            "novels", f"select={_NOVEL_COLS}&slug=eq.{quote(slug)}&limit=1"
        )
        if not rows and _UUID_RE.match(slug):
            rows = self.rest("novels", f"select={_NOVEL_COLS}&id=eq.{slug}&limit=1")
        if not rows:
            raise LNException(f"Novel not found: {slug}")
        return rows[0]

    def read_novel_info(self) -> None:
        n = self._find_novel(self.novel_slug())
        if n.get("chapters_locked") is True:
            raise LNException("Chapters are locked for this novel on the site")

        self.novel_title = (n.get("title") or "").strip()
        self.novel_author = (n.get("author_name") or "").strip()
        self.novel_cover = n.get("cover_url") or None
        self.novel_synopsis = (n.get("synopsis") or "").strip()
        self.genres = self.clean_list(n.get("genres") or [])
        self.novel_tags = self.clean_list(n.get("tags") or [])
        self.status = self.parse_status(n.get("status"))
        self.translators = self.clean_list([n.get("translator")])
        self.editors = self.clean_list([n.get("editor")])
        self.english_publisher = (n.get("publisher") or "").strip() or None
        self.original_publisher = (n.get("licensor") or "").strip() or None
        self.is_adult = (
            n.get("content_rating") or ""
        ).strip().lower() in _ADULT_RATINGS

        volumes = self.rest_all(
            "volumes",
            f"select=number,title,chapter_start,chapter_end&novel_id=eq.{n['id']}&order=number.asc,id.asc",
        )
        self.volumes = [
            Volume(
                id=v["number"],
                title=(v.get("title") or f"Volume {v['number']}").strip(),
                start_chapter=v.get("chapter_start"),
                final_chapter=v.get("chapter_end"),
            )
            for v in volumes
        ]

        rows = self.rest_all(
            "chapters",
            f"select=id,number,title,is_free&novel_id=eq.{n['id']}&status=eq.published&order=number.asc,id.asc",
        )
        locked = 0
        for row in rows:
            if row.get("is_free") is not True:
                locked += 1
                continue
            number = row["number"]
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{self._novel_url(n)}/chapter/{number}",
                    title=(row.get("title") or "").strip() or f"Chapter {number}",
                    volume=self._volume_for(number),
                    extra={"chapter_id": row["id"]},
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if not self.chapters:
            raise LNException("No free chapters are available for this novel")
        if not self.volumes:
            self.volumes = [Volume(id=1)]

    def _volume_for(self, number: Any) -> int | None:
        try:
            num = float(number)
        except TypeError, ValueError:
            return self.volumes[0].id if self.volumes else 1
        for v in self.volumes:
            start, end = v.start_chapter, v.final_chapter
            if (
                start is not None
                and end is not None
                and float(start) <= num <= float(end)
            ):
                return v.id
        return self.volumes[0].id if self.volumes else 1
