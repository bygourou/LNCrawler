"""www.mythoriatales.com (Mythoria Tales) — English translated novels.

The site is a Next.js App Router app. Catalog, novel details and chapter bodies
are server actions: a POST to the page URL with a ``Next-Action`` header and a
JSON argument list. Action ids change with each deploy, so they are read at run
time from the JS chunks of the page that calls them (``_find_actions``). A stale
id is dropped and rediscovered once.

Free chapters are read anonymously. Premium chapters carry ``isPremium`` in the
chapter list and return no body without coins; they are skipped and counted.
Novels with no free chapter are still listed and yield no chapters.

The catalog is built weekly by ``warm_catalog`` (see ``lncrawl.core.catalog_cache``):
the site has no text search API, so search runs over that catalog.

Site copy describes the series as "Premium translated novels" and credits a named
translator per novel. No machine-translation disclosure was found.
"""

import html
import json
import logging
import random
import re
import time
from collections.abc import MutableMapping
from datetime import timedelta
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.utils.nextjs import rsc_rows

logger = logging.getLogger(__name__)

_PAGE_SIZE = 100  # the server caps every list at 100 items
_MAX_CATALOG_PAGES = 20
_MAX_CHAPTER_PAGES = 50
_MAX_SEARCH_RESULTS = 50
# Site category labels that mark adult novels.
_ADULT_TAGS = {"smut", "mature", "adult", "r-18"}

_CHUNK = re.compile(r'/_next/static/chunks/[^"\'\\\s<>]+?\.js')
_ACTION = re.compile(r'createServerReference\)?\(\s*"([0-9a-f]{40,})"[^"]*"([^"]*)"')
_SERIES_PATH = re.compile(r"/series/([^/?#]+)")
_CHAPTER_PATH = re.compile(r"/series/([^/?#]+)/chapter/(\d+)")
_REFERENCE = re.compile(r"^\$([0-9a-fA-F]+)$")
_CHAPTER_HEAD = re.compile(r"^chapter\s+\d+", re.IGNORECASE)
# Trimmed from each body line: ASCII white space, NBSP, ZWSP and BOM.
_BLANK = " \t\r\n\u00a0\u200b\ufeff"
# Message the site returns when a cached action id no longer exists.
_STALE = "Server action not found"

# Action name -> id, and JS chunk URL -> text. Shared by every crawler in the process.
_ACTIONS: dict[str, str] = {}
_CHUNKS: dict[str, str] = {}


def _json_row(raw: bytes) -> dict[str, Any]:
    """Data of the ``1:`` row of a server-action response.

    Long values such as synopses are text rows referenced from the JSON as
    ``"$<row id>"``.
    """
    rows = rsc_rows(raw)
    line = rows.get("1")
    if not isinstance(line, bytes):
        raise LNException("Unexpected server action response")
    try:
        body = json.loads(line)
    except ValueError:
        raise LNException("Unexpected server action response")
    if not isinstance(body, dict):
        raise LNException("Unexpected server action response")
    if not body.get("success"):
        error = str(body.get("error") or "").strip()
        raise LNException(
            f"Site returned an error: {error}"
            if error
            else "Server action returned an error"
        )
    data = body.get("data") or {}
    series = data.get("series")
    if isinstance(series, dict):
        description = series.get("description")
        reference = (
            _REFERENCE.match(description) if isinstance(description, str) else None
        )
        if reference:
            text = rows.get(reference.group(1))
            series["description"] = text if isinstance(text, str) else ""
    return data


def _body_text(raw: bytes) -> str | None:
    """Text of the first text row of a response, or None when there is none."""
    for value in rsc_rows(raw).values():
        if isinstance(value, str):
            return value
    return None


class MythoriaTalesCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://www.mythoriatales.com/",
        "https://mythoriatales.com/",
    ]
    language = "en"

    # -- server actions ------------------------------------------------ #

    def _find_actions(self, page_url: str, names: list[str]) -> None:
        """Fill ``_ACTIONS`` for ``names`` from the chunks linked by ``page_url``.

        Chunk text is kept in ``_CHUNKS``, so a chunk shared by two pages is
        fetched once per process.
        """
        missing = [n for n in names if n not in _ACTIONS]
        if not missing:
            return
        page = self.get_response(page_url).text
        for path in dict.fromkeys(_CHUNK.findall(page)):
            url = self.home_url.rstrip("/") + path
            text = _CHUNKS.get(url)
            if text is None:
                text = self.get_response(url).text
                _CHUNKS[url] = text
            for action_id, name in _ACTION.findall(text):
                _ACTIONS.setdefault(name, action_id)
            if all(n in _ACTIONS for n in names):
                return
        still = [n for n in names if n not in _ACTIONS]
        if still:
            raise LNException(f"Server action {still[0]} not found on {page_url}")

    def _post_action(
        self, page_url: str, name: str, args: list[Any]
    ) -> tuple[int, bytes]:
        headers = {
            "Next-Action": _ACTIONS[name],
            "Accept": "text/x-component",
            "Content-Type": "text/plain;charset=UTF-8",
            "Origin": self.home_url.rstrip("/"),
            "Referer": page_url,
        }
        try:
            resp = self.post_response(
                page_url,
                data=cast("MutableMapping[str, Any]", json.dumps(args)),
                headers=headers,
            )
        except Exception as exc:
            # HTTP error statuses raise with the response attached: keep its body.
            resp = getattr(exc, "response", None)
            if resp is None:
                raise
        return resp.status_code, resp.content

    def _raw_action(self, page_url: str, name: str, args: list[Any]) -> bytes:
        self._find_actions(page_url, [name])
        status, body = self._post_action(page_url, name, args)
        if status != 200 and (
            status == 404 or _STALE in body.decode("utf-8", "replace")
        ):
            # Stale id after a site deploy: forget every cached id and chunk, rediscover once.
            logger.info("%s: cached action id is stale, rediscovering", name)
            _ACTIONS.clear()
            _CHUNKS.clear()
            self._find_actions(page_url, [name])
            status, body = self._post_action(page_url, name, args)
        if status != 200:
            message = body.decode("utf-8", "replace").strip()[:200] or "no message"
            raise LNException(f"Server action {name} failed: HTTP {status}: {message}")
        return body

    def _json_action(self, page_url: str, name: str, args: list[Any]) -> dict[str, Any]:
        return _json_row(self._raw_action(page_url, name, args))

    # -- catalog ------------------------------------------------------- #

    def _series_page(self) -> str:
        return f"{self.home_url}series"

    def _record(self, item: dict[str, Any]) -> dict[str, Any] | None:
        slug = item.get("slug")
        if not slug or (item.get("novelType") or "novel") != "novel":
            return None
        recent = [
            c["chapterNumber"]
            for c in item.get("recentChapters") or []
            if isinstance(c, dict) and isinstance(c.get("chapterNumber"), int)
        ]
        return {
            "slug": slug,
            "title": (item.get("title") or "").strip(),
            "status": (item.get("status") or "").strip().lower(),
            "cover": item.get("featuredImage") or "",
            "latest": max(recent) if recent else None,
        }

    def _download_catalog(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        expected: int | None = None
        fetched = 0
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            if page > 1:
                time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            payload = self._json_action(
                self._series_page(), "getAllSeriesAction", [page, _PAGE_SIZE, {}]
            )
            items = payload.get("data") or []
            if expected is None:
                expected = int(payload.get("total") or 0)
                if not items:
                    raise LNException("Series catalog is empty")
            fetched += len(items)
            for item in items:
                if isinstance(item, dict):
                    rec = self._record(item)
                    if rec:
                        records.append(rec)
            total_pages = int(payload.get("totalPages") or 1)
            if not items or page >= total_pages:
                break
        else:
            raise LNException(f"Series catalog exceeds {_MAX_CATALOG_PAGES} pages")

        if expected is not None and fetched != expected:
            raise LNException(f"Series catalog incomplete: {fetched} of {expected}")
        return records

    def _fetch_all_novels(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            "mythoriatales_novels",
            self._download_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def warm_catalog(self) -> int:
        return len(self._fetch_all_novels(build=True))

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- listings ------------------------------------------------------ #

    def _novel_record(self, rec: dict[str, Any]) -> SearchResult:
        info = rec["status"] or "unknown"
        if rec.get("latest") is not None:
            info += f" · latest chapter {rec['latest']}"
        return SearchResult(
            title=rec["title"],
            url=f"{self.home_url}series/{rec['slug']}",
            info=info,
            cover=rec["cover"] or None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: list[SearchResult] = []
        for rec in self._fetch_all_novels():
            title = rec["title"].lower()
            if all(t in title for t in terms):
                results.append(self._novel_record(rec))
            if len(results) >= _MAX_SEARCH_RESULTS:
                break
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # Site order, as listed by the series page.
        records = self._fetch_all_novels()
        return [self._novel_record(r) for r in records[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        match = _SERIES_PATH.search(self.novel_url)
        if not match:
            raise LNException(f"Not a series URL: {self.novel_url}")
        slug = match.group(1)

        series: dict[str, Any] = {}
        rows: list[dict[str, Any]] = []
        total = 0
        page = 1
        while True:
            payload = self._json_action(
                self.novel_url, "getSeriesDetailsAction", [slug, page, _PAGE_SIZE]
            )
            if not series:
                series = payload.get("series") or {}
            total = total or int(payload.get("totalChapters") or 0)
            batch = [c for c in payload.get("chapters") or [] if isinstance(c, dict)]
            rows.extend(batch)
            total_pages = int(payload.get("totalPages") or 1)
            if not batch or page >= total_pages:
                break
            if page >= _MAX_CHAPTER_PAGES:
                if len(rows) < total:
                    logger.warning(
                        "%s: chapter list capped at %d pages, read %d of %d chapters",
                        slug,
                        page,
                        len(rows),
                        total,
                    )
                break
            page += 1
            time.sleep(random.uniform(0.5, 1.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
        if not series:
            raise LNException(f"No series data for '{slug}'")

        self.novel_title = (series.get("title") or "").strip()
        self.novel_author = (series.get("author") or "").strip() or "Unknown"
        if series.get("featuredImage"):
            self.novel_cover = series["featuredImage"]
        translator = (series.get("translatorName") or "").strip()
        if translator:
            self.translators = [translator]

        status = (series.get("status") or "").strip().lower()
        self.status = parse_status(status) or NovelStatus.unknown

        tags: list[Any] = []
        for value in series.get("categories") or []:
            value = str(value).strip()
            if value and value not in tags:
                tags.append(value)
        self.novel_tags = tags
        self.is_adult = any(t.lower() in _ADULT_TAGS for t in tags)

        description = series.get("description") or ""
        if description:
            soup = BeautifulSoup(description, "lxml")
            self.novel_synopsis = self.cleaner.extract_contents(soup)

        by_number: dict[int, dict[str, Any]] = {}
        for ch in rows:
            number = ch.get("chapterNumber")
            if isinstance(number, int):
                by_number.setdefault(number, ch)

        # Only the list's own premium flag locks a chapter. priceInCoins is not a
        # lock signal: free chapters carry a price too.
        free = [
            by_number[n]
            for n in sorted(by_number)
            if by_number[n].get("isPremium") is not True
        ]
        locked = len(by_number) - len(free)
        for ch in free:
            number = ch["chapterNumber"]
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=(ch.get("title") or "").strip() or f"Chapter {number}",
                    url=f"{self.home_url}series/{slug}/chapter/{number}",
                )
            )

        logger.info("%s: %d free chapters, %d locked skipped", slug, len(free), locked)
        if locked:
            logger.warning("%s: %d locked chapter(s) skipped", slug, locked)
        if not self.chapters:
            logger.warning("No free chapters for %s", self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        match = _CHAPTER_PATH.search(chapter.url)
        if not match:
            raise LNException(f"Not a chapter URL: {chapter.url}")
        slug, number = match.group(1), int(match.group(2))
        raw = self._raw_action(chapter.url, "getChapterBySlugAction", [slug, number])
        text = _body_text(raw)
        if text is None:
            raise LNException(
                f"No text returned for chapter {number} of {slug} (locked or removed)"
            )
        lines = [line.strip(_BLANK) for line in text.split("\n")]
        lines = [line for line in lines if line]
        # The body repeats the heading: "Chapter N" then the title, or the title alone.
        title = (chapter.title or "").strip()
        if lines and _CHAPTER_HEAD.match(lines[0]):
            lines = lines[1:]
        if lines and title and lines[0] == title:
            lines = lines[1:]
        if not lines:
            raise LNException(f"Chapter {number} of {slug} has no text")
        return "".join(f"<p>{html.escape(line, quote=False)}</p>" for line in lines)
