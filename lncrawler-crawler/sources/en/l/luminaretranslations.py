"""luminaretranslations.com (Lumina Translations) — English translations of light novels.

WordPress site with a ``series`` custom post type. The public ``/wp-json/wp/v2``
API lists the series (catalog, search, browse). Each series page carries the
metadata (author, status, cover) and the chapter list, grouped in ``.volume``
blocks; chapter rows are ``li[data-id] a.ch-row``. Chapter text is in
``#r-content`` in the server HTML.

Manga series (``series_type`` term "Manga") are not novels and are left out of
search and browse; they are also refused in ``read_novel_info``.
Rows carrying a lock marker are skipped and counted in the log.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

_FACT_RE = re.compile(
    r"\b(Type|Status|Author|Illustrator|Chapters)\s+(.+?)(?=\s+(?:Type|Status|Author|Illustrator|Chapters|Last update)\s|$)"
)
_LOCK_CLASS_RE = re.compile(r"lock|premium|patreon|coin", re.IGNORECASE)
_MAX_CATALOG_PAGES = 20
_VOLUME_NAME_RE = re.compile(r"Volume\s+\d+", re.IGNORECASE)
_ILLUSTRATION_RE = re.compile(r"illustration", re.IGNORECASE)


class LuminaretranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://luminaretranslations.com/"]
    language = "en"

    # -- helpers ------------------------------------------------------- #

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._manga_term_ids: set[Any] | None = None

    def _terms(self, taxonomy: str) -> dict[int, str]:
        data = self.get_json(
            f"{self.home_url}wp-json/wp/v2/{taxonomy}?per_page=100&_fields=id,name"
        )
        return {t["id"]: unescape(t.get("name") or "").strip() for t in data}

    def _manga_ids(self) -> set[Any]:
        if self._manga_term_ids is None:
            types = self._terms("series_type")
            self._manga_term_ids = {
                tid for tid, name in types.items() if "manga" in name.lower()
            }
        return self._manga_term_ids

    def _series_records(self, query: str = "") -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        manga = self._manga_ids()
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            data = self.get_json(
                f"{self.home_url}wp-json/wp/v2/series?{query}"
                "&per_page=100&page=%d&_fields=id,slug,link,title,series_type" % page
            )
            if not isinstance(data, list):
                break
            for rec in data:
                if not isinstance(rec, dict) or not rec.get("slug"):
                    continue
                if manga.intersection(rec.get("series_type") or []):
                    continue
                records.append(rec)
            if len(data) < 100:
                break
        else:
            raise LNException(f"Series list exceeds {_MAX_CATALOG_PAGES} pages")
        return records

    def _to_result(self, rec: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(rec["title"]["rendered"]).strip()
            if isinstance(rec.get("title"), dict)
            else rec.get("slug", ""),
            url=rec.get("link") or f"{self.home_url}series/{rec['slug']}/",
        )

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        records = self._series_records(f"search={quote_plus(query)}")
        return [self._to_result(r) for r in records[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        records = self._series_records("orderby=date&order=desc")
        return [self._to_result(r) for r in records[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        if not soup.select_one(".series-info"):
            raise LNException(f"Series page not found: {self.novel_url}")

        title = soup.select_one(".series-info h1, h1")
        if title:
            self.novel_title = title.get_text(" ", strip=True)

        facts: dict[str, Any] = {}
        facts_el = soup.select_one(".series-side .facts")
        if facts_el:
            text = re.sub(r"\s+", " ", facts_el.get_text(" ", strip=True))
            for label, value in _FACT_RE.findall(text):
                facts.setdefault(label, value.strip())

        if "manga" in facts.get("Type", "").lower():
            raise LNException("Manga series, not a novel: " + self.novel_url)

        author = facts.get("Author")
        if author and author.lower() not in ("unknown", "-", ""):
            self.novel_author = author
        status = facts.get("Status", "").strip().lower()
        parsed = parse_status(status)
        if parsed is not None:
            self.status = parsed

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])

        # The full blurb is in the synopsis block; the meta description is only
        # its first line (often a quote), so it is the fallback.
        blurb = [
            (p.get_text(" ", strip=True)) for p in soup.select("div.synopsis > .text p")
        ]
        blurb = [b for b in blurb if b]
        if blurb:
            self.novel_synopsis = "\n".join(blurb)
        else:
            desc = soup.select_one('meta[name="description"]')
            if desc and desc.get("content"):
                self.novel_synopsis = unescape(str(desc["content"])).strip()

        volumes: list[Volume] = []
        seen = set()
        locked = 0
        for block_index, block in enumerate(soup.select(".volume"), start=1):
            name_el = block.select_one(".vol-head .name")
            vol_raw = name_el.get_text(" ", strip=True) if name_el else ""
            vol_match = _VOLUME_NAME_RE.match(vol_raw)
            vol_name = vol_match.group(0) if vol_match else ""
            volume_id = block_index
            volume_used = False
            for li in block.select("li[data-id]"):
                link = li.select_one("a.ch-row[href]")
                if not link:
                    continue
                classes = " ".join(li.get("class") or [])
                if _LOCK_CLASS_RE.search(classes) or li.select_one("[class*=lock]"):
                    locked += 1
                    continue
                title_el = link.select_one(".ttl")
                title = cast(Tag, (title_el or link).get_text(" ", strip=True))
                if _ILLUSTRATION_RE.search(title):
                    continue
                url = self.absolute_url(link["href"])
                if url in seen:
                    continue
                seen.add(url)
                if not volume_used:
                    volumes.append(
                        Volume(
                            id=volume_id,
                            title=vol_name
                            if vol_name and vol_name.lower() != "all chapters"
                            else f"Volume {volume_id}",
                        )
                    )
                    volume_used = True
                self.chapters.append(
                    str(
                        Chapter(
                            id=len(self.chapters) + 1,
                            url=url,
                            title=title,
                            volume=volume_id,
                        )
                        or ""
                    )
                )

        self.volumes = volumes
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_title)
        if not self.chapters:
            logger.warning("No readable chapters found for %s", self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("#r-content .r-text, #r-content, .r-text")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select("script, style, ins, iframe, form, button, .sharedaddy"):
            bad.extract()

        return self.cleaner.extract_contents(body)
