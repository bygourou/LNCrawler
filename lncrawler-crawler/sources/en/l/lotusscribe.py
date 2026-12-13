"""lotusscribe.com — Next.js pages router (``__NEXT_DATA__``), human translations.

Routes (all server-rendered, no API):

* ``GET /``                            homepage: ``pageProps.novelInfo`` lists the
                                       novels, used for browse and search
* ``GET /novel/<slug>/``               novel metadata, translator and the chapter
                                       list (``novel_content``, a JSON string);
                                       chapter URLs are anchors on the page
* ``GET /novel/<slug>/<n>-<chapter>/`` chapter body in ``novel_content.content``

Paid chapters are skipped. Chapters whose ``published_time`` is still in the
future are skipped too: they have no body yet. Search is a local filter over the
homepage list, since no search route was found on the site.
"""

import json
import logging
import re
from datetime import UTC, datetime
from html import escape
from typing import Any, ClassVar, cast
from urllib.parse import quote

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_SEARCH_LIMIT = 20
_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_NOVEL_SLUG = re.compile(r"/novel/([^/?#]+)")


def _as_json(value: Any) -> Any:
    """Several pageProps values are JSON strings rather than objects."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def _int(value: Any) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return 0


def _is_future(value: Any, now: datetime) -> bool:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when > now


def _unique(values: Any) -> list[str]:
    out: list[str] = []
    for value in values:
        value = (value or "").strip()
        if value and value not in out:
            out.append(value)
    return out


class LotusScribeCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://lotusscribe.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _novel_slug(self, url: str = "") -> str:
        match = _NOVEL_SLUG.search(url or self.novel_url)
        return match.group(1) if match else ""

    def _fetch(self, url: str) -> tuple[Any, ...]:
        """HTML text and the ``pageProps`` from ``__NEXT_DATA__``."""
        html = self.get_response(url).text
        match = _NEXT_DATA.search(html)
        props: dict[str, Any] = {}
        if match:
            try:
                data = json.loads(match.group(1))
                props = (data.get("props") or {}).get("pageProps") or {}
            except ValueError:
                props = {}
        return html, props

    def _catalog(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(list[dict[str, Any]], cached)
        _, props = self._fetch(self.home_url)
        rows: list[dict[str, Any]] = []
        seen = set()
        for item in props.get("novelInfo") or []:
            slug = item.get("novel_title_slug")
            if not slug or slug in seen:
                continue
            seen.add(slug)
            rows.append(item)
        self._catalog_cache = rows
        return rows

    def _result(self, item: dict[str, Any]) -> SearchResult:
        slug = item["novel_title_slug"]
        image = item.get("image_path")
        author = (item.get("author") or "").strip()
        return SearchResult(
            title=(item.get("novel_title") or "").strip(),
            url=f"{self.home_url}novel/{quote(slug)}/",
            info=author or None,
            cover=self.absolute_url(image) if image else None,
        )

    def _html_paragraphs(self, raw: str) -> str:
        soup = self.make_soup(raw or "")
        parts = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not parts:
            parts = [soup.get_text(" ", strip=True)]
        return "\n".join(part for part in parts if part)

    # -- Crawler API --------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        needle = (query or "").strip().lower()
        if not needle:
            return []
        results: list[SearchResult] = []
        for item in self._catalog():
            haystack = " ".join(
                str(item.get(key) or "")
                for key in ("novel_title", "novel_title_original", "author")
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
        url = f"{self.home_url}novel/{quote(slug)}/"
        html, props = self._fetch(url)
        soup = self.make_soup(html)
        novel = props.get("novel") or {}

        self.novel_title = (novel.get("novel_title") or "").strip()
        self.novel_author = (novel.get("author") or "").strip()
        original = (novel.get("novel_title_original") or "").strip()
        self.alternative_titles = (
            [original] if original and original != self.novel_title else []
        )

        translator = props.get("novel_translator") or {}
        name = (
            (translator.get("translator_name") or "").strip()
            if isinstance(translator, dict)
            else ""
        )
        self.translators = [name] if name else []

        self.genres = _unique(str(novel.get("genre") or "").split(","))
        self.tags = _unique(str(novel.get("tags") or "").split(","))
        self.novel_tags = self.genres + self.tags

        image = novel.get("image_path")
        self.novel_cover = self.absolute_url(image) if image else None
        self.novel_synopsis = self._html_paragraphs(novel.get("synopsis") or "")

        status_tag = soup.select_one(".nd-status")
        key = (
            status_tag.get_text(strip=True).lower()
            if isinstance(status_tag, Tag)
            else ""
        )
        self.status = parse_status(key) or NovelStatus.unknown

        links: dict[int, str] = {}
        for anchor in soup.select(f'a[href*="/novel/{slug}/"]'):
            href = anchor.get("href") or ""
            match = re.search(rf"/novel/{re.escape(slug)}/(\d+)-", str(href))
            if match:
                links.setdefault(int(match.group(1)), self.absolute_url(href))

        rows = _as_json(props.get("novel_content")) or []
        if not isinstance(rows, list):
            rows = []

        now = datetime.now(UTC)
        paid = future = unlinked = 0
        self.volumes.append(Volume(id=1, title="Volume 1"))
        for row in sorted(rows, key=lambda r: _int(r.get("chapter_no"))):
            number = _int(row.get("chapter_no"))
            if _truthy(row.get("paid")):
                paid += 1
                continue
            if _is_future(row.get("published_time"), now):
                future += 1
                continue
            chapter_url = links.get(number)
            if not chapter_url:
                unlinked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=(row.get("chapter_title") or "").strip(),
                    url=chapter_url,
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, %d paid, %d not yet published, %d without link",
            self.novel_title,
            len(self.chapters),
            paid,
            future,
            unlinked,
        )
        if not self.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        _, props = self._fetch(chapter.url)
        content = _as_json(props.get("novel_content"))
        if not isinstance(content, dict) or _truthy(content.get("paid")):
            return ""
        soup = self.make_soup(content.get("content") or "")
        parts = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not parts:
            parts = [soup.get_text("\n", strip=True)]
        return "\n".join(f"<p>{escape(part)}</p>" for part in parts if part)
