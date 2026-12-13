"""Mochistar (mochistar.org) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

- Only ``mochistar.org`` is used. ``mochistar.com`` answers HTTP 402 ("Store unavailable")
  on every path, so it is not in ``base_url``.
- The story and chapter HTML pages sit behind a Cloudflare "Just a moment" challenge
  (HTTP 403) for this client, so everything is read from the public WP REST API:
  - Catalog: ``/wp-json/wp/v2/webnovel`` (``_embed`` gives the cover, translator,
    genre, category and status terms in the same call).
  - Chapters: ``/wp-json/wp/v2/chapter``. The API cannot filter chapters by novel, so the
    whole chapter index is read once per run (pages of 100, stopped by
    ``X-WP-TotalPages``) and grouped by ``novel_id``.
  - Body: ``chapter/<id>`` ``content.rendered``.
- Locks: a chapter whose ``content.protected`` is true is a password-protected post. Its
  body is withheld from the API (empty ``rendered``). Such chapters are left out of the
  chapter list and counted in the log.
"""

import html
import logging
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hiatus": NovelStatus.hiatus,
}


class MochistarCrawler(WPWebnovelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://mochistar.org/"]
    language = "en"
    catalog_embed = "_embed"
    catalog_max_pages = None

    def initialize(self) -> None:
        super().initialize()
        self._chapter_index: dict[int, list[dict[str, Any]]] | None = None
        self._body_ids: dict[str, int] = {}
        self._skipped_locked = 0

    # -- catalog ------------------------------------------------------- #

    @staticmethod
    def _term_names(w: dict[str, Any], taxonomy: str) -> list[str]:
        names: list[str] = []
        for group in (w.get("_embedded") or {}).get("wp:term") or []:
            for term in group or []:
                if term.get("taxonomy") == taxonomy:
                    names.append(unescape(term.get("name", "")).strip())
        return [n for n in names if n]

    @staticmethod
    def _embedded_cover(rec: dict[str, Any]) -> str | None:
        try:
            return rec["_embedded"]["wp:featuredmedia"][0]["source_url"] or None
        except KeyError, IndexError, TypeError:
            return None

    def _result(self, rec: dict[str, Any]) -> SearchResult:
        status = self._term_names(rec, "novel_status")
        return SearchResult(
            title=unescape(rec.get("title", {}).get("rendered", "")).strip(),
            url=rec["link"],
            info=status[0] if status else "",
            cover=self._embedded_cover(rec),
        )

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        recs = self.get_json(f"{self.api}webnovel?slug={quote_plus(slug)}&_embed")
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {self.novel_url}")
        w = recs[0]

        self.novel_title = unescape(w.get("title", {}).get("rendered", "")).strip()
        self.novel_cover = self._embedded_cover(w)
        self.novel_synopsis = self._clean_html(w.get("content", {}).get("rendered", ""))
        self.translators = self._term_names(w, "novel_translator")
        # the series name is also a category term: it is not a tag
        self.novel_tags = [
            t
            for t in self._term_names(w, "novel_genre")
            + self._term_names(w, "novel_category")
            if t.lower() != self.novel_title.lower()
        ]
        status = self._term_names(w, "novel_status")
        if status:
            self.status = _STATUS_MAP.get(status[0].lower(), NovelStatus.unknown)

        self.volumes = [Volume(id=1)]
        index = self._index_for(w["id"])
        skipped = 0
        for rec in index:
            if rec["protected"]:
                skipped += 1
                continue
            chapter = Chapter(
                id=len(self.chapters) + 1,
                volume=1,
                url=rec["link"],
                title=unescape(rec["title"]).strip() or f"Chapter {rec['num']}",
            )
            self._body_ids[chapter.url] = rec["id"]
            self.chapters.append(chapter)
        if skipped:
            logger.info(
                "Skipped %d locked (password-protected) chapter(s) of %s",
                skipped,
                self.novel_url,
            )

    def _index_for(self, novel_id: int) -> list[dict[str, Any]]:
        if self._chapter_index is None:
            self._chapter_index = self._load_chapter_index()
        return self._chapter_index.get(novel_id, [])

    def _load_chapter_index(self) -> dict[int, list[dict[str, Any]]]:
        index: dict[int, list[dict[str, Any]]] = {}
        fields = "id,link,novel_id,chapter_number,title,content"
        page, total = 1, 1
        while page <= total:
            resp = self.get_response(
                f"{self.api}chapter?per_page=100&page={page}&_fields={fields}"
            )
            total = int(resp.headers.get("X-WP-TotalPages", page))
            data = resp.json()
            if not isinstance(data, list):
                break
            for e in data:
                index.setdefault(e["novel_id"], []).append(
                    {
                        "id": e["id"],
                        "link": e["link"],
                        "num": e.get("chapter_number") or 0,
                        "title": (e.get("title") or {}).get("rendered", ""),
                        "protected": bool((e.get("content") or {}).get("protected")),
                    }
                )
            page += 1
        for recs in index.values():
            recs.sort(key=lambda r: r["num"])
        return index

    # -- body ---------------------------------------------------------- #

    @staticmethod
    def _clean_html(rendered: str) -> str:
        # plain paragraphs: the editor's <span style=...> wrappers are dropped
        soup = BeautifulSoup(f"<div>{rendered}</div>", "lxml")
        paras = [
            p.get_text(" ", strip=True)
            for p in soup.select("p")
            if p.get_text(strip=True)
        ]
        if not paras and soup.get_text(strip=True):
            paras = [soup.get_text(" ", strip=True)]
        return "\n".join(f"<p>{html.escape(t)}</p>" for t in paras)

    def download_chapter_body(self, chapter: Chapter) -> str:
        chapter_id = self._body_ids.get(chapter.url)
        if chapter_id is None:
            raise LNException(f"Unknown chapter id for {chapter.url}")
        data = self.get_json(f"{self.api}chapter/{chapter_id}?_fields=id,content")
        content = data.get("content") or {}
        if content.get("protected"):
            raise LockedChapter(f"Locked (password-protected) chapter: {chapter.url}")
        rendered = content.get("rendered") or ""
        if not rendered.strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        soup = BeautifulSoup(f"<div>{rendered}</div>", "lxml")
        return self.cleaner.extract_contents(soup.div)
