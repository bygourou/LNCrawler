"""nightjarreads.com — Next.js App Router (RSC), human translations from Chinese.

Routes (all server-rendered, no API):

* ``GET /browse``                    catalog: every novel on one page, RSC cards
* ``GET /search?q=<text>``           search: one page of results (``page`` is ignored)
* ``GET /novel/<slug>``              novel metadata (DOM and RSC) and the chapter
                                     plan: ``plan.free`` (100 rows a page, ``?page=N``)
                                     and ``plan.premium`` (advance chapters)
* ``GET /novel/<slug>/<n>``          chapter body: RSC object with ``body``, a list
                                     of ``{"kind": "paragraph", "lines": [...]}``

Advance (premium) chapters have ``body: null`` and no free route, so they are left
out of the chapter list and counted in the log. Measured on the one novel with a
full plan: 65 of 785 chapters (8%) are advance chapters, from chapter 721 on.

The site footer line "Advance chapters at Nightjar Reads · nightjarreads.com" is
dropped from every chapter body.

``rsc_payload``, ``rsc_objects`` and ``balanced_end`` come from the shared App
Router helper in ``lncrawl.utils.nextjs``.
"""

import html as html_lib
import json
import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import parse_qs, quote, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import balanced_end, rsc_objects, rsc_payload

logger = logging.getLogger(__name__)

_MAX_PLAN_PAGES = 40
_SLUG_START = re.compile(r'\{"slug":"')
_CHAPTER_START = re.compile(r'\{"novel"')
_PLAN_START = '"plan":'
_WATERMARK = re.compile(
    r"Advance chapters at Nightjar Reads|nightjarreads\.com|patreon|ko-?fi",
    re.IGNORECASE,
)
_END_MARK = re.compile(r"^\(?\s*end of (this|the) chapter\s*\)?$", re.IGNORECASE)
_TYPE_LABELS = {"original", "translation", "translated"}


def _plan(payload: str) -> dict[str, Any] | None:
    """The ``plan`` object of a novel page (free and premium chapter rows)."""
    index = payload.find(_PLAN_START)
    if index < 0:
        return None
    start = index + len(_PLAN_START)
    end = balanced_end(payload, start)
    if end < 0:
        return None
    try:
        plan = json.loads(payload[start:end])
    except ValueError:
        return None
    return plan if isinstance(plan, dict) else None


# -- helpers --------------------------------------------------------------- #


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _image_url(src: Any) -> str | None:
    """Absolute cover URL; unwraps ``/_next/image?url=`` and skips avatars."""
    src = _clean(src)
    if not src:
        return None
    if src.startswith("/_next/image"):
        src = parse_qs(urlparse(src).query).get("url", [""])[0]
    if "/avatars/" in src:
        return None
    if src.startswith("//"):
        src = "https:" + src
    return src if src.startswith("http") else None


def _status(value: Any) -> NovelStatus:
    return parse_status(_clean(value).lower()) or NovelStatus.unknown


def _body_html(body: str) -> str:
    """Chapter body blocks to one ``<p>`` per paragraph, ``<br>`` between lines."""
    paragraphs: list[Any] = []
    for block in body or []:
        if not isinstance(block, dict) or block.get("kind") != "paragraph":
            continue
        lines = [
            _clean(line) for line in block.get("lines") or [] if isinstance(line, str)
        ]
        lines = [line for line in lines if line and not _END_MARK.match(line)]
        if not lines:
            continue
        text = "\n".join(lines)
        if _WATERMARK.search(text):
            continue
        paragraphs.append(
            "<p>"
            + "<br>".join(html_lib.escape(line, quote=False) for line in lines)
            + "</p>"
        )
    return "\n".join(paragraphs)


class NightjarReadsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://nightjarreads.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _novel_slug(self, url: str = "") -> str:
        match = re.search(r"/novel/([^/?#]+)", url or self.novel_url)
        return match.group(1) if match else ""

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}novel/{quote(slug)}"

    def _catalog(self) -> list[dict[str, Any]]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(list[dict[str, Any]], cached)
        html = self.get_response(f"{self.home_url}browse").text
        rows: list[dict[str, Any]] = []
        seen = set()
        for obj in rsc_objects(rsc_payload(html), _SLUG_START):
            slug = obj.get("slug")
            if not isinstance(slug, str) or not slug or "coverUrl" not in obj:
                continue
            if slug in seen:
                continue
            seen.add(slug)
            rows.append(obj)
        self._catalog_cache = rows
        return rows

    def _card_result(self, card: dict[str, Any]) -> SearchResult:
        parts = [
            _clean(card.get("author")),
            _clean(card.get("status")),
            f"{card['chapters']} chapters" if card.get("chapters") else "",
        ]
        return SearchResult(
            title=_clean(card.get("title")),
            url=self._novel_url(card["slug"]),
            info=" | ".join(part for part in parts if part) or None,
            cover=_image_url(card.get("coverUrl")),
        )

    # -- Crawler API --------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        html = self.get_response(f"{self.home_url}search?q={quote(query)}").text
        soup = self.make_soup(html)
        results: list[SearchResult] = []
        seen = set()
        for item in soup.select("li"):
            link = item.select_one('a[href^="/novel/"]')
            if link is None:
                continue
            slug = str(link["href"]).split("/novel/", 1)[1].split("/")[0].split("?")[0]
            if not slug or slug in seen:
                continue
            seen.add(slug)
            title_tag = item.select_one("p.font-medium") or link
            meta_tag = item.find("p", class_="mt-0.5")
            meta = _clean(meta_tag.get_text(" ", strip=True)) if meta_tag else ""
            info = " | ".join(part.strip() for part in meta.split("·") if part.strip())
            image = item.select_one("img")
            results.append(
                SearchResult(
                    title=_clean(title_tag.get_text(" ", strip=True)),
                    url=self._novel_url(slug),
                    info=info or None,
                    cover=_image_url(image.get("src")) if image else None,
                )
            )
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            self._card_result(card) for card in self._catalog()[offset : offset + limit]
        ]

    def read_novel_info(self) -> None:
        slug = self._novel_slug()
        if not slug:
            raise ValueError(f"Cannot determine novel slug from {self.novel_url!r}")
        url = self._novel_url(slug)

        html = self.get_response(url).text
        soup = self.make_soup(html)
        payload = rsc_payload(html)

        heading = soup.select_one("h1")
        self.novel_title = _clean(heading.get_text(" ", strip=True) if heading else "")

        fields: dict[str, Any] = {}
        for label in soup.select("dt"):
            value = label.find_next_sibling("dd")
            if value is not None:
                fields.setdefault(
                    _clean(label.get_text()).lower(),
                    _clean(value.get_text(" ", strip=True)),
                )
        self.novel_author = fields.get("author", "")
        translator = fields.get("translator", "")
        if translator:
            self.translators = [translator]
        original = fields.get("original title", "")
        if original:
            self.alternative_titles = [original]

        status = NovelStatus.unknown
        for chip in soup.select(".chip"):
            text = _clean(chip.get_text())
            if parse_status(text.lower()) is not None:
                status = _status(text)
                break
        self.status = status

        genres: list[str] = []
        tags: list[str] = []
        for chip in soup.select(".chip"):
            text = _clean(chip.get_text())
            if text.startswith("#"):
                tag = _clean(text[1:])
                if tag and tag not in tags:
                    tags.append(tag)
        for row in soup.select("div.mt-3"):
            chips = row.select(".chip")
            if not chips:
                continue
            for chip in chips:
                text = _clean(chip.get_text())
                if (
                    not text
                    or text.startswith("#")
                    or parse_status(text.lower()) is not None
                ):
                    continue
                if text.lower() in _TYPE_LABELS or text in genres:
                    continue
                genres.append(text)
            break
        self.novel_tags = genres + [t for t in tags if t not in genres]

        synopsis = self._synopsis(payload)
        self.novel_synopsis = synopsis

        for image in soup.select("img"):
            cover = _image_url(image.get("src"))
            if cover and "assets.nightjarreads.com" in cover:
                self.novel_cover = cover
                break

        plan = _plan(payload) or {}
        free = plan.get("free") or {}
        premium = plan.get("premium") or {}
        free_rows = list(free.get("rows") or [])
        page_count = min(int(free.get("pageCount") or 1), _MAX_PLAN_PAGES)
        for page in range(2, page_count + 1):
            more = (
                _plan(rsc_payload(self.get_response(f"{url}?page={page}").text)) or {}
            )
            rows = (more.get("free") or {}).get("rows") or []
            if not rows:
                break
            free_rows.extend(rows)

        by_number: dict[int, Any] = {}
        for row in free_rows:
            number = row.get("number")
            if isinstance(number, int) and row.get("tier") == "free":
                by_number.setdefault(number, row)

        self.volumes.append(Volume(id=1, title="Volume 1"))
        for number in sorted(by_number):
            row = by_number[number]
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{url}/{number}",
                    title=_clean(row.get("title")),
                    volume=1,
                )
            )

        locked = int(premium.get("total") or 0)
        logger.info(
            "%s: %d free chapters, %d advance chapters skipped",
            self.novel_title,
            len(self.chapters),
            locked,
        )
        if not self.chapters:
            logger.warning("No free chapters found for %s", url)

    def _synopsis(self, payload: str) -> str:
        index = payload.find('"paragraphs":[')
        if index < 0:
            return ""
        start = payload.find("[", index)
        end = balanced_end(payload, start)
        if end < 0:
            return ""
        try:
            items = json.loads(payload[start:end])
        except ValueError:
            return ""
        paragraphs = [_clean(item) for item in items if isinstance(item, str)]
        return "\n".join(p for p in paragraphs if p)

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = self.get_response(chapter.url).text
        payload = rsc_payload(html)
        chapter_obj = next(
            (o for o in rsc_objects(payload, _CHAPTER_START) if "body" in o),
            None,
        )
        if chapter_obj is None or not chapter_obj.get("body"):
            raise ValueError(f"No chapter body in {chapter.url}")
        body = _body_html(chapter_obj["body"])
        if not body:
            raise ValueError(f"Empty chapter body in {chapter.url}")
        return body
