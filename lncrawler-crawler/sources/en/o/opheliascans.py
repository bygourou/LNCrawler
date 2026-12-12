"""Ophelia Scans (opheliascans.com): Next.js App Router (RSC), English translations.

- Catalog: /novels, one page with every novel as an RSC card object (id, title,
  cover, status, slug, genres). Search filters this catalog by title.
- Novel page: /novel/<slug>. Its RSC payload carries a schema.org ``ComicSeries``
  block (name, alternateName, description, image, author) and the chapter array
  ``chapters`` (number, title, isLocked, coinAmount). Chapters are numbered 1..N.
- Chapter page: /novel/<slug>/<number>. Body is ``article.novel-reader-article``
  with ``p.novel-paragraph`` paragraphs.
- Paywall: coin-locked chapters (``isLocked``) are skipped and counted in the log.
  Their page renders "Loading chapter…" and no article.
"""

import json
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.utils.nextjs import rsc_payload, rsc_value

logger = logging.getLogger(__name__)

_SITE = "https://opheliascans.com"
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_CARD = re.compile(r'\{"id":"([a-z0-9\-]+)","title":"')
_LD_SERIES = '{"@type":"ComicSeries"'
_STATUS_VALUE = re.compile(r'"status":"([A-Za-z ]+)"')


def _cover(path: str | None) -> str | None:
    if not path:
        return None
    return path if path.startswith("http") else f"{_SITE}{path}"


def _cards(payload: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    out: list[dict[str, Any]] = []
    seen = set()
    for m in _CARD.finditer(payload):
        try:
            obj, _ = decoder.raw_decode(payload, m.start())
        except ValueError:
            continue
        slug = obj.get("slug")
        if not isinstance(obj, dict) or not slug or slug in seen:
            continue
        if str(obj.get("type", "novel")).lower() != "novel":
            continue
        seen.add(slug)
        out.append(obj)
    return out


class OpheliaScansCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://opheliascans.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- catalog -----------------------------------------------------

    def _catalog(self) -> list[dict[str, Any]]:
        payload = rsc_payload(self.get_response(f"{_SITE}/novels").text)
        cards = _cards(payload)
        if not cards:
            raise LNException("Novel cards not found on /novels")
        return cards

    def _result(self, card: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(card.get("title") or "").strip(),
            url=f"{_SITE}/novel/{card['slug']}",
            info=card.get("status") or None,
            cover=_cover(card.get("cover")),
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [c for c in self._catalog() if q in (c.get("title") or "").lower()]
        return [self._result(c) for c in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(c) for c in self._catalog()[offset : offset + limit]]

    # ---- novel page --------------------------------------------------

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        payload = rsc_payload(self.get_response(f"{_SITE}/novel/{slug}").text)

        series = self._series_ld(payload)
        self.novel_title = (series.get("name") or "").strip()
        if not self.novel_title:
            raise LNException(f"Novel metadata not found: {slug}")
        alt = (series.get("alternateName") or "").strip()
        if alt:
            self.alternative_titles = [alt]
        self.novel_synopsis = (series.get("description") or "").strip()
        self.novel_cover = _cover(series.get("image"))
        author = series.get("author")
        if isinstance(author, dict) and author.get("name"):
            self.novel_author = author["name"].strip()

        status = _STATUS_VALUE.search(payload)
        self.status = (
            _STATUS.get(status.group(1).strip().lower(), NovelStatus.unknown)
            if status
            else NovelStatus.unknown
        )
        genres = rsc_value(payload, '"genres":[')
        if isinstance(genres, list):
            self.novel_tags = [
                g.strip() for g in genres if isinstance(g, str) and g.strip()
            ]

        rows = rsc_value(payload, '"chapters":[')
        if not isinstance(rows, list) or not rows:
            raise LNException(f"Chapter list not found: {slug}")
        locked = [r for r in rows if r.get("isLocked")]
        if locked:
            logger.info(
                "%s: skipped %d coin-locked chapters of %d",
                slug,
                len(locked),
                len(rows),
            )
        for row in sorted(rows, key=lambda r: r.get("number") or 0):
            if row.get("isLocked") or not row.get("number"):
                continue
            num = int(row["number"])
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/novel/{slug}/{num}",
                    title=(row.get("title") or f"Chapter {num}").strip(),
                )
            )

    def _series_ld(self, payload: str) -> dict[str, Any]:
        index = payload.find(_LD_SERIES)
        if index < 0:
            return {}
        try:
            obj, _ = json.JSONDecoder().raw_decode(payload, index)
        except ValueError:
            return {}
        return obj if isinstance(obj, dict) else {}

    # ---- chapter body ------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        article = soup.select_one("article.novel-reader-article")
        if article is None:
            raise LNException(f"No chapter body (locked or moved): {chapter.url}")
        body = self.cleaner.extract_contents(article)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return body
