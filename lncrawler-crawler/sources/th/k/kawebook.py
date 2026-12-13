"""KaweBook (kawebook.com) - Thai web-novel platform (Nuxt SSR front end).

Route: the public JSON API on api.kawebook.com (``/v1/l/books`` needs the
``x-store: th`` header the site's own Thai storefront sends) for search,
ranking browse, novel metadata and the paginated chapter list; the
server-rendered chapter page for bodies (``div.chapter-view-root .content``).
No catalog cache is needed: the API has a real ``search=`` parameter and a
``sort=-rpToday`` ranking (the site's own "popular today" menu entry), each
paginated 10/50 per page over ~11k novels.

Fonts / glyph remapping: the site ships ``CSPraJad1/2`` @font-face rules, but
they are not applied to chapter text. The ``.content`` CSS is
``font-family:"Sarabun","Tahoma",sans-serif`` and headless Chromium computed
style on sampled chapters confirms Sarabun; no element carries the
``font-csprajad*`` classes and the browser never downloads the CSPraJad
files. Their cmap (parsed from the .woff) also maps the standard Thai block
(U+0E01-U+0E3A, U+0E3F-U+0E7B) directly - no codepoint remapping. Verified
2026-12 on 8 free chapters across 4 novels: raw SSR text is coherent Thai
(0 private-use chars, 0 replacement chars) and, whitespace-normalised, equals
the Chromium ``innerText`` of the same ``.content``. As a guard, a body whose
text is >1% private-use characters is refused rather than stored.

Locked chapters (``isFree`` false or ``canRead`` false in the chapter list:
coin/"กำลังใจ" or heart gated) are skipped and counted; their chapter page
marks the card ``reading-card--locked``, puts only a truncated free preview
in ``.content`` and shows an ``.unlock`` payment box, so
``download_chapter_body`` raises ``LockedChapter`` on those lock markers
instead of storing the preview. Missing/empty body text or >1% PUA is a
parse/decode failure (``LNException``), not a lock.

The chapter list is one flat API list (the SSR table of contents only previews
the first/last chunks), so no volumes are built: a "เล่มที่ N" (volume) prefix
stays part of the chapter title as the site gives it.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://www.kawebook.com/"
_API = "https://api.kawebook.com/v1"
# The Thai storefront header the web app sends (cookie ``store=th``); the
# books list endpoint rejects requests without it.
_HEADERS = {
    "Accept": "application/json",
    "Origin": _SITE.rstrip("/"),
    "Referer": _SITE,
    "x-store": "th",
}
# "Novel" book type (GET /l/book-types); comics (code 1003) share the catalog.
_NOVEL_TYPE = "e1da7e52-a869-4051-a129-ef86a04a2f99"
_NOVEL_TYPE_CODE = 1000
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MAX_CHAPTER_PAGES = 500
_PAGE_SIZE = 50
_MAX_SEARCH_PAGES = 20
_MAX_BROWSE_PAGES = 1000


def _is_novel(rec: dict[str, Any]) -> bool:
    book_type = rec.get("bookType")
    if not isinstance(book_type, dict):
        # Missing bookType = unknown, keep: search/browse already filter on
        # type=<novel> server-side, so a missing bookType there is a shape
        # gap in the row, not evidence the row is a comic.
        return True
    code = book_type.get("code")
    return code is None or code == _NOVEL_TYPE_CODE


class KaweBookCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [_SITE]
    language = "th"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _book_id(url: str) -> str:
        match = _UUID_RE.search(url or "")
        return match.group(0) if match else ""

    def _books_page(
        self, page: int, **params: Any
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        query = "&".join(f"{k}={v}" for k, v in params.items())
        suffix = f"?page={page}&pageSize={_PAGE_SIZE}"
        if query:
            suffix += f"&{query}"
        payload = self.get_json(f"{_API}/l/books{suffix}", headers=_HEADERS)
        if not isinstance(payload, dict) or not payload.get("success"):
            raise LNException(f"Book list failed (page {page})")
        rows: list[dict[str, Any]] = [
            r for r in (payload.get("data") or []) if isinstance(r, dict)
        ]
        meta_value = payload.get("meta")
        meta: dict[str, Any] = meta_value if isinstance(meta_value, dict) else {}
        return rows, meta

    def _result(self, rec: dict[str, Any]) -> SearchResult:
        info = ""
        total = rec.get("totalRelease")
        if total:
            info = f"{total} chapters"
        return SearchResult(
            title=unescape(str(rec.get("name") or "")).strip(),
            url=f"{_SITE}novel/{rec.get('id')}",
            info=info or None,
            cover=self.absolute_url(rec.get("coverImage"))
            if rec.get("coverImage")
            else None,
        )

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        results: list[SearchResult] = []
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            if len(results) >= 50:
                break
            rows, _meta = self._books_page(page, search=quote(query), type=_NOVEL_TYPE)
            novels = [r for r in rows if _is_novel(r) and r.get("id")]
            if not novels:
                break
            results.extend(self._result(r) for r in novels)
            if len(rows) < _PAGE_SIZE:
                break
        return results[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        # Slice in novel space: collect novels from page 1 until the window
        # [offset, offset+limit) is filled, then slice once. (Opening at the
        # page containing offset and slicing in absolute space would apply
        # offset twice and stall the harvest at ~100 novels.)
        results: list[SearchResult] = []
        for page in range(1, _MAX_BROWSE_PAGES + 1):
            if len(results) >= offset + limit:
                break
            rows, _meta = self._books_page(page, sort="-rpToday", type=_NOVEL_TYPE)
            if not rows:
                break
            results.extend(
                self._result(r) for r in rows if _is_novel(r) and r.get("id")
            )
            if len(rows) < _PAGE_SIZE:
                break
        return results[offset : offset + limit]

    # -- novel info ---------------------------------------------------- #

    def read_novel_info(self) -> None:
        book_id = self._book_id(self.novel_url)
        if not book_id:
            raise LNException(f"No book id in URL: {self.novel_url}")

        payload = self.get_json(f"{_API}/l/books/{book_id}", headers=_HEADERS)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise LNException(f"No book found for {self.novel_url}")
        if not _is_novel(data):
            raise LNException(f"Not a novel (comic?) on KaweBook: {self.novel_url}")

        self.novel_title = unescape(str(data.get("name") or "")).strip()
        if data.get("coverImage"):
            self.novel_cover = self.absolute_url(data["coverImage"])

        user_value = data.get("user")
        user: dict[str, Any] = user_value if isinstance(user_value, dict) else {}
        self.novel_author = unescape(
            str(user.get("name") or user.get("penName") or user.get("userName") or "")
        ).strip()

        excerpt = unescape(str(data.get("excerpt") or "")).strip()
        if excerpt:
            self.novel_synopsis = excerpt
        elif data.get("synopsis"):
            self.novel_synopsis = self.cleaner.extract_contents(
                self.make_soup(str(data["synopsis"])).body
            )

        self.status = (
            NovelStatus.completed if data.get("isFinish") else NovelStatus.ongoing
        )

        category = data.get("bookCategory")
        genre = ""
        if isinstance(category, dict):
            names_value = category.get("names")
            names: dict[str, Any] = names_value if isinstance(names_value, dict) else {}
            genre = unescape(str(names.get("th") or category.get("name") or "")).strip()
        self.genres = [genre] if genre else []
        self.tags = [
            unescape(str(t.get("name"))).strip()
            for t in (data.get("bookTags") or [])
            if isinstance(t, dict) and t.get("name")
        ]

        level_text = str(data.get("bookLevelText") or "").lower()
        self.is_adult = any(
            marker in level_text for marker in ("restrict", "adult", "18")
        )

        translators: list[str] = []
        for credit in data.get("credits") or []:
            if not isinstance(credit, dict):
                continue
            # "ผู้แปล" (translator; the site also misspells it "ผู้แแปล").
            if "แปล" not in str(credit.get("role") or ""):
                continue
            cuser_value = credit.get("user")
            cuser: dict[str, Any] = cuser_value if isinstance(cuser_value, dict) else {}
            name = unescape(str(cuser.get("name") or "")).strip()
            if name and name not in translators:
                translators.append(name)
        self.translators = translators

        locked = 0
        seen: set[str] = set()
        page = 1
        pages: int | None = None
        while page <= _MAX_CHAPTER_PAGES:
            if pages is not None and page > pages:
                break
            payload = self.get_json(
                f"{_API}/l/books/{book_id}/chapters?page={page}", headers=_HEADERS
            )
            if not isinstance(payload, dict) or not payload.get("success"):
                raise LNException(f"Chapter list failed for {self.novel_url}")
            rows: list[dict[str, Any]] = [
                r for r in (payload.get("data") or []) if isinstance(r, dict)
            ]
            if not rows:
                break
            meta_value = payload.get("meta")
            meta: dict[str, Any] = meta_value if isinstance(meta_value, dict) else {}
            if isinstance(meta.get("pages"), int):
                pages = meta["pages"]
            for row in rows:
                chapter_id = str(row.get("id") or "")
                if not chapter_id or chapter_id in seen:
                    continue
                seen.add(chapter_id)
                if row.get("isDeleted"):
                    continue
                if not row.get("isFree") or not row.get("canRead"):
                    locked += 1
                    continue
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=unescape(str(row.get("name") or "")).strip(),
                        url=f"{_SITE}novel/chapter/{chapter_id}",
                    )
                )
            page += 1

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        logger.info("Found %d chapters of %s", len(self.chapters), self.novel_url)

    # -- chapter body -------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        content: Tag | None = None
        if soup is not None:
            # Locked pages carry a truncated free preview in .content (bare
            # text ending "..."), the reading-card--locked class and an
            # .unlock payment box; free pages have none of these.
            if soup.select_one(".reading-card--locked, .chapter-view-root .unlock"):
                raise LockedChapter(f"Locked chapter: {chapter.url}")
            content = soup.select_one(".chapter-view-root .content")
        if content is None or not content.get_text(strip=True):
            raise LNException(f"No chapter body: {chapter.url}")

        body = self.cleaner.extract_contents(content)
        text = content.get_text(" ", strip=True)
        pua = sum(1 for ch in text if 0xE000 <= ord(ch) <= 0xF8FF)
        if not body or (text and pua / len(text) > 0.01):
            raise LNException(f"Unreadable chapter body: {chapter.url}")
        return body
