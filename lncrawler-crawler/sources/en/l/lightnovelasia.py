"""lightnovelasia.com — Supabase-backed SPA, built on SupabaseSPATemplate.

Novels are served at ``/novel/<slug>``; chapters at ``/novel/<slug>/chapter/<id>``,
where ``<id>`` is the chapter row id, not its number. Browse and search read the
``novel_catalog`` view; the novel page reads ``novels``, and the chapter bodies
come from ``chapters.content``. The anon key is read from the site bundle at
runtime (see the template), never stored here.

Excluded content:

- Chapters with ``cjk_chapter_id`` set. These are the coin-sponsored AI
  translations the site describes in its UI ("sponsor an AI translation of a
  chapter"). They are excluded per chapter, and a novel whose chapters are all
  such entries is reported and not crawled. Triage (2026-12): 8 novels, 994
  chapters, each novel entirely flagged; about 0.5 percent of 199,664 chapters.
- Chapters with ``coins > 0``, and novels with ``requires_coins`` or
  ``is_login_exclusive`` (both 0 on triage, kept as a guard).

Metadata: ``original_title`` is an alternative title, ``author`` is the real
author, and ``genres``/``tags`` are the site's own lists. The site has no
adult-rating or translator fields, so ``is_adult`` stays False.
"""

import logging
from typing import Any, ClassVar
from urllib.parse import quote

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume
from lncrawl.templates.supabase_spa import SupabaseSPATemplate

logger = logging.getLogger(__name__)

_VISIBLE = "publish_status=eq.Published&deleted_at=is.null&is_sandbox=eq.false"
_CATALOG_COLS = "id,title,original_title,slug,cover_image,author,status,total_views"
_NOVEL_COLS = (
    "id,title,original_title,slug,author,status,genres,tags,description,cover_image,"
    "requires_coins,is_login_exclusive"
)


class LightNovelAsiaCrawler(SupabaseSPATemplate):
    base_url: ClassVar[str | list[str]] = ["https://lightnovelasia.com/"]
    language = "en"
    chapter_table = "chapters"
    body_column = "content"

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}novel/{quote(slug)}"

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self._novel_url(n["slug"]),
            info=f"{n.get('status') or 'unknown'} · {n.get('author') or 'unknown author'}",
            cover=n.get("cover_image") or None,
        )

    # -- search / browse --------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        pattern = quote(f"*{query.strip()}*", safe="*")
        rows = self.rest(
            "novel_catalog",
            f"select={_CATALOG_COLS}&{_VISIBLE}&title=ilike.{pattern}&order=total_views.desc,id.asc&limit=50",
        )
        return [self._result(n) for n in rows if n.get("slug")]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        rows = self.rest(
            "novel_catalog",
            f"select={_CATALOG_COLS}&{_VISIBLE}&order=total_views.desc,id.asc&limit={limit}&offset={offset}",
        )
        return [self._result(n) for n in rows if n.get("slug")]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = self.novel_slug()
        rows = self.rest(
            "novels", f"select={_NOVEL_COLS}&slug=eq.{quote(slug)}&{_VISIBLE}&limit=1"
        )
        if not rows:
            raise LNException(f"Novel not found: {slug}")
        n = rows[0]
        if n.get("requires_coins") or n.get("is_login_exclusive"):
            raise LNException("Novel is paywalled or login-only on the site")

        self.novel_title = (n.get("title") or "").strip()
        self.novel_author = (n.get("author") or "").strip()
        self.novel_cover = n.get("cover_image") or None
        self.novel_synopsis = (n.get("description") or "").strip()
        self.genres = self.clean_list(n.get("genres") or [])
        self.novel_tags = self.clean_list(n.get("tags") or [])
        self.status = self.parse_status(n.get("status"))
        alt = (n.get("original_title") or "").strip()
        self.alternative_titles = [alt] if alt and alt != self.novel_title else []

        rows = self.rest_all(
            "chapters",
            f"select=id,chapter_number,title,coins,cjk_chapter_id"
            f"&novel_id=eq.{n['id']}&status=eq.Published&deleted_at=is.null"
            "&order=sort_order.asc,id.asc",
        )
        ai = paid = 0
        for row in rows:
            if row.get("cjk_chapter_id"):
                ai += 1
                continue
            if (row.get("coins") or 0) > 0:
                paid += 1
                continue
            number = row.get("chapter_number")
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{self._novel_url(slug)}/chapter/{row['id']}",
                    title=(row.get("title") or "").strip() or f"Chapter {number}",
                    volume=1,
                    extra={"chapter_id": row["id"]},
                )
            )
        if ai or paid:
            logger.info(
                "Skipped %d AI-sponsored and %d coin-locked chapter(s) of %s",
                ai,
                paid,
                self.novel_url,
            )
        if not self.chapters:
            raise LNException("No free, non-AI chapters are available for this novel")
        self.volumes = [Volume(id=1)]
