"""Athena Translations (athenatls.com) - WordPress (novelhub theme).

The WP REST post and novel endpoints are not usable: chapter posts are
protected and their content is empty in the API. Instead:

- catalog and metadata: ``wp-json/novelhub/v1/books`` (one record per novel);
- novel page ``/novel/<slug>/``: table of contents (``a.i2-ch`` inside
  ``details.nv-vol``), cover and synopsis;
- chapter page: prose in ``div.i2-read__prose``.

Locked chapters (``"locked": true`` in ``window.__chapterList``) are skipped
and counted in the log.
"""

import json
import logging
import re
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)
_CHLIST_RE = re.compile(r"window\.__chapterList\s*=\s*(\[.*?\]);", re.DOTALL)


class AthenaTLSCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://athenatls.com/"]
    language = "en"
    has_mtl = False
    _books = None

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self.cleaner.bad_css.add(".i2-ad__k")

    def _catalog(self) -> list[dict[str, Any]]:
        if self._books is None:
            data = self.get_json(f"{self.home_url}wp-json/novelhub/v1/books")
            self._books = data if isinstance(data, list) else []
        return self._books

    def _result(self, b: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(b.get("t") or "").strip(),
            url=b.get("u") or "",
            info=f"{b.get('n', 0)} chapters · {b.get('au', '')}".strip(" ·"),
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        hits = [
            b
            for b in self._catalog()
            if q
            in " ".join(
                str(b.get(k) or "") for k in ("t", "j", "r", "au", "tr")
            ).lower()
        ]
        return [self._result(b) for b in hits][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(b) for b in self._catalog()][offset : offset + limit]

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        book = next(
            (
                b
                for b in self._catalog()
                if (b.get("u") or "").rstrip("/").endswith("/" + slug)
            ),
            {},
        )
        soup = cast(Tag, self.get_soup(self.novel_url))
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker

        self.novel_title = (book.get("t") or "").strip() or cast(
            Tag, soup.select_one("h1")
        ).get_text(" ", strip=True)
        self.novel_author = (book.get("au") or "").strip()
        self.translators = [book["tr"].strip()] if book.get("tr") else []
        self.novel_tags = [
            g.strip() for g in (book.get("g") or "").split(",") if g.strip()
        ]
        self.alternative_titles = [x for x in (book.get("j"), book.get("r")) if x]

        img = soup.select_one(".nv-plate__cv img") or soup.select_one(
            'meta[property="og:image"]'
        )
        if img is not None:
            self.novel_cover = str(img.get("src") or img.get("content") or "")
        lead = soup.select_one(".i2-under__lead")
        self.novel_synopsis = lead.get_text(" ", strip=True) if lead else ""

        locked_numbers = self._locked_numbers(soup)
        locked = 0
        seen = set()
        for vol in soup.select("details.nv-vol"):
            head = vol.select_one("summary")
            vol_id = len(self.volumes) + 1
            self.volumes.append(
                Volume(
                    id=vol_id, title=head.get_text(" ", strip=True)[:60] if head else ""
                )
            )
            for a in vol.select("a.i2-ch"):
                url = a.get("href")
                if not url or url in seen:
                    continue
                seen.add(url)
                number = a.get("data-number", "")
                if number in locked_numbers:
                    locked += 1
                    continue
                title = (a.select_one(".i2-ch__t") or a).get_text(" ", strip=True)
                self.chapters.append(
                    str(
                        Chapter(
                            id=len(self.chapters) + 1,
                            volume=vol_id,
                            title=title,
                            url=url,
                        )
                    )
                )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def _locked_numbers(self, soup: BeautifulSoup) -> set[Any]:
        text = str(soup)
        m = _CHLIST_RE.search(text)
        if not m:
            return set()
        try:
            items = json.loads(m.group(1))
        except ValueError:
            return set()
        return {str(i.get("number")) for i in items if i.get("locked")}

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        prose = soup.select_one("div.i2-read__prose")
        if prose is None:
            raise LNException(f"No chapter prose: {chapter.url}")
        return self.cleaner.extract_contents(prose)
