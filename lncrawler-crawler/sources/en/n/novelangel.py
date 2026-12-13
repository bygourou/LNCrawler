"""novelangel.com — English translations of Chinese, Japanese and Korean novels (CUSTOM).

The site is a React front end on www.novelangel.com over a JSON API on
api.novelangel.com/api/v1. The API checks Referer/Origin, so both are sent.

- Catalog: /books?page=N&limit=M (paginated; ``pagination.totalPages``).
- Novel: /books/<slug> returns the record and its chapter list (``chapterNo``,
  ``title``, ``isLocked``). Chapters with ``isLocked`` set are paywalled (coin
  unlock) and are skipped and counted in the log.
- Bodies: /books/<slug>/chapters/<chapterNo> returns the HTML in ``data.chapter.content``.
- The API ignores the ``search`` parameter, so there is no usable site search;
  ``search_novel`` returns nothing and ``browse_novels`` walks the catalog.

The site describes its novels as "translated into English" (About and FAQ pages)
and sampled chapter bodies read as human-written prose, so no MTL stub.
"""

import html
import logging
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://www.novelangel.com"
_API = "https://api.novelangel.com/api/v1"
_HEADERS = {
    "Accept": "application/json",
    "Referer": f"{_SITE}/",
    "Origin": _SITE,
}
_PAGE_SIZE = 50
_MAX_PAGES = 50  # 50 x 50 books
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _unwrap(payload: Any) -> dict[str, Any]:
    """API responses nest the record under ``data``; accept both shapes."""
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return cast(dict[str, Any], payload["data"])
    return payload if isinstance(payload, dict) else {}


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return 0


def _tags(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(t).strip() for t in value if str(t).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _paragraphs(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines()]
    return "".join(f"<p>{html.escape(line)}</p>" for line in lines if line)


class NovelAngelCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [_SITE + "/", "https://api.novelangel.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[dict[str, Any]] | None = None

    # -- helpers ------------------------------------------------------- #

    def _api(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self.get_json(f"{_API}{path}", headers=_HEADERS, params=params)

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is not None:
            return self._catalog_cache

        books: dict[str, dict[str, Any]] = {}
        for page in range(1, _MAX_PAGES + 1):
            resp = self._api("/books", params={"page": page, "limit": _PAGE_SIZE}) or {}
            items = resp.get("data") if isinstance(resp, dict) else None
            items = [b for b in items or [] if isinstance(b, dict) and b.get("slug")]
            new = [b for b in items if b["slug"] not in books]
            for b in new:
                books[b["slug"]] = b
            total_pages = _as_int((resp.get("pagination") or {}).get("totalPages"))
            if not new or page >= total_pages:
                break

        if not books:
            raise LNException("novelangel: catalog is empty")
        self._catalog_cache = list(books.values())
        return self._catalog_cache

    def _slug_of(self, url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if "book" in parts:
            idx = parts.index("book")
            if idx + 1 < len(parts):
                return parts[idx + 1]
        raise LNException(f"Not a novel URL: {url}")

    def _novel_url(self, slug: str) -> str:
        return f"{_SITE}/book/{slug}"

    def _result(self, b: dict[str, Any]) -> SearchResult:
        info_parts: list[Any] = []
        if b.get("status"):
            info_parts.append(str(b["status"]).capitalize())
        info_parts.extend(_tags(b.get("tags"))[:4])
        return SearchResult(
            title=(b.get("title") or "").strip(),
            url=self._novel_url(b["slug"]),
            info=", ".join(info_parts) or None,
            cover=b.get("bookImage") or None,
        )

    # -- listings ------------------------------------------------------ #

    def search_novel(self, query: str) -> list[SearchResult]:
        # The API ignores the search parameter and the site search is a
        # front-end filter over the same catalog; browse_novels covers it.
        return []

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        ranked = sorted(
            self._catalog(), key=lambda b: _as_int(b.get("views")), reverse=True
        )
        return [self._result(b) for b in ranked[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = self._slug_of(self.novel_url)
        book = _unwrap(self._api(f"/books/{slug}"))
        if not book.get("title"):
            raise LNException(f"Novel not found: {self.novel_url}")

        self.novel_title = str(book["title"]).strip()
        self.novel_author = (book.get("author") or "").strip() or None
        self.novel_cover = book.get("bookImage") or None
        self.novel_synopsis = _paragraphs(book.get("description") or "")
        self.novel_tags = _tags(book.get("tags"))
        self.status = _STATUS.get(
            str(book.get("status") or "").lower(), NovelStatus.unknown
        )

        chapters = [c for c in book.get("chapters") or [] if isinstance(c, dict)]
        chapters.sort(key=lambda c: _as_int(c.get("chapterNo")))

        locked = 0
        seen = set()
        for c in chapters:
            no = _as_int(c.get("chapterNo"))
            if no <= 0 or no in seen:
                continue
            seen.add(no)
            if c.get("isLocked") is True:
                locked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/book/{slug}/chapter/{no}",
                    title=(c.get("title") or "").strip(),
                )
            )
        if locked:
            logger.info(
                "%s: skipped %d locked (coin) chapter(s)", self.novel_url, locked
            )

    # -- body ---------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        url = chapter.url or ""
        parts = [p for p in urlparse(url).path.split("/") if p]
        if "chapter" not in parts or parts.index("chapter") < 2:
            raise LNException(f"Bad chapter URL: {url}")
        slug = parts[parts.index("chapter") - 1]
        no = parts[parts.index("chapter") + 1]

        data = self._api(f"/books/{slug}/chapters/{no}") or {}
        chap = (data.get("data") or {}).get("chapter") or {}
        content = chap.get("content") or ""
        if chap.get("isLocked") is True or not content.strip():
            raise LockedChapter(f"Chapter is locked: {url}")
        return self.cleaner.extract_contents(self.make_soup(content).body)
