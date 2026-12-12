"""HangukHub (hangukhub.com): Korean web novels, English fan translations.

Next.js App Router (RSC):
- Catalog: /series, one page with every novel in the RSC "novels" array (title,
  alternativeTitles, author, genres, status, coverImage, description, chapterCount).
  There is no site search, so search filters this catalog locally.
- Novel page: /series/<slug>, the synopsis block (``div.prose`` under "Synopsis").
- Chapters: /series/<slug>/chapters?sortOrder=desc&page=N, 50 per page, RSC
  "chapters" array, newest first. Chapter URL = /series/<slug>/<chapter.slug>.
- Locked chapters: ``patreonGating.isEnabled`` with an unlock date still in the
  future (or none). Their page has no article ("available to patrons"). Skipped.
- Body: ``article.chapter-content .content-rendered``; the leading h3 repeating the
  novel title is dropped. Translator notes ("Translator: ...") are kept.
"""

import logging
import re
from datetime import UTC, datetime
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.utils.nextjs import rsc_payload, rsc_value

logger = logging.getLogger(__name__)

_SITE = "https://hangukhub.com"
_MAX_CHAPTER_PAGES = 40
_STATUS = {
    "ONGOING": NovelStatus.ongoing,
    "COMPLETED": NovelStatus.completed,
    "HIATUS": NovelStatus.hiatus,
}
_EDITIONS = {"WEB_NOVEL": "Web Novel", "LIGHT_NOVEL": "Light Novel"}
_TOTAL = re.compile(r'"totalCount":(\d+)')


def _iso(value: str | None) -> datetime | None:
    # RSC dates are "$D2026-12-17T16:10:00.000Z"
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("$D", ""))
    except ValueError:
        return None


def _is_locked(chapter: dict[str, Any], now: datetime) -> bool:
    gating = chapter.get("patreonGating")
    if not isinstance(gating, dict) or not gating.get("isEnabled"):
        return bool(chapter.get("isPremium"))
    unlock = _iso(gating.get("scheduledUnlockAt"))
    return unlock is None or unlock > now


class HangukHubCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://hangukhub.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- catalog -----------------------------------------------------

    def _novels(self) -> list[dict[str, Any]]:
        page = self.get_response(f"{_SITE}/series").text
        novels = rsc_value(rsc_payload(page), '"novels":[')
        if not isinstance(novels, list):
            raise LNException("Catalog payload not found on /series")
        return [n for n in novels if isinstance(n, dict) and n.get("slug")]

    def _result(self, novel: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(novel.get("title") or "").strip(),
            url=f"{_SITE}/series/{novel['slug']}",
            info=(novel.get("status") or "").title() or None,
            cover=novel.get("coverImage") or None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._novels()
            if q in (n.get("title") or "").lower()
            or any(q in t.lower() for t in n.get("alternativeTitles") or [])
            or q in (n.get("author") or "").lower()
        ]
        return [self._result(n) for n in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._novels()[offset : offset + limit]]

    # ---- novel page --------------------------------------------------

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        matches = [n for n in self._novels() if n.get("slug") == slug]
        if not matches:
            raise LNException(f"Novel not in catalog: {slug}")
        novel = matches[0]

        self.novel_title = (novel.get("title") or "").strip()
        self.novel_author = (novel.get("author") or "").strip()
        self.novel_cover = novel.get("coverImage") or None
        self.alternative_titles = [
            t.strip() for t in novel.get("alternativeTitles") or [] if t and t.strip()
        ]
        self.status = _STATUS.get(novel.get("status") or "", NovelStatus.unknown)
        self.novel_edition = _EDITIONS.get(novel.get("type") or "", "")
        self.novel_tags = [
            g["name"].strip() for g in novel.get("genres") or [] if g.get("name")
        ]

        soup = self.get_soup(self.novel_url)
        prose = None
        for h2 in soup.find_all("h2"):
            if h2.get_text(strip=True) == "Synopsis":
                prose = h2.find_next_sibling("div")
                break
        if prose is not None:
            self.novel_synopsis = "\n".join(
                p.get_text(" ", strip=True)
                for p in prose.find_all("p")
                if p.get_text(strip=True)
            )

        rows = self._chapter_rows(slug)
        now = datetime.now(UTC)
        locked = [c for c in rows if _is_locked(c, now)]
        if locked:
            logger.info(
                "%s: skipped %d patron-locked chapters of %d",
                slug,
                len(locked),
                len(rows),
            )
        for row in reversed(rows):
            if _is_locked(row, now):
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/series/{slug}/{row['slug']}",
                    title=(row.get("title") or "").strip(),
                )
            )

    def _chapter_rows(self, slug: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen = set()
        total = None
        for page in range(1, _MAX_CHAPTER_PAGES + 1):
            url = f"{_SITE}/series/{slug}/chapters?sortOrder=desc"
            if page > 1:
                url += f"&page={page}"
            payload = rsc_payload(self.get_response(url).text)
            if total is None:
                match = _TOTAL.search(payload)
                total = int(match.group(1)) if match else 0
            items = rsc_value(payload, '"chapters":[')
            if not isinstance(items, list):
                break
            fresh = [
                c for c in items if isinstance(c, dict) and c.get("id") not in seen
            ]
            if not fresh:
                break
            for c in fresh:
                seen.add(c["id"])
            rows.extend(fresh)
            if len(rows) >= total:
                break
        if total and len(rows) < total:
            logger.warning("%s: listed %d of %d chapters", slug, len(rows), total)
        return rows

    # ---- chapter body ------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        article = soup.select_one("article.chapter-content")
        if article is None:
            raise LNException(f"No chapter body (locked or moved): {chapter.url}")
        content = article.select_one(".content-rendered") or article
        for h3 in content.find_all("h3", recursive=False)[:1]:
            if h3.get_text(strip=True) == self.novel_title:
                h3.decompose()
        body = self.cleaner.extract_contents(content)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return body
