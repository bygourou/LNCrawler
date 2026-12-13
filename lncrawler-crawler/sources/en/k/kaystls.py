"""kaystls.site (Kay's translations) - English translations, WordPress.

- Catalog: ``/browse/`` cards via admin-ajax ``kay_browse_query`` (nonce from the grid),
  20 per page, about 82 series. Search: admin-ajax ``kay_series_search``.
- Chapter list: the series page embeds ``window.KaySeriesTOCData`` (all chapters, with
  titles). The hidden ``input.lockedChapters`` lists the locked chapter URLs; they are
  skipped and counted in the log. Locked chapters answer "This chapter is locked".
- Body: ``.entry-content`` of the chapter page; the Patreon/Ko-fi blocks are removed.
- Measured (per novel, locked share from the series page): frontier-magic-pharmacist
  86 percent free, going-to-another-world 95, fairyland-technology-overlord 94,
  reincarnated-in-the-mastermind 86. Others are 47 to 72 percent free.
- The REST ``kaystls-chapters/v1`` API answers 403 without credentials: not used.
"""

import json
import logging
import re
from typing import Any, ClassVar, cast

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_LOCKED_TEXT = "This chapter is locked"
_MAX_BROWSE_PAGES = 10


def _toc_data(html: str) -> dict[str, Any]:
    i = html.find("window.KaySeriesTOCData")
    if i < 0:
        return {}
    start = html.find("{", i)
    depth = 0
    for k in range(start, len(html)):
        if html[k] == "{":
            depth += 1
        elif html[k] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(html[start : k + 1])
    return {}


class KaysTLCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://kaystls.site/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _ajax(self, data: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Referer": f"{self.home_url}browse/",
            "X-Requested-With": "XMLHttpRequest",
        }
        return self.post_response(
            f"{self.home_url}wp-admin/admin-ajax.php", data=data, headers=headers
        ).json()

    def _cards(self, html: str) -> list[SearchResult]:
        out: list[SearchResult] = []
        for card in self.make_soup(html).select(".kay-card"):
            a = card.select_one(".kay-card-title a[href]") or card.select_one("a[href]")
            if a is None:
                continue
            img = card.select_one("img")
            out.append(
                str(
                    SearchResult(
                        title=a.get_text(" ", strip=True),
                        url=a["href"],
                        info=None,
                        cover=self.image_url(img) if img is not None else None,
                    )
                )
            )
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        rows = self._ajax({"action": "kay_series_search", "q": query.strip()})
        return [
            SearchResult(title=r["title"], url=r["url"], cover=r.get("image") or None)
            for r in rows[:50]
            if r.get("url")
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        nonce = cast(
            Tag, self.get_soup(f"{self.home_url}browse/").select_one("#kay-browse-grid")
        )["data-nonce"]
        items: list[SearchResult] = []
        for page in range(1, _MAX_BROWSE_PAGES + 1):
            res = self._ajax(
                {
                    "status": "all",
                    "sort": "popular",
                    "page": page,
                    "action": "kay_browse_query",
                    "_wpnonce": nonce,
                }
            )
            cards = self._cards(res.get("html", ""))
            if not cards:
                break
            items += cards
            if len(items) >= offset + limit:
                break
        return items[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = cast(Tag, self.get_soup(self.novel_url))
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        html = str(soup)
        toc = _toc_data(html)
        if not toc.get("chapters"):
            raise LNException(f"No chapter list on {self.novel_url}")

        self.novel_title = cast(Tag, soup.select_one(".wp-block-columns h1")).get_text(
            " ", strip=True
        )
        cover = soup.select_one(".wp-block-cover__image-background")
        if cover is not None:
            self.novel_cover = self.image_url(cover)
        self.status = _STATUS.get(toc.get("statusKey", ""), NovelStatus.unknown)

        h4 = soup.find(lambda t: t.name == "h4" and "Synopsis" in t.get_text())
        synopsis: list[Any] = []
        for p in h4.find_next_siblings("p") if h4 else []:
            if p.select_one("a[href]"):
                break
            synopsis.append(p.get_text(" ", strip=True))
        self.novel_synopsis = "\n".join(s for s in synopsis if s)

        lock_input = str(soup.select_one("input.lockedChapters"))
        locked = (
            set((lock_input.get("value") or "").split(",")) if lock_input else set()
        )
        locked.discard("")
        skipped = 0
        for ch in toc["chapters"]:
            if ch["href"] in locked:
                skipped += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=ch["href"],
                    title=ch.get("title", ""),
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, %d locked skipped",
            self.novel_title,
            len(self.chapters),
            skipped,
        )
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        ec = self.get_soup(chapter.url).select_one(".entry-content")
        if ec is None:
            raise LNException(f"No content at {chapter.url}")
        if _LOCKED_TEXT in ec.get_text(" ", strip=True):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        for bad in ec.select(".donate, .ko-fi-button"):
            bad.decompose()
        for el in ec.find_all(True):
            if (
                re.sub(r"[\s|]+", " ", el.get_text(" ", strip=True)).strip()
                == "Previous chapter TOC Next chapter"
            ):
                el.decompose()
        # Chapter 1 starts with a site banner (logo, tagline): drop what precedes the heading.
        key = re.split(r"[:：]", chapter.title or "")[0].strip()
        tags = ec.find_all(["p", "h1", "h2", "h3", "h4", "img"])
        hit = next(
            (
                i
                for i, el in enumerate(tags)
                if el.name != "img"
                and key
                and el.get_text(" ", strip=True).startswith(key)
            ),
            None,
        )
        for el in tags[:hit] if hit else []:
            el.decompose()
        return self.cleaner.extract_contents(ec)
