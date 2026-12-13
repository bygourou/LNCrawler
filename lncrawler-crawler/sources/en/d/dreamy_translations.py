"""dreamy-translations.com — Next.js App Router (RSC), human translations.

Routes (all server-rendered, no API):

* ``GET /series``                     full catalog (about 260 novels) in the RSC
                                      payload; browse and search read from it
* ``GET /novel/<slug>``               novel metadata (``project``) and the chapter
                                      list (``chapters``: id, title, index, free)
* ``GET /novel/<slug>/chapter/<n>``   chapter body in ``div.paragraph > p.line``

Each chapter carries a ``free`` flag. Locked chapters have no body in the page,
so they are left out of the chapter list and counted in the log. Measured on the
whole catalog: 3,724 of 39,718 chapters are locked (9.4%), so the site is not
treated as mostly paywalled.

Search is a local filter over the ``/series`` catalog: no search route was found.

``rsc_payload`` and ``rsc_objects`` are a generic App Router helper: they join
the ``self.__next_f.push`` flight chunks and cut balanced JSON objects out of
the result. They are kept identical to the copy in ``penguin_squad.py``.
"""

import logging
import re
from html import escape
from typing import Any, ClassVar, cast
from urllib.parse import quote

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_objects, rsc_payload

logger = logging.getLogger(__name__)

_SEARCH_LIMIT = 20
_OBJ_START = re.compile(r'\{"id":\d+,"title":')


# -- helpers --------------------------------------------------------------- #


def _names(value: Any) -> list[str]:
    """Names from a list of strings or dicts with a ``name`` key."""
    if isinstance(value, str):
        value = [s for s in value.split(",")]
    items = value if isinstance(value, list) else []
    names: list[str] = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


def _paragraphs(raw: str) -> str:
    """Synopsis text with one line per paragraph; HTML or plain text."""
    if "<" in raw:
        soup = BeautifulSoup(raw, "html.parser")
        parts = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not parts:
            parts = [soup.get_text(" ", strip=True)]
    else:
        parts = raw.splitlines()
    return "\n".join(part.strip() for part in parts if part.strip())


class DreamyTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://dreamy-translations.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _novel_slug(self, url: str = "") -> str:
        match = re.search(r"/novel/([^/?#]+)", url or self.novel_url)
        return match.group(1) if match else ""

    def _catalog(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(list[dict[str, Any]], cached)
        html = self.get_response(f"{self.home_url}series").text
        rows: list[dict[str, Any]] = []
        seen = set()
        for obj in rsc_objects(rsc_payload(html), _OBJ_START):
            slug = obj.get("slug")
            if not isinstance(slug, str) or not slug or "total_chapters" not in obj:
                continue
            if slug in seen:
                continue
            seen.add(slug)
            rows.append(obj)
        self._catalog_cache = rows
        return rows

    def _result(self, item: dict[str, Any]) -> SearchResult:
        slug = item["slug"]
        author = item.get("author")
        return SearchResult(
            title=str(item.get("title") or "").strip(),
            url=f"{self.home_url}novel/{quote(slug)}",
            info=str(author).strip() if author else None,
        )

    # -- Crawler API --------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        needle = (query or "").strip().lower()
        if not needle:
            return []
        results: list[SearchResult] = []
        for item in self._catalog():
            haystack = " ".join(
                str(item.get(key) or "") for key in ("title", "author")
            ).lower()
            if needle in haystack:
                results.append(self._result(item))
                if len(results) >= _SEARCH_LIMIT:
                    break
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(item) for item in self._catalog()[offset : offset + limit]]

    def read_novel_info(self) -> None:
        slug = self._novel_slug()
        if not slug:
            raise ValueError(f"Cannot determine novel slug from {self.novel_url!r}")
        url = f"{self.home_url}novel/{quote(slug)}"
        html = self.get_response(url).text
        soup = self.make_soup(html)
        payload = rsc_payload(html)
        objects = rsc_objects(payload, _OBJ_START)

        project = next(
            (o for o in objects if o.get("slug") == slug and "short_synopsis" in o),
            None,
        )
        if project is None:
            raise ValueError(f"No project data found for {url}")

        self.novel_title = str(project.get("title") or "").strip()
        self.novel_author = ", ".join(_names(project.get("author")))
        raw_synopsis = project.get("synopsis") or project.get("short_synopsis") or ""
        self.novel_synopsis = _paragraphs(str(raw_synopsis))

        genres = project.get("genres")
        tags = project.get("tags")
        self.genres = _names(genres)
        self.tags = _names(tags)
        self.novel_tags = self.genres + self.tags

        completed = project.get("completed")
        if completed is True:
            self.status = NovelStatus.completed
        elif completed is False:
            self.status = NovelStatus.ongoing
        else:
            self.status = NovelStatus.unknown

        meta = soup.select_one('meta[property="og:image"]')
        if isinstance(meta, Tag) and meta.get("content"):
            self.novel_cover = self.absolute_url(meta["content"])

        rows: dict[str, Any] = {}
        for obj in objects:
            if "index" in obj and "free" in obj and isinstance(obj.get("index"), int):
                rows.setdefault(obj["index"], obj)

        locked = 0
        self.volumes.append(Volume(id=1, title="Volume 1"))
        for index in sorted(rows):
            row = rows[index]
            if not row.get("free"):
                locked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=str(row.get("title") or "").strip(),
                    url=f"{url}/chapter/{index}",
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, %d locked chapters skipped",
            self.novel_title,
            len(self.chapters),
            locked,
        )
        if not self.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.make_soup(self.get_response(chapter.url).text)
        paragraphs: list[Any] = []
        for para in soup.select("div.paragraph p.line"):
            text = para.get_text(" ", strip=True)
            # Skip illustration-only lines, the "View Cover" link and the
            # "#N. Title" heading that repeats the chapter title.
            if not text or text == "View Cover" or re.match(r"^#+\s*\d", text):
                continue
            paragraphs.append(f"<p>{escape(text)}</p>")
        return "\n".join(paragraphs)
