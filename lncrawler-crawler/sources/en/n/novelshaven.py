"""Novel Shaven (novelshaven.com): Vinext (Next.js) front end, per-novel paywall.

- Catalog: /series?page=N, 31 cards a page. Slug from the card link, title from the
  cover alt text ("<title> cover"). Paging stops when a page adds no new slug.
- Novel: /series/<slug>. The server payload (``.rsc.push("...")`` chunks) holds the
  series object and every chapter (``chapter_num``, ``is_premium``, ``is_padding``).
- Locked: ``is_premium`` chapters are skipped and counted. ``is_padding`` placeholders
  ("Padded chapter ...") are skipped too.
- Body: chapter page, one ``div#paragraph-N`` per paragraph.
"""

import html
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_objects, rsc_payload, rsc_rows

logger = logging.getLogger(__name__)

_SITE = "https://novelshaven.com"
_MAX_CATALOG_PAGES = 20
_RESERVED = {"ranking"}
# Leading run of bracketed tags written into the synopsis, e.g. "[No Romance] Chen Zhou ..."
_LEAD_TAGS = re.compile(r"^\s*((?:\[[^\[\]\n.!?]{1,40}\]\s*)+)")
_CHAPTER_START = re.compile(r'\{"id":"[0-9a-f-]{36}","title":')
_SERIES_START = re.compile(r'\{"id":"[0-9a-f-]{36}","slug":"%s"')
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _num(value: Any) -> str:
    value = float(value)
    return str(int(value)) if value.is_integer() else str(value)


class NovelShavenCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://novelshaven.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- catalog -----------------------------------------------------

    def _cards(self, page: int) -> list[SearchResult]:
        text = self.get_response(f"{_SITE}/series?page={page}").text
        out: list[SearchResult] = []
        for m in re.finditer(r'href="/series/([a-z0-9-]+)"', text):
            slug = m.group(1)
            if slug in _RESERVED:
                continue
            window = text[m.end() : m.end() + 1500]
            alt = re.search(r'alt="([^"]+?) cover"', window)
            cover = re.search(
                r'src="(https://cdn\.novelshaven\.com/series-covers/[^"]+)"', window
            )
            out.append(
                SearchResult(
                    title=html.unescape(alt.group(1)).strip()
                    if alt
                    else slug.replace("-", " "),
                    url=f"{_SITE}/series/{slug}",
                    info=None,
                    cover=html.unescape(cover.group(1)) if cover else None,
                )
            )
        return out

    def _catalog(self, limit: int = 0) -> list[SearchResult]:
        seen: dict[str, Any] = {}
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            fresh = [r for r in self._cards(page) if r.url not in seen]
            if not fresh:
                break
            for r in fresh:
                seen[r.url] = r
            if limit and len(seen) >= limit:
                break
        return list(seen.values())

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [r for r in self._catalog() if q in r.title.lower()]
        return hits[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog(limit=offset + limit)[offset : offset + limit]

    # ---- novel page --------------------------------------------------

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").rsplit("/", 1)[-1]
        page = self.get_response(f"{_SITE}/series/{slug}").text
        payload = rsc_payload(page, rsc_push=True)
        series = rsc_objects(
            payload, re.compile(_SERIES_START.pattern % re.escape(slug))
        )
        if not series:
            raise LNException(f"Series payload not found: {slug}")
        s = series[0]

        self.novel_title = (s.get("title") or "").strip()
        self.novel_author = (s.get("author") or "").strip()
        self.novel_cover = s.get("optimized_cover_url") or s.get("cover_url") or None
        # A "$N" synopsis points at row N of the payload (a text row).
        synopsis = s.get("synopsis") or ""
        if isinstance(synopsis, str) and re.fullmatch(r"\$[0-9a-f]+", synopsis):
            text = rsc_rows(payload).get(synopsis[1:], "")
            synopsis = text if isinstance(text, str) else ""
        synopsis = synopsis.strip()
        self.alternative_titles = (
            [s["original_title"].strip()] if s.get("original_title") else []
        )
        self.status = _STATUS.get((s.get("status") or "").lower(), NovelStatus.unknown)
        self.novel_tags = [
            t["tags"]["name"].strip()
            for t in s.get("series_tags") or []
            if t.get("tags", {}).get("name")
        ] + [
            g["genres"]["name"].strip()
            for g in s.get("series_genres") or []
            if g.get("genres", {}).get("name")
        ]
        # the site writes some tags as a bracketed line at the top of the synopsis
        lead = _LEAD_TAGS.match(synopsis)
        if lead:
            for tag in re.findall(r"\[([^\[\]\n]+)\]", lead.group(1)):
                tag = tag.strip()
                if tag and tag not in self.novel_tags:
                    self.novel_tags.append(tag)
            synopsis = synopsis[lead.end() :].strip()
        self.novel_synopsis = synopsis

        rating = (s.get("content_rating") or "").upper()
        self.is_adult = rating not in ("", "SAFE")
        self.volumes = [Volume(id=1)]

        rows: list[Any] = []
        seen = set()
        for c in rsc_objects(payload, _CHAPTER_START):
            if "chapter_num" not in c or c.get("id") in seen:
                continue
            seen.add(c["id"])
            rows.append(c)
        rows.sort(key=lambda c: float(c["chapter_num"]))

        padding = premium = 0
        for c in rows:
            if c.get("is_padding"):
                padding += 1
                continue
            if c.get("is_premium"):
                premium += 1
                continue
            num = _num(c["chapter_num"])
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{self.novel_url.rstrip('/')}/chapter-{num}",
                    title=(c.get("title") or "").strip(),
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, skipped %d locked and %d padding placeholders",
            slug,
            len(self.chapters),
            premium,
            padding,
        )

    # ---- body --------------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        paras = [
            p.get_text(" ", strip=True) for p in soup.select('div[id^="paragraph-"]')
        ]
        return "".join(f"<p>{html.escape(t, quote=False)}</p>" for t in paras if t)
