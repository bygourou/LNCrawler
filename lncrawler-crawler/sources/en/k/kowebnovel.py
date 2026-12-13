"""kowebnovel.com: Lovable/Vite single-page site on Supabase, built on SupabaseSPATemplate.

Novels are served at ``/novel/<uuid>``; chapters at ``/novel/<uuid>/chapter/<n>``.
The novel and chapter rows come from PostgREST with the site's public anon key,
which is read from the site bundle at runtime (see the template).

Paywall: a novel with ``premium_enabled`` has its last ``premium_chapter_count``
chapters locked on the site (rows in chapter_number order). Those are skipped and
counted in the log. Novels without ``premium_enabled`` are read in full.

The ``translator`` column holds the source platform, not a person, so it is not
recorded as a translator.
"""

import logging
from typing import Any, ClassVar
from urllib.parse import quote

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume
from lncrawl.templates.supabase_spa import SupabaseSPATemplate

logger = logging.getLogger(__name__)

_LIST_COLS = "id,title,author,cover_image,status"
_NOVEL_COLS = "id,title,author,description,cover_image,genres,status,premium_enabled,premium_chapter_count"


class KowebnovelCrawler(SupabaseSPATemplate):
    base_url: ClassVar[str | list[str]] = ["https://kowebnovel.com/"]
    language = "en"

    def _novel_url(self, n: dict[str, Any]) -> str:
        return f"{self.home_url}novel/{quote(str(n['id']))}"

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self._novel_url(n),
            info=f"{n.get('status') or 'unknown'} · {n.get('author') or 'unknown author'}",
            cover=n.get("cover_image") or None,
        )

    # -- search / browse --------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower().strip()
        rows = self.rest_all("novels", f"select={_LIST_COLS}&order=title.asc")
        hits = [
            n
            for n in rows
            if q in (n.get("title") or "").lower()
            or q in (n.get("author") or "").lower()
        ]
        return [self._result(n) for n in hits][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        rows = self.rest(
            "novels",
            f"select={_LIST_COLS}&order=title.asc&limit={limit}&offset={offset}",
        )
        return [self._result(n) for n in rows]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        novel_id = self.novel_slug()
        rows = self.rest(
            "novels", f"select={_NOVEL_COLS}&id=eq.{quote(novel_id)}&limit=1"
        )
        if not rows:
            raise LNException(f"Novel not found: {novel_id}")
        n = rows[0]

        self.novel_title = (n.get("title") or "").strip()
        self.novel_author = (n.get("author") or "").strip() or None
        self.novel_cover = n.get("cover_image") or None
        self.novel_synopsis = (n.get("description") or "").strip()
        self.genres = self.clean_list(n.get("genres") or [])
        self.status = self.parse_status(n.get("status"))
        self.volumes = [Volume(id=1)]

        rows = self.rest_all(
            "chapters",
            f"select=id,chapter_number,title&novel_id=eq.{quote(novel_id)}"
            "&order=chapter_number.asc,id.asc",
        )
        # Locked chapters: the last premium_chapter_count rows of a premium novel.
        locked_count = (
            int(n.get("premium_chapter_count") or 0)
            if n.get("premium_enabled") is True
            else 0
        )
        first_locked = max(len(rows) - locked_count, 0)
        for index, row in enumerate(rows):
            if index >= first_locked:
                continue
            number = row["chapter_number"]
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{self._novel_url(n)}/chapter/{number}",
                    title=(row.get("title") or "").strip() or f"Chapter {number}",
                    volume=1,
                    extra={"chapter_id": row["id"]},
                )
            )
        if len(rows) > first_locked:
            logger.info(
                "Skipped %d locked chapter(s) of %s",
                len(rows) - first_locked,
                self.novel_url,
            )
        if not self.chapters:
            raise LNException("No free chapters are available for this novel")
