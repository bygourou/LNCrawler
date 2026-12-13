"""ichijoutranslations.com — Spanish translations (SPA over a JSON API).

The site is a single-page app. Its public API at ``api.ichijoutranslations.com/api``
answers without a token for catalog, work, volume and chapter-reader reads. Only
light novels and web novels are listed here; manga, manhwa and manhua are skipped.

The site lists about 95 of its 150 novels with volumes but no chapters, and the
works-catalog listing carries no chapter count. A novel is therefore kept in the
catalog only when its volume listing has at least one chapter. That check costs
one request per novel, so it is cached on disk (``warm_catalog``); search and
browse read the cache only.

Chapter bodies come from ``/home/<chapterId>/reader``, a TipTap JSON document
converted to HTML here. Every listed chapter is free: no lock flag was seen, and
a chapter the reader does not serve raises instead of being saved empty.
"""

import logging
import random
import re
import time
from datetime import timedelta
from html import escape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

API = "https://api.ichijoutranslations.com/api"
SITE = "https://ichijoutranslations.com"
HEADERS = {
    "Accept": "application/json",
    "Origin": SITE,
    "Referer": SITE + "/",
}
_CATALOG_KEY = "ichijoutranslations_novels"
NOVEL_TYPES = {"light_novel", "web_novel"}
MAX_CATALOG_PAGES = 10
# The site had 55 novels with chapters when this was written; far fewer means a bad listing.
_MIN_NOVELS = 20
STATUS_MAP = {
    "in-translation": NovelStatus.ongoing,
    "on-broadcast": NovelStatus.ongoing,
    "unconfirmed-volume": NovelStatus.ongoing,
    "vol-confirm": NovelStatus.ongoing,
    "finalized": NovelStatus.completed,
}


def _text(node: Any) -> str:
    return node if isinstance(node, str) else ""


class IchijouTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://ichijoutranslations.com/",
        "https://www.ichijoutranslations.com/",
    ]
    language = "es"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _api(self, path: str) -> dict[str, Any]:
        return cast(dict[str, Any], self.get_json(f"{API}{path}", headers=HEADERS))

    def _work_url(self, work: dict[str, Any]) -> str:
        return f"{SITE}/obras/{work['id']}-{work['slug']}"

    def _is_novel(self, work: dict[str, Any]) -> bool:
        return (work.get("type") or {}).get("code") in NOVEL_TYPES and not work.get(
            "isPrivate"
        )

    def _catalog_page(
        self, page: int, limit: int = 100, search: str = ""
    ) -> dict[str, Any]:
        q = f"&search={quote_plus(search)}" if search else ""
        return cast(
            dict[str, Any],
            self._api(
                f"/home/works-catalog?page={page}&limit={limit}"
                f"&sortBy=title&sortOrder=ASC{q}"
            )["data"],
        )

    def _volumes(self, work_id: int) -> list[dict[str, Any]]:
        content = self._api(
            f"/home/getContentWork/work/{work_id}?mode=chapter&page=1&limit=100"
        )["data"]
        return content.get("volumes") or []

    def _record(self, rec: dict[str, Any]) -> SearchResult:
        info = f"{rec['chapters']} chapters"
        if rec.get("status"):
            info = f"{rec['status']}, {info}"
        # No cover here: the listing's image URLs are signed and expire after an hour,
        # so they cannot be cached for a week. read_novel_info sets the cover.
        return SearchResult(title=rec["title"], url=rec["url"], info=info)

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        works: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._catalog_page(page)
            items = data.get("data") or []
            if page == 1 and not items:
                raise LNException("Ichijou works catalog is empty")
            works.extend(w for w in items if self._is_novel(w))
            if not (data.get("meta") or {}).get("hasNext"):
                break
            if page >= MAX_CATALOG_PAGES:
                raise LNException(
                    "Ichijou works catalog has more pages than the cap; catalog not updated"
                )
            page += 1
            time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive

        novels: list[dict[str, Any]] = []
        skipped = 0
        for work in works:
            time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            # A failed request raises: a partial catalog must not be cached.
            chapters = sum(
                len(v.get("chapters") or []) for v in self._volumes(work["id"])
            )
            if chapters == 0:
                skipped += 1
                continue
            status = (work.get("publicationStatus") or {}).get("name")
            novels.append(
                {
                    "id": work["id"],
                    "title": (work.get("title") or "").strip(),
                    "url": self._work_url(work),
                    "status": status,
                    "chapters": chapters,
                }
            )
        logger.info(
            "Ichijou catalog: %d novels with chapters, %d without chapters left out",
            len(novels),
            skipped,
        )
        if len(novels) < _MIN_NOVELS:
            raise LNException(
                f"Only {len(novels)} novels with chapters found; catalog not updated"
            )
        return novels

    def _catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            _CATALOG_KEY,
            self._build_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def warm_catalog(self) -> int:
        return len(self._catalog(build=True))

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        known = {rec["id"]: rec for rec in self._catalog()}
        data = self._catalog_page(1, limit=50, search=query)
        results: list[SearchResult] = []
        for work in data.get("data") or []:
            rec = known.get(work.get("id"))
            if rec is None or not self._is_novel(work):
                continue
            results.append(self._record(rec))
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._record(r) for r in self._catalog()[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug_path = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        m = re.match(r"^(\d+)", slug_path)
        if not m:
            raise LNException(f"No work id in URL: {self.novel_url}")
        work_id = int(m.group(1))

        work = self._api(f"/home/works/{work_id}")["data"]
        self.novel_title = work["title"]
        self.novel_synopsis = (work.get("synopsis") or "").replace("\r\n", "\n").strip()

        status = (work.get("publicationStatus") or {}).get("code")
        if status in STATUS_MAP:
            self.status = STATUS_MAP[status]
        elif status and ("pause" in status or "hiatus" in status):
            self.status = NovelStatus.hiatus

        for img in work.get("workImages") or []:
            if img.get("imageTypeCode") == "cover" and img.get("imageUrl"):
                self.novel_cover = img["imageUrl"]
                break

        volumes = self._volumes(work_id)
        chapter_id = 0
        vol_no = 0
        for vol in sorted(volumes, key=lambda v: v.get("orderIndex") or 0):
            chapters = vol.get("chapters") or []
            if not chapters:
                continue
            vol_no += 1
            self.volumes.append(
                Volume(
                    id=vol_no,
                    title=(vol.get("title") or "").strip() or f"Volumen {vol_no}",
                )
            )
            for c in sorted(chapters, key=lambda x: x.get("orderIndex") or 0):
                chapter_id += 1
                self.chapters.append(
                    Chapter(
                        id=chapter_id,
                        url=f"{API}/home/{c['id']}/reader",
                        title=(c.get("title") or "").strip(),
                        volume=vol_no,
                    )
                )

        if not self.chapters:
            raise LNException(f"No chapters listed for work {work_id}")

    def download_chapter_body(self, chapter: Chapter) -> str:
        resp = self.get_response(chapter.url, headers=HEADERS)
        if resp.status_code != 200:
            raise LNException(f"Chapter not served ({resp.status_code}): {chapter.url}")
        doc = (resp.json().get("data") or {}).get("content") or {}
        html = self._tiptap_to_html(doc)
        if not html.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return html

    # -- TipTap -> HTML ------------------------------------------------ #

    def _tiptap_to_html(self, node: dict[str, Any]) -> str:
        kind = node.get("type")
        children = "".join(self._tiptap_to_html(c) for c in node.get("content") or [])
        if kind == "doc":
            return children
        if kind == "text":
            out = escape(_text(node.get("text")), quote=False)
            for mark in node.get("marks") or []:
                if mark.get("type") == "bold":
                    out = f"<strong>{out}</strong>"
                elif mark.get("type") == "italic":
                    out = f"<em>{out}</em>"
            return out
        if kind == "paragraph":
            return f"<p>{children}</p>" if children.strip() else ""
        if kind == "heading":
            level = min(max(int((node.get("attrs") or {}).get("level") or 2), 1), 6)
            return f"<h{level}>{children}</h{level}>"
        if kind == "hardBreak":
            return "<br/>"
        if kind == "blockquote":
            return f"<blockquote>{children}</blockquote>"
        if kind == "horizontalRule":
            return "<hr/>"
        if kind in ("bulletList", "orderedList"):
            tag = "ul" if kind == "bulletList" else "ol"
            return f"<{tag}>{children}</{tag}>"
        if kind == "listItem":
            return f"<li>{children}</li>"
        if kind in ("inlineImage", "image"):
            attrs = node.get("attrs") or {}
            urls = attrs.get("urls") or {}
            src = urls.get("original") or attrs.get("src") or ""
            if not src:
                return ""
            return f'<p><img src="{escape(src, quote=True)}"/></p>'
        return children
