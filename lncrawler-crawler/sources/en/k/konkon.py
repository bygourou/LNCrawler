"""Konkon (konkon.ink): Nuxt SSR front end over a Laravel JSON API, English web novels.

- Novel: /read/<slug> is server rendered. Its __NUXT_DATA__ payload (devalue format)
  holds the novel record (title, author_name, description, genres, tags, novel_status,
  featured_image_key) and its volumes with their chapter lists.
- Chapters with is_locked set are scheduled releases not yet published; they are skipped
  and counted. The anonymous listing reports user_has_access=False for every chapter, so
  only is_locked is used to filter.
- Bodies: GET api-k.konkon.ink/api/public/chapters/<id> returns the chapter HTML in
  data.content (anonymous access works for released chapters).
- Search: api-k.konkon.ink/api/public/search?q=&page= (empty query returns nothing).
- Browse: api-k.konkon.ink/api/public/novels returns the whole catalogue in one call
  (limit is ignored); ranked here by total_views.
- Covers: api-k.konkon.ink/api/media/k/<base64 of the storage key>.
"""

import base64
import json
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.utils.devalue import devalue_loads

logger = logging.getLogger(__name__)

_SITE = "https://konkon.ink"
_API = "https://api-k.konkon.ink"
_NUXT_DATA = re.compile(
    r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)
_CHAPTER_ID = re.compile(r"/read/chapter/(\d+)")
_EMPTY_P = re.compile(
    r"<p\b[^>]*>(?:\s|&nbsp;|<br\s*/?>|</?span[^>]*>)*</p>", re.IGNORECASE
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_ADULT_TAGS = {"r18", "rated 18", "adult"}
_MAX_SEARCH_PAGES = 5  # 5 x 10 = MAX_RESULTS_PER_SOURCE (50)


def _nuxt_payload(html: str) -> Any:
    match = _NUXT_DATA.search(html)
    if not match:
        raise LNException("Nuxt payload not found")
    return devalue_loads(json.loads(match.group(1)))


def _find_dicts(
    node: Any, pred: Any, acc: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        if pred(node):
            acc.append(node)
        for v in node.values():
            _find_dicts(v, pred, acc)
    elif isinstance(node, list):
        for v in node:
            _find_dicts(v, pred, acc)
    return acc


def _cover_url(key: str | None) -> str | None:
    if not key:
        return None
    token = base64.b64encode(key.encode("utf-8")).decode("ascii")
    return f"{_API}/api/media/k/{token}"


def _names(items: Any) -> list[str]:
    out: list[str] = []
    for item in items or []:
        if isinstance(item, dict) and item.get("name"):
            out.append(str(item["name"]).strip())
    return out


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return 0


class KonkonCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://konkon.ink/",
        "https://api-k.konkon.ink/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog_cache: list[dict[str, Any]] | None = None

    def _api(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self.get_json(
            f"{_API}{path}",
            headers={"Accept": "application/json", "Referer": f"{_SITE}/"},
            params=params,
        )

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            data = self._api("/api/public/novels", params={"limit": 80}) or {}
            items = data.get("data") if isinstance(data, dict) else data
            items = items if isinstance(items, list) else []
            self._catalog_cache = [n for n in items if n.get("slug")]
        return self._catalog_cache

    def _result(self, n: dict[str, Any]) -> SearchResult:
        info = ", ".join(_names(n.get("genres"))[:4]) or None
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=f"{_SITE}/read/{n['slug']}",
            info=info,
            cover=_cover_url(
                n.get("featured_image_thumb_medium_key") or n.get("featured_image_key")
            ),
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip()
        if not q:
            return []
        results: list[SearchResult] = []
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            data = self._api("/api/public/search", params={"q": q, "page": page}) or {}
            items = data.get("results") or []
            results.extend(self._result(n) for n in items if n.get("slug"))
            meta = data.get("meta") or {}
            if not items or page >= _as_int(meta.get("last_page")):
                break
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        ranked = sorted(
            self._catalog(), key=lambda n: _as_int(n.get("total_views")), reverse=True
        )
        return [self._result(n) for n in ranked[offset : offset + limit]]

    def read_novel_info(self) -> None:
        page = _nuxt_payload(self.get_response(self.novel_url).text)
        novels = _find_dicts(page, lambda d: "novel_status" in d and "slug" in d, [])
        if not novels:
            raise LNException(f"Novel not found: {self.novel_url}")
        novel = novels[0]

        self.novel_title = (novel.get("title") or "").strip()
        self.novel_author = (novel.get("author_name") or "").strip() or None
        self.novel_cover = _cover_url(novel.get("featured_image_key"))
        self.novel_synopsis = self.cleaner.extract_contents(
            self.make_soup(novel.get("description") or "").body
        )
        self.novel_tags = _names(novel.get("genres")) + _names(novel.get("tags"))
        self.is_adult = any(t.lower() in _ADULT_TAGS for t in self.novel_tags)
        self.status = _STATUS.get(
            str(novel.get("novel_status") or ""), NovelStatus.unknown
        )

        volumes = _find_dicts(
            novel.get("volumes") or [],
            lambda d: "chapters" in d and "order" in d,
            [],
        )
        volumes.sort(key=lambda v: _as_int(v.get("order")))

        locked = 0
        for vol in volumes:
            vol_title = str(vol.get("title") or "").strip() or None
            chapters = [c for c in (vol.get("chapters") or []) if isinstance(c, dict)]
            chapters.sort(key=lambda c: _as_int(c.get("sort_order")))
            for c in chapters:
                if c.get("is_locked") is True or not c.get("id"):
                    locked += 1
                    continue
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        url=f"{_SITE}/read/chapter/{c['id']}/{c.get('slug') or ''}",
                        title=(c.get("title") or "").strip(),
                        volume=_as_int(vol.get("order")),
                        volume_title=vol_title,
                    )
                )
        if locked:
            logger.info(
                "%s: skipped %d locked/scheduled chapter(s)", self.novel_url, locked
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        m = _CHAPTER_ID.search(chapter.url or "")
        if not m:
            raise LNException(f"No chapter id in {chapter.url}")
        resp = self._api(f"/api/public/chapters/{m.group(1)}") or {}
        data = resp.get("data") if isinstance(resp, dict) else None
        data = data if isinstance(data, dict) else {}
        if data.get("is_locked") is True or not data.get("content"):
            raise LockedChapter(f"Chapter is locked: {chapter.url}")
        return _EMPTY_P.sub("", data["content"])
