"""moonlightteatime.com — Next.js App Router, human translations from Chinese.

Routes:

* ``GET {API}/novels?page=N&limit=20``          catalog (``novels``, ``total``)
* ``GET {API}/novels/suggestions?q=<text>``     search (``suggestions``)
* ``GET {API}/novels/<slug>``                   novel metadata (``novel``)
* ``GET /novel/<slug>``                         chapter list, in the RSC payload
* ``GET /novel/<slug>/chapter-<n>``             chapter body, in one RSC text block

``API`` is the public backend the site's own front end calls
(``moonlight-teatime-production.up.railway.app/api``); no login or key is needed.

Chapters are sold for coins. A chapter with ``coin_price > 0`` (and not an
event-free or purchased one) has no body in the page, only a "Login to Unlock"
wall, so it is left out of the chapter list and counted in the log. Measured on
the catalog: 544 of 3,196 chapters across the nine novels are priced (17%); one
novel, the 111-chapter "Personal Makeup Artist For A Top Celebrity", is 60%
priced and keeps only its first 44 chapters.

The chapter body is the HTML of one RSC text block (``<id>:T<hex-bytes>,``):
``<span>`` runs separated by ``<br />`` pairs, one run per paragraph.
"""

import html as html_lib
import logging
import re
from typing import Any, ClassVar
from urllib.parse import quote

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_objects, rsc_payload, rsc_rows

logger = logging.getLogger(__name__)

API = "https://moonlight-teatime-production.up.railway.app/api"
_PAGE_SIZE = 20
_MAX_CATALOG_PAGES = 20
_CHAPTER_START = re.compile(r'\{"id":"[0-9a-f-]{36}","chapter_number":\d+,')
_BR_RUN = re.compile(r"(?:<br\s*/?>\s*)+", re.IGNORECASE)


# -- helpers --------------------------------------------------------------- #


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


_SYNOPSIS_TAIL = re.compile(
    r"\s*(?:Update Schedule For Free Chapter|Translator\s*:|Please read my translation)",
    re.IGNORECASE,
)


def _strip_summary(synopsis: str, title: str) -> str:
    """Blurb only: drop the 'Summary of <title> :' label and the translator tail."""
    text = (synopsis or "").strip()
    for label in (f"Summary of {title} :", f"Summary of {title}:"):
        if text.startswith(label):
            text = text[len(label) :].strip()
            break
    else:
        text = re.sub(r"^Summary of .+? : ", "", text, count=1).strip()
    tail = _SYNOPSIS_TAIL.search(text)
    if tail:
        text = text[: tail.start()].strip()
    return text


def _body_html(block: str) -> str:
    """Chapter HTML block to one ``<p>`` per ``<br />`` run."""
    paragraphs: list[Any] = []
    for piece in _BR_RUN.split(block):
        text = _clean(BeautifulSoup(piece, "html.parser").get_text(" ", strip=True))
        if text:
            paragraphs.append(f"<p>{html_lib.escape(text)}</p>")
    return "\n".join(paragraphs)


def _is_locked(chapter: dict[str, Any]) -> bool:
    price = chapter.get("coin_price") or 0
    return (
        price > 0
        and not chapter.get("is_event_free")
        and not chapter.get("is_purchased")
    )


class MoonlightTeatimeCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://moonlightteatime.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _novel_slug(self, url: str = "") -> str:
        match = re.search(r"/novel/([^/?#]+)", url or self.novel_url)
        return match.group(1) if match else ""

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}novel/{quote(slug)}"

    def _result(self, item: dict[str, Any]) -> SearchResult | None:
        slug = str(item.get("slug") or "").strip()
        if not slug:
            return None
        info_parts = [_clean(item.get("author")), _clean(item.get("status"))]
        cover = item.get("cover_url") or None
        return SearchResult(
            title=_clean(item.get("title")),
            url=self._novel_url(slug),
            info=" | ".join(part for part in info_parts if part) or None,
            cover=str(cover) if cover else None,
        )

    # -- Crawler API --------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = self.get_json(f"{API}/novels/suggestions?q={quote(query)}")
        results: list[SearchResult] = []
        for item in (data or {}).get("suggestions") or []:
            result = self._result(item)
            if result is not None:
                results.append(result)
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        wanted = offset + limit
        rows: list[SearchResult] = []
        page = 1
        while len(rows) < wanted and page <= _MAX_CATALOG_PAGES:
            data = self.get_json(f"{API}/novels?page={page}&limit={_PAGE_SIZE}") or {}
            items = data.get("novels") or []
            for item in items:
                result = self._result(item)
                if result is not None:
                    rows.append(result)
            total = int(data.get("total") or 0)
            if not items or len(items) < _PAGE_SIZE or page * _PAGE_SIZE >= total:
                break
            page += 1
        return rows[offset:wanted]

    def read_novel_info(self) -> None:
        slug = self._novel_slug()
        if not slug:
            raise ValueError(f"Cannot determine novel slug from {self.novel_url!r}")
        url = self._novel_url(slug)

        detail = (self.get_json(f"{API}/novels/{quote(slug)}") or {}).get("novel") or {}
        if not detail:
            raise ValueError(f"No novel data for {url}")

        self.novel_title = _clean(detail.get("title"))
        self.novel_author = _clean(detail.get("author"))
        self.novel_synopsis = _strip_summary(
            detail.get("synopsis") or "", self.novel_title
        )
        self.novel_cover = detail.get("cover_url") or None
        self.novel_tags = [_clean(g) for g in detail.get("genres") or [] if _clean(g)]
        translator = _clean(detail.get("translator_username"))
        if translator:
            self.translators = [translator]
        alt = _clean(detail.get("alt_name"))
        if alt:
            self.alternative_titles = [a.strip() for a in alt.split(",") if a.strip()]
        self.status = (
            parse_status(_clean(detail.get("status")).lower()) or NovelStatus.unknown
        )

        html = self.get_response(url).text
        chapters: dict[str, Any] = {}
        for obj in rsc_objects(rsc_payload(html), _CHAPTER_START):
            number = obj.get("chapter_number")
            if not isinstance(number, int):
                continue
            chapters.setdefault(number, obj)

        locked = 0
        self.volumes.append(Volume(id=1, title="Volume 1"))
        for number in sorted(chapters):
            row = chapters[number]
            if row.get("status") not in (None, "published"):
                continue
            if _is_locked(row):
                locked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{url}/chapter-{number}",
                    title=_clean(row.get("title")),
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, %d priced chapters skipped",
            self.novel_title,
            len(self.chapters),
            locked,
        )
        if not self.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = self.get_response(chapter.url).text
        blocks = [
            b
            for b in rsc_rows(rsc_payload(html)).values()
            if isinstance(b, str) and ("<span" in b or "<br" in b)
        ]
        if not blocks:
            raise ValueError(f"No chapter body in {chapter.url}")
        return _body_html(max(blocks, key=len))
