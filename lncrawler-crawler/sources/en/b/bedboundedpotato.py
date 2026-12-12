"""Bedbounded Potato (bedboundedpotato.com) - WordPress "bn" theme, CPTs ``series`` and ``chapter``.

- Catalog: WP REST ``series`` (about 10 novels, one page). Genres and tags come from the
  record's ``class_list`` (``genre-*``, ``series_tag-*``); title and link from the record.
- Novel page ``/series/<slug>/``: author (``.bn-series-author``), synopsis (paragraphs after
  the "Synopsis" label), publication status (``.bn-series-status-card--publication``),
  genres/tags, cover (og:image). The chapter list is in the page: ``li.bn-chapter-list__item``
  with a title link, and ``data-chapter-volume`` for volumes.
- Chapters: ``/<series-slug>/<n>/``. Body: ``.bn-chapter-line__body`` lines.
- Locked rows (a lock/premium class on the row) are skipped and counted. None were found on
  the 211 chapters sampled across all series.
"""

import logging
import re
from typing import Any, ClassVar
from urllib.parse import unquote

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_LOCK_RE = re.compile(
    r"(^|[-_ ])(lock|locked|padlock|premium|paid|pmpro-(?!has-access))", re.IGNORECASE
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class BedboundedPotatoCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://bedboundedpotato.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    @property
    def api(self) -> str:
        return f"{self.home_url}wp-json/wp/v2/"

    # -- catalog ------------------------------------------------------- #

    def _series(self) -> list[dict[str, Any]]:
        data = self.get_json(
            f"{self.api}series?per_page=100&_fields=id,slug,link,title,class_list"
        )
        return data if isinstance(data, list) else []

    @staticmethod
    def _title(rec: dict[str, Any]) -> str:
        from html import unescape

        return unescape(rec.get("title", {}).get("rendered", "")).strip()

    @staticmethod
    def _result(rec: dict[str, Any]) -> SearchResult:
        classes = rec.get("class_list", [])
        genres = [
            c[len("genre-") :].replace("-", " ").title()
            for c in classes
            if c.startswith("genre-")
        ]
        return SearchResult(
            title=BedboundedPotatoCrawler._title(rec),
            url=rec["link"],
            info=", ".join(genres) or None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [self._result(s) for s in self._series() if q in self._title(s).lower()][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(s) for s in self._series()][offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title = soup.select_one("h1.bn-series-title")
        if title is None:
            raise LNException(f"No series title on {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        author = soup.select_one(".bn-series-author")
        if author is not None:
            self.novel_author = re.sub(
                r"^by\s+", "", author.get_text(" ", strip=True), flags=re.IGNORECASE
            )

        cover = soup.select_one('meta[property="og:image"]')
        if cover is not None and cover.get("content"):
            self.novel_cover = str(cover["content"] or "")

        self.novel_synopsis = self._section_text(soup, "Synopsis")
        self.novel_tags = self._section_list(soup, "Genre", ".bn-series-genres")
        self.novel_tags += [
            t.get_text(" ", strip=True)
            for t in soup.select(".bn-series-tag")
            if t.get_text(strip=True)
        ]

        status = soup.select_one(".bn-series-status-card--publication")
        status_text = status.get_text(" ", strip=True).lower() if status else ""
        self.status = next(
            (v for k, v in _STATUS.items() if k in status_text), NovelStatus.unknown
        )

        self._read_chapters(soup)
        if not self.chapters:
            raise LNException("No free chapters are available for this novel")

    @staticmethod
    def _section_label(soup: BeautifulSoup, name: str) -> None:
        for span in soup.select(".bn-series-section-label"):
            if span.get_text(strip=True).lower() == name.lower():
                return span.parent
        return None

    def _section_text(self, soup: BeautifulSoup, name: str) -> str:
        box = self._section_label(soup, name)
        if box is None:
            return ""
        return "\n".join(
            p.get_text(" ", strip=True)
            for p in box.select("p")
            if p.get_text(strip=True)
        )

    def _section_list(self, soup: BeautifulSoup, name: str, selector: str) -> list[str]:
        box = self._section_label(soup, name)
        el = box.select_one(selector) if box is not None else None
        if el is None:
            return []
        return [
            x.strip() for x in el.get_text(" / ", strip=True).split("/") if x.strip()
        ]

    def _read_chapters(self, soup: BeautifulSoup) -> None:
        volumes: dict[Any, Any] = {}
        locked = 0
        for row in soup.select("li.bn-chapter-list__item"):
            a = row.select_one("a.bn-chapter-list__title[href]")
            if a is None:
                continue
            if _LOCK_RE.search(" ".join(row.get("class", []))):
                locked += 1
                continue
            vol_key = row.get("data-chapter-volume", "0")
            if vol_key not in volumes:
                volumes[vol_key] = len(volumes) + 1
            self.chapters.append(
                str(
                    Chapter(
                        id=len(self.chapters) + 1,
                        url=a["href"],
                        title=a.get_text(" ", strip=True),
                        volume=volumes[vol_key],
                    )
                )
            )
        self.volumes = [Volume(id=i) for i in volumes.values()] or [Volume(id=1)]
        if locked:
            logger.info("Skipped %d locked chapters", locked)

    # -- body ---------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        lines = soup.select("article.bn-chapter-page .bn-chapter-line__body")
        paras = [str(line) for line in lines if line.get_text(strip=True)]
        if not paras:
            raise LNException(f"No chapter body at {unquote(chapter.url)}")
        return "\n".join(paras)
