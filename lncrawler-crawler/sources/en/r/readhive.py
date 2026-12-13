"""Readhive (readhive.org) — human-translated novels in English.

Custom Laravel frontend over a WordPress backend. Novel pages are
server-rendered (``/series/<id>/``), chapters at ``/series/<id>/<n>/``.
The newest chapters of a novel are premium (paid in "honeys", marked in
the table of contents with a red honey badge); those rows are skipped
and counted. Chapter text lives in the prose block of the chapter page;
the "Author's Thoughts" box beside it is site furniture and is dropped.
Search and the series browser are the site's ``/ajax`` endpoint
(``action=search`` / ``action=fetch_browse``); the browse form carries a
per-page token that is read from the browse page HTML.
"""

import html
import logging
import re
from typing import Any, ClassVar
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

_BROWSE_TOKEN = re.compile(r"browse\('([0-9a-f]+)'\)")
_MAX_BROWSE_PAGES = 200
# Trailing relative timestamp on a TOC row fallback title
# ("Chapter 87 3 days ago"); anchored so "Trapped in the Cave" survives.
_RELATIVE_TS_RE = re.compile(
    r"\s*(?:·|-)?\s*\b\d+\s+(?:second|minute|hour|day|week|month|year)s?\s+ago\s*$",
    re.IGNORECASE,
)
# Fallback candidates that are a status/count, never a person.
_NOT_AUTHOR_RE = re.compile(
    r"^(?:ongoing|completed|complete|hiatus|on hiatus|unknown|"
    r"\d+\s+chapters?|chapter\s+\d+)$",
    re.IGNORECASE,
)
_DEFAULT_COVER_RE = re.compile(r"no-image|default|placeholder|logo", re.IGNORECASE)


class ReadhiveCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://readhive.org/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- listings ------------------------------------------------------ #

    def _ajax(self, data: dict[str, str]) -> Any:
        return self.post_response(f"{self.home_url}ajax", data=data).json()

    def search_novel(self, query: str) -> list[SearchResult]:
        payload = self._ajax({"action": "search", "query": query})
        items = payload.get("data") if isinstance(payload, dict) else None
        results: list[SearchResult] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            title = item.get("title")
            if not url or not title:
                continue
            cover = item.get("thumb")
            results.append(
                SearchResult(
                    title=html.unescape(str(title)).strip(),
                    url=self.absolute_url(str(url)),
                    cover=self.absolute_url(str(cover)) if cover else None,
                )
            )
        return results[:50]

    def _browse_token(self) -> str:
        soup = self.get_soup(f"{self.home_url}browse-series/")
        m = _BROWSE_TOKEN.search(str(soup))
        if not m:
            raise LNException("Readhive browse token not found")
        return m.group(1)

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        token = self._browse_token()
        results: list[SearchResult] = []
        seen: set[str] = set()
        page = 1
        while len(results) < offset + limit and page <= _MAX_BROWSE_PAGES:
            payload = self._ajax(
                {
                    "action": "fetch_browse",
                    "post": token,
                    "search": "",
                    "orderBy": "recent",
                    "curpage": str(page),
                }
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            posts = data.get("posts") if isinstance(data, dict) else None
            if not posts:
                break
            new = 0
            for post in posts:
                if not isinstance(post, dict):
                    continue
                url = post.get("permalink")
                title = post.get("title")
                if not url or not title:
                    continue
                url = self.absolute_url(str(url))
                if url in seen:
                    continue
                seen.add(url)
                genres = [
                    str(g.get("name")).strip()
                    for g in post.get("genres") or []
                    if isinstance(g, dict) and g.get("name")
                ]
                thumb = post.get("thumbnail")
                results.append(
                    SearchResult(
                        title=html.unescape(str(title)).strip(),
                        url=url,
                        info=" | ".join(genres) if genres else None,
                        cover=self.absolute_url(str(thumb)) if thumb else None,
                    )
                )
                new += 1
            if not new:
                break
            total = data.get("pages") if isinstance(data, dict) else None
            if total is not None and str(total).isdigit() and page >= int(str(total)):
                break
            page += 1
        return results[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title_tag = soup.select_one("h1")
        if not title_tag:
            raise LNException(f"Not a Readhive series page: {self.novel_url}")
        self.novel_title = title_tag.get_text(" ", strip=True)

        # No /author/ links on the site; the byline is the span under the
        # title heading. Take a linked author first if one ever appears,
        # and never accept a status/count-shaped fallback.
        author_el = None
        if title_tag.parent is not None:
            author_el = title_tag.parent.select_one("a[href*='/author/']")
            if author_el is None:
                author_el = title_tag.parent.select_one("span.leading-7")
            if author_el is None:
                author_el = title_tag.parent.select_one("span")
        if author_el is not None:
            candidate = author_el.get_text(" ", strip=True)
            if candidate and not _NOT_AUTHOR_RE.match(candidate):
                self.novel_author = candidate

        cover: Tag | None = None
        for img in soup.select("img"):
            if str(img.get("alt") or "").endswith(" Cover"):
                cover = img
                break
        if cover is not None:
            self.novel_cover = self.image_url(cover)
        if not self.novel_cover:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                og_url = self.absolute_url(str(og["content"]))
                filename = urlparse(og_url).path.rsplit("/", 1)[-1]
                if not _DEFAULT_COVER_RE.search(filename):
                    self.novel_cover = og_url

        self.genres = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select("a[href*='/genre/']")
                if a.get_text(" ", strip=True)
            )
        )
        self.tags = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select("a[href*='/tag/']")
                if a.get_text(" ", strip=True)
            )
        )

        for h2 in soup.find_all("h2"):
            if h2.get_text(" ", strip=True) == "Synopsis":
                div = h2.find_next_sibling("div")
                if div is not None:
                    self.novel_synopsis = self.cleaner.extract_contents(div)
                break

        self._parse_chapters(soup)
        self.volumes = [Volume(id=1, title="")]

    def _parse_chapters(self, soup: BeautifulSoup) -> None:
        base = self.novel_url.rstrip("/") + "/"
        chapter_re = re.compile(rf"^{re.escape(base)}(\d+)$")
        # Scope to the releases tab: the hero "Read" button also links the
        # newest chapter, outside the (premium-marked) table of contents.
        scope: BeautifulSoup | Tag = soup
        for div in soup.find_all("div", attrs={"x-show": True}):
            if "releases" in str(div.get("x-show")):
                scope = div
                break
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        locked = 0
        for a in scope.select("a[href]"):
            href = str(a["href"])
            url = self.absolute_url(href)
            if not chapter_re.match(url):
                continue
            if url in seen:
                continue
            seen.add(url)
            if a.select_one("span.bg-red"):
                locked += 1
                continue
            title_tag = a.select_one("span.ml-1")
            if title_tag is not None:
                title = title_tag.get_text(" ", strip=True)
            else:
                title = _RELATIVE_TS_RE.sub("", a.get_text(" ", strip=True)).strip()
            found.append((url, title))
        if not found:
            raise LNException(f"No chapters listed at {self.novel_url}")
        for url, title in reversed(found):
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=title, url=url, volume=1)
            )
        if locked:
            logger.info("Skipped %d premium chapter(s) of %s", locked, self.novel_url)

    # -- chapter ------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        # Premium ("honeys") chapters carry a .mycred-sell-visitor box
        # instead of prose; test the whole page before selecting a body.
        page_text = soup.get_text(" ", strip=True)
        if soup.select_one(".mycred-sell-visitor") is not None or (
            "Premium Content" in page_text and "honeys" in page_text
        ):
            raise LockedChapter(f"Premium chapter (honeys): {chapter.url}")
        body = soup.select_one("div.prose > div.mb-4")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        byline = body.select_one("div.flex.flex-col")
        if byline is not None:
            byline.decompose()
        for p in body.find_all("p"):
            if not p.get_text(strip=True):
                p.decompose()
        for img in body.select("img[src]"):
            img["src"] = self.absolute_url(str(img["src"]))
        return self.cleaner.extract_contents(body)
