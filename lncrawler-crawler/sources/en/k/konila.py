"""Konila (konila.com) — English novels, custom Vite/Tailwind site.

- Catalog: ``/novels?page=N`` (24 cards per page); search: ``/novels?q=``.
- Novel: ``/novels/<slug>`` (labelled metadata blocks); chapters:
  ``/novels/<slug>/chapters``, one server-rendered list (``a[data-chapter-number]``).
- Paywall, per novel, guest access: chapters 1..N are free, later ones serve a
  teaser and "Your access ends at Ch. N". N is read from the last chapter (one
  request); rows after N are skipped and counted in the log.
- Body: ``article.prose``.
"""

import logging
import re
from typing import Any
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_LOCK_RE = re.compile(r"Your access ends at Ch\. ?(\d+)")
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_MAX_BROWSE_PAGES = 10


def _meta_row(soup: BeautifulSoup, label: str) -> Tag | None:
    for p in soup.select("div.my-4 p"):
        if p.get_text(" ", strip=True).startswith(label):
            return p
    return None


class KonilaCrawler(Crawler):
    base_url = "https://konila.com/"
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- listings ------------------------------------------------------ #

    def _cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        results: dict[str, Any] = {}
        for a in soup.select('a[href^="/novels/"]'):
            if not re.fullmatch(r"/novels/[^/?#]+", str(a.get("href", "") or "")):
                continue
            h2 = a.find("h2")
            if h2 is None:
                continue
            img = a.find("img")
            status = a.select_one("span.block")
            url = self.absolute_url(a["href"])
            results[url] = SearchResult(
                title=h2.get_text(" ", strip=True),
                url=url,
                info=status.get_text(" ", strip=True) if status else None,
                cover=self.image_url(img) if img else None,
            )
        return list(results.values())

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}novels?q={quote_plus(query)}")
        return self._cards(soup)[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen: set[str] = set()
        for page in range(1, _MAX_BROWSE_PAGES + 1):
            soup = self.get_soup(f"{self.home_url}novels?page={page}")
            new = [r for r in self._cards(soup) if r.url not in seen]
            if not new:
                break
            seen.update(r.url for r in new)
            results.extend(new)
            if len(results) >= offset + limit:
                break
        return results[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title = soup.select_one("h1")
        if title is None:
            raise LNException(f"Not a Konila novel page: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        author = _meta_row(soup, "Author:")
        if author:
            self.novel_author = ", ".join(
                a.get_text(" ", strip=True) for a in author.select("a")
            )
        translator = _meta_row(soup, "Translator:")
        if translator:
            self.translators = [
                a.get_text(" ", strip=True) for a in translator.select("a")
            ]
        alt = _meta_row(soup, "Alt Title:")
        if alt:
            self.alternative_titles = [
                alt.get_text(" ", strip=True)[len("Alt Title:") :].strip()
            ]

        cover = soup.select_one('img[alt="novel cover"]')
        if cover is not None:
            self.novel_cover = self.image_url(cover)

        heading = soup.find("h2", string=re.compile(r"^\s*Summary\s*$"))
        summary = heading.find_next_sibling("article") if heading else None
        if summary is not None:
            self.novel_synopsis = self.cleaner.extract_contents(summary)

        genres = [
            a.get_text(" ", strip=True) for a in soup.select('a[href^="/genres/"]')
        ]
        tags = [a.get_text(" ", strip=True) for a in soup.select('a[href^="/tags/"]')]
        self.novel_tags = list(dict.fromkeys(genres + tags))

        status = soup.select_one("div.flex.mb-4 span.ml-1")
        if status:
            self.status = _STATUS.get(
                status.get_text(strip=True).lower(), NovelStatus.unknown
            )

        self._read_chapters()

    def _read_chapters(self) -> None:
        soup = self.get_soup(f"{self.novel_url.rstrip('/')}/chapters")
        rows: list[Any] = []
        for a in soup.select("a[data-chapter-number]"):
            h3 = a.select_one("h3")
            title = re.sub(r"^\d+\.\s*", "", h3.get_text(" ", strip=True)) if h3 else ""
            rows.append(
                (
                    int(str(a["data-chapter-number"])),
                    self.absolute_url(a["href"]),
                    title,
                )
            )
        rows.sort()
        if not rows:
            return

        # Guest cutoff: the last row is locked when the cutoff is below it.
        last = self.get_soup(rows[-1][1])
        m = _LOCK_RE.search(last.get_text(" ", strip=True))
        cutoff = int(m.group(1)) if m else rows[-1][0]
        kept = [r for r in rows if r[0] <= cutoff]
        if len(kept) < len(rows):
            logger.info(
                "Skipped %d locked chapter(s) of %s",
                len(rows) - len(kept),
                self.novel_url,
            )
        for i, (_, url, title) in enumerate(kept, 1):
            self.chapters.append(Chapter(id=i, url=url, title=title))

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if _LOCK_RE.search(soup.get_text(" ", strip=True)):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        body = soup.select_one("article.prose")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        return self.cleaner.extract_contents(body)
