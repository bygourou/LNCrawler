"""Novelsocean (novelsocean.com): Next.js front end, per-chapter locks.

- Catalog: ``/api/novels?page=N&limit=100`` (JSON: ``novels``, ``total``). Search and
  browse filter that list locally.
- Novel: title, author, cover, synopsis, genres and status come from the catalog entry.
  The novel page is fetched only to find the build's route chunk.
- Chapters: the page's server action ``getChaptersByNovelSlug(slug, page, 70)``, POSTed
  to ``/novel/<slug>`` with a ``Next-Action`` header. The action id changes on every
  build, so it is read from the route chunk each session.
- Locked chapters (``isLocked``) are skipped and counted in the log.
- Body: the chapter page's ``content`` reference points to a ``T<hex length>,<html>``
  row of the flight payload.
"""

import html as htmllib
import json
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_payload, rsc_rows

logger = logging.getLogger(__name__)

_SITE = "https://novelsocean.com"
_PAGE_SIZE = 100
_MAX_CATALOG_PAGES = 10
_CHAPTERS_PER_PAGE = 70
_CHUNK = re.compile(r"static/chunks/app/novel/%5Bslug%5D/page-[0-9a-f]+\.js")
_ACTION = re.compile(r'"([0-9a-f]{40,})"[^"]{0,80}"getChaptersByNovelSlug"')
_CONTENT = re.compile(r'"content":"\$([0-9a-z]+)"')
_LEAD_HEADING = re.compile(
    r"^\s*<h[1-6][^>]*>(.*?)</h[1-6]\s*>", re.DOTALL | re.IGNORECASE
)
_LEAD_BOLD = re.compile(r"^\s*<(strong|b)>(.*?)</\1>(.*)$", re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
# A line break inside a word before a possessive ("Leon\n's") is a site wrap, not a space.
_SPLIT_POSSESSIVE = re.compile(r"(\w)\s*\n\s*(?=['’]\w)")
_STATUS = {
    "ONGOING": NovelStatus.ongoing,
    "COMPLETED": NovelStatus.completed,
    "HIATUS": NovelStatus.hiatus,
}


def _num(value: Any) -> str:
    value = float(value)
    return str(int(value)) if value.is_integer() else str(value)


def _plain(fragment: str) -> str:
    text = htmllib.unescape(_TAG.sub("", fragment))
    return " ".join(text.split()).casefold()


def _strip_leading_title(body: str, title: str) -> str:
    """Drop a heading at the top of the body that only repeats the chapter title.

    The site puts the title in an <h2> as ``<strong>Title</strong>First sentence``.
    The title is removed; any text after it is kept as a paragraph. A heading whose
    text is not the title is left alone.
    """
    want = _plain(title)
    if not want:
        return body
    m = _LEAD_HEADING.match(body)
    if not m:
        return body
    content = m.group(1)
    bold = _LEAD_BOLD.match(content)
    if bold:
        lead, rest = bold.group(2), bold.group(3)
    else:
        lead, rest = content, ""
    if _plain(lead) != want:
        return body
    tail = body[m.end() :]
    if not rest.strip():
        return tail
    return f"<p>{rest.strip()}</p>" + tail


class NovelsOceanCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://novelsocean.com/"]
    language = "en"

    # Per-instance caches, filled on first use.
    _novels: list[dict[str, Any]] | None = None
    _action: str | None = None

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- catalog -----------------------------------------------------

    def _catalog(self) -> list[dict[str, Any]]:
        if self._novels is None:
            out: list[dict[str, Any]] = []
            seen = set()
            for page in range(1, _MAX_CATALOG_PAGES + 1):
                data = self.get_json(
                    f"{_SITE}/api/novels?page={page}&limit={_PAGE_SIZE}&sortBy=createdAt-desc",
                    headers={"Referer": f"{_SITE}/novel"},
                )
                rows = [
                    n for n in data.get("novels") or [] if n.get("slug") not in seen
                ]
                if not rows:
                    break
                for n in rows:
                    seen.add(n["slug"])
                out += rows
                if len(rows) < _PAGE_SIZE:
                    break
            self._novels = out
        return self._novels

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or n["slug"]).strip(),
            url=f"{_SITE}/novel/{n['slug']}",
            info=(n.get("author") or None),
            cover=n.get("coverImage") or None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [n for n in self._catalog() if q in (n.get("title") or "").lower()]
        return [self._result(n) for n in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._catalog()[offset : offset + limit]]

    # ---- novel page --------------------------------------------------

    def _action_id(self, slug: str) -> str:
        if self._action is None:
            page = self.get_response(f"{_SITE}/novel/{slug}").text
            chunk = _CHUNK.search(page)
            if not chunk:
                raise LNException("Novel route chunk not found")
            js = self.get_response(f"{_SITE}/_next/{chunk.group(0)}").text
            action = _ACTION.search(js)
            if not action:
                raise LNException("getChaptersByNovelSlug action id not found")
            self._action = action.group(1)
        return self._action

    def _chapter_rows(self, slug: str, action: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        page, pages = 1, 1
        while page <= pages:
            payload = json.dumps([slug, page, _CHAPTERS_PER_PAGE])
            # requests takes a raw str body; the base signature only allows a mapping.
            text = self.post_response(
                f"{_SITE}/novel/{slug}",
                data=payload,  # type: ignore[arg-type]  # raw JSON str body; base signature narrower than requests  # ty: ignore[invalid-argument-type]  # same base-signature gap
                headers={
                    "Next-Action": action,
                    "Accept": "text/x-component",
                    "Content-Type": "text/plain;charset=UTF-8",
                    "Origin": _SITE,
                },
            ).text
            row = rsc_rows(text).get("1")
            if not isinstance(row, bytes) or not row.startswith(b"{"):
                raise LNException(f"Chapter list action returned no payload: {slug}")
            data = json.loads(row)
            rows += data.get("chapters") or []
            pages = int(data.get("totalPages") or 1)
            page += 1
        return rows

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        entry = next((n for n in self._catalog() if n.get("slug") == slug), None)
        if entry is None:
            raise LNException(f"Novel not in catalog: {slug}")

        self.novel_title = (entry.get("title") or slug).strip()
        self.novel_author = (entry.get("author") or "").strip()
        self.novel_cover = entry.get("coverImage") or None
        self.novel_synopsis = _SPLIT_POSSESSIVE.sub(
            r"\1", (entry.get("summary") or "").strip()
        )
        self.novel_tags = [
            g.strip() for g in entry.get("genres") or [] if g and g.strip()
        ]
        self.status = _STATUS.get(
            str(entry.get("status") or "").upper(), NovelStatus.unknown
        )
        self.is_adult = "18+" in self.novel_tags
        self.volumes = [Volume(id=1)]

        rows: dict[float, dict[str, Any]] = {}
        for r in self._chapter_rows(slug, self._action_id(slug)):
            rows.setdefault(float(r["number"]), r)

        locked = 0
        base = self.novel_url.rstrip("/")
        for number in sorted(rows):
            r = rows[number]
            if r.get("isLocked"):
                locked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{base}/chapter/{_num(number)}",
                    title=(r.get("title") or "").strip(),
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, skipped %d locked", slug, len(self.chapters), locked
        )

    # ---- body --------------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        payload = rsc_payload(self.get_response(chapter.url).text)
        ref = _CONTENT.search(payload)
        if not ref:
            raise LNException(f"Chapter content reference not found: {chapter.url}")
        body = rsc_rows(payload).get(ref.group(1))
        if not isinstance(body, str):
            raise LNException(f"Chapter content row not found: {chapter.url}")
        return _strip_leading_title(body, chapter.title or "")
