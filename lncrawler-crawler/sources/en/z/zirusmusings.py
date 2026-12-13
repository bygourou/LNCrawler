"""Zirus Musings (zirusmusings.net): Next.js Pages Router site, translator Ziru.

- Catalog: /series lists the series in __NEXT_DATA__ (seriesData). The adult series
  are only on the lewd. host listing, so both listings are merged. No site search:
  search filters the listing on title, raw title and author.
- Novel: /series/<id> carries the volumes and chapters in pageProps.data.
- Chapters are free once their published date has passed. Early-access chapters
  (dated in the future, Ko-fi) and unreleased chapters (no date, the URL is a 404)
  are skipped and counted in the log.
- Bodies: pageProps.content (HTML paragraphs) on /series/<id>/<volume>/<chapter>.
"""

import datetime
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import next_data

logger = logging.getLogger(__name__)

_SITE = "https://zirusmusings.net"
_LISTING_HOSTS = [_SITE, "https://lewd.zirusmusings.net"]


def _released(stamp: str | None) -> datetime.date | None:
    """Release date of a 'MM/DD/YYYY HH:MM:SS' stamp, None when missing or unparsable."""
    try:
        return datetime.datetime.strptime((stamp or "")[:10], "%m/%d/%Y").date()  # noqa: DTZ007 -- the site's stamps are naive local dates; no timezone to preserve
    except TypeError, ValueError:
        return None


class ZirusMusingsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://zirusmusings.net/",
        "https://lewd.zirusmusings.net/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _page_data(self, url: str) -> dict[str, Any]:
        data = next_data(self.get_response(url).text)
        page = (
            data.get("props", {}).get("pageProps") if isinstance(data, dict) else None
        )
        if not isinstance(page, dict):
            raise LNException(f"Page data not found: {url}")
        return page

    def _catalog(self) -> list[dict[str, Any]]:
        """Series with at least one free chapter, in listing order, deduplicated by id."""
        seen: dict[str, dict[str, Any]] = {}
        for host in _LISTING_HOSTS:
            for s in self._page_data(f"{host}/series").get("seriesData") or []:
                seen.setdefault(s["seriesID"], s)
        return [s for s in seen.values() if s.get("publishedChapters")]

    def _result(self, s: dict[str, Any]) -> SearchResult:
        info = f"{s['publishedChapters']} chapters"
        if s.get("ongoing"):
            info = "Ongoing, " + info
        return SearchResult(
            title=(s.get("name") or "").strip(),
            url=f"{_SITE}/series/{s['seriesID']}",
            info=info,
            cover=self.absolute_url(s["cover"], page_url=_SITE)
            if s.get("cover")
            else None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            s
            for s in self._catalog()
            if q in (s.get("name") or "").lower()
            or q in (s.get("raw") or "").lower()
            or q in (s.get("author") or "").lower()
        ]
        return [self._result(s) for s in hits]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(s) for s in self._catalog()[offset : offset + limit]]

    def read_novel_info(self) -> None:
        page = self._page_data(self.novel_url)
        d = page.get("data") or {}
        if not d.get("name"):
            raise LNException(f"Series not found: {self.novel_url}")
        sid = d["seriesID"]

        self.novel_title = d["name"].strip()
        self.novel_author = (d.get("author") or "").strip()
        if d.get("raw"):
            self.alternative_titles = [d["raw"].strip()]
        if d.get("cover"):
            self.novel_cover = self.absolute_url(d["cover"], page_url=_SITE)
        self.novel_synopsis = (d.get("summary") or "").strip()
        self.novel_edition = (
            "Light Novel" if d.get("type") == "lightnovel" else "Web Novel"
        )
        self.original_publisher = d.get("source") or None
        self.is_adult = bool(d.get("r18"))
        if d.get("ongoing"):
            self.status = NovelStatus.ongoing
        elif d.get("complete"):
            self.status = NovelStatus.completed
        else:
            self.status = NovelStatus.unknown

        today = datetime.date.today()  # noqa: DTZ011 -- the site's stamps are naive local dates; no timezone to preserve
        translators: list[str] = []
        locked = unreleased = 0
        for vi, vol in enumerate(d.get("volumes") or [], 1):
            vol_title = (vol.get("title") or "").strip()
            added = False
            for c in vol.get("chapters") or []:
                if c.get("translator") and c["translator"] not in translators:
                    translators.append(c["translator"])
                released = _released(c.get("published"))
                if released is None:
                    unreleased += 1
                    continue
                if released > today:
                    locked += 1
                    continue
                if not added:
                    cover = vol.get("cover")
                    self.volumes.append(
                        Volume(
                            id=vi,
                            title=vol_title,
                            cover_url=self.absolute_url(cover, page_url=_SITE)
                            if cover
                            else None,
                        )
                    )
                    added = True
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        url=f"{_SITE}/series/{sid}/{vol['number']}/{c['chapter']}",
                        title=(c.get("title") or "").strip(),
                        volume=vi,
                        volume_title=vol_title,
                    )
                )
        self.translators = translators
        if locked or unreleased:
            logger.info(
                "%s: skipped %d early-access and %d unreleased chapter(s)",
                sid,
                locked,
                unreleased,
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        page = self._page_data(chapter.url)
        if page.get("kind") != "published" or not page.get("content"):
            raise LNException(f"Chapter is not free: {chapter.url}")
        return re.sub(
            r'src="(/[^"]*)"', lambda m: f'src="{_SITE}{m.group(1)}"', page["content"]
        )
