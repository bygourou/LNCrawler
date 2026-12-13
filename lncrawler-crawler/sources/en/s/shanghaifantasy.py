"""Shanghai Fantasy (shanghaifantasy.com) - WordPress + custom fiction/v1 API.

- Catalog: ``/wp-json/fiction/v1/novels/?page=N`` (10 per page); ``query=`` is the
  search. Browse = slices of that list.
- Novel page ``/novel/<slug>/``: ``#chapterList[data-cat]`` is the category id. Author,
  Raw Title and Translator come from the info grid; genres, status pill, synopsis.
- Chapters: ``/fiction/v1/chapters?category=N`` (oldest first). Each row has ``locked``;
  locked rows are skipped and counted.
- Body: ``div.contenta`` of the chapter page, ad inserts removed.
"""

import logging
from html import unescape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_PAGE_SIZE = 10  # novels per catalog page (the API ignores per_page)
_MAX_PAGES = 40  # chapter pages of 100 per novel
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class ShanghaiFantasyCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://shanghaifantasy.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self.cleaner.bad_css.update({'[class*="ai-viewport"]', '[class*="ai-insert"]'})

    @property
    def api(self) -> str:
        return f"{self.home_url}wp-json/fiction/v1/"

    def _novels(self, page: int, query: str = "") -> list[Any]:
        q = f"&query={quote_plus(query)}" if query else ""
        data = self.get_json(f"{self.api}novels/?page={page}{q}")
        return data if isinstance(data, list) else []

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(n.get("title", "")).strip(),
            url=n.get("permalink", ""),
            info=n.get("novelStat") or None,
            cover=n.get("novelImage") or None,
        )

    def search_novel(self, query: str) -> list[Any]:
        out: list[Any] = []
        for page in range(1, 6):
            items = self._novels(page, query)
            out += [self._result(n) for n in items]
            if len(items) < _PAGE_SIZE:
                break
        return out[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[Any]:
        first = offset // _PAGE_SIZE + 1
        last = min((offset + limit - 1) // _PAGE_SIZE + 1, first + 9)
        items: list[Any] = []
        for page in range(first, last + 1):
            got = self._novels(page)
            items += got
            if len(got) < _PAGE_SIZE:
                break
        start = offset - (first - 1) * _PAGE_SIZE
        return [self._result(n) for n in items[start : start + limit]]

    # -- novel --------------------------------------------------------- #

    def _field(self, soup: Tag, label: str) -> str:
        """Value of an info-grid row ``<p><span class="font-bold">Label: </span>value</p>``."""
        for span in soup.select("p > span.font-bold"):
            if span.get_text(strip=True).rstrip(":").strip() == label:
                text = (
                    span.parent.get_text(" ", strip=True)
                    if span.parent is not None
                    else ""
                )
                return text[len(span.get_text(strip=True)) :].strip()
        return ""

    def read_novel_info(self) -> None:
        soup = cast(Tag, self.get_soup(self.novel_url))
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        chapter_list = soup.select_one("#chapterList")
        if not chapter_list or not chapter_list.get("data-cat"):
            raise LNException(f"No chapter list on {self.novel_url}")
        cat = chapter_list["data-cat"]

        self.novel_title = unescape(
            cast(
                Tag, soup.select_one('p[class*="text-lg"][class*="font-bold"]')
            ).get_text(strip=True)
        )
        img = soup.select_one('img[class*="aspect-"]')
        self.novel_cover = (
            self.absolute_url(img["src"]) if img and img.get("src") else None
        )
        self.novel_author = self._field(soup, "Author")
        raw = self._field(soup, "Raw Title")
        self.alternative_titles = [raw] if raw else []
        translator = self._field(soup, "Translator")
        self.translators = [translator] if translator else []
        self.novel_tags = [
            a.get_text(strip=True) for a in soup.select('a[href*="/library/?genre="]')
        ]
        pill = soup.select_one('a[href*="/library/?status="]')
        self.status = (
            _STATUS.get(pill.get_text(strip=True).lower(), NovelStatus.unknown)
            if pill
            else NovelStatus.unknown
        )
        syn = soup.select_one('div[x-show*="Synopsis"]')
        self.novel_synopsis = syn.get_text("\n", strip=True) if syn else ""

        rows: list[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}chapters?category={cat}&order=asc&page={page}&per_page=100"
            )
            if not isinstance(data, list) or not data:
                break
            rows += data
            if len(data) < 100:
                break

        locked, seen = 0, set()
        self.volumes = [Volume(id=1)]
        for row in rows:
            url = row.get("permalink")
            if row.get("locked"):
                locked += 1
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            title = unescape(row.get("title", "")).strip()
            # Titles are "<novel> Chapter N": keep the chapter part only.
            if self.novel_title and title.lower().startswith(self.novel_title.lower()):
                rest = title[len(self.novel_title) :].lstrip(" -:–—")
                title = rest or title
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=title, url=url, volume=1)
            )
        logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.contenta")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        return self.cleaner.extract_contents(body)
