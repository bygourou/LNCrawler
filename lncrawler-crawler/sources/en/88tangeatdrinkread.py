"""88tangeatdrinkread.wordpress.com (88Tang Eat Drink Read) — English translations of Chinese novels.

WordPress.com blog (theme pubtwentyseventeen). Each novel has a "Table of
Content" post listing its chapter posts (``.../<novel-slug>-chapter-N/``); the
post with ``-table-of-content`` in its slug is the TOC. Novels are found through
the site search for "table of content" (paginated, TOC posts filtered by slug),
since category archives put the TOC far from the first chapters. Chapter text is
the post ``.entry-content``. Repost slugs (``-chapter-N-part-2``) are merged into
the chapter number they repeat.
"""

import logging
import re
import time
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_MAX_SEARCH_PAGES = 4
_CHAPTER_RE = re.compile(r"-chapter-(\d+)(-part-\d+)?/?$")
_TOC_SLUG_RE = re.compile(r"-table-of-contents?$")
# Headings read "Title by Author ~Table of\xa0Content~"; date-only anchors appear on search pages.
_TOC_SUFFIX = re.compile(r"[\s~–\-]*Table\s+of\s+Contents?[\s~–\-]*$", re.IGNORECASE)
_DATE_RE = re.compile(r"\d{1,2} \w+ \d{4}(\s+\d{1,2} \w+ \d{4})?")
# Heading split at the word "by", with or without a space before it ("《Title》by Author").
_BY_RE = re.compile(r"\s*\bby\b")
_CACHE_TTL = 3600.0
_toc_cache: dict[
    str, tuple[float, dict[str, str]]
] = {}  # home -> (time, {toc_url: title})


def _split_title(raw: str) -> tuple[str, str]:
    """(title, author) from a heading "Title by Author"; author is "" when there is no "by"."""
    parts = _BY_RE.split(raw, 1)
    title = parts[0].strip().rstrip(" –-").strip()
    author = parts[1].strip() if len(parts) > 1 else ""
    return title, author


class EatDrinkReadCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://88tangeatdrinkread.wordpress.com/"]
    language = "en"

    # -- helpers ------------------------------------------------------- #

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _tocs_in(self, soup: BeautifulSoup, found: dict[str, str]) -> int:
        """Add the TOC posts linked from a search page to ``found``; return how many were new."""
        before = len(found)
        # Results sit in <article>; sidebar and footer links list every TOC.
        for a in soup.select("article a[href]"):
            href = str(a["href"]).split("?")[0]
            if not href.startswith(self.home_url) or "table-of-content" not in href:
                continue
            if href in found:
                continue
            text = _TOC_SUFFIX.sub("", a.get_text(" ", strip=True)).strip()
            if text and not _DATE_RE.fullmatch(text):
                found[href] = text
        return len(found) - before

    def _toc_map(self) -> dict[str, str]:
        """Map each novel TOC URL to a title, read from the site search pages."""
        hit = _toc_cache.get(self.home_url)
        if hit and time.monotonic() - hit[0] < _CACHE_TTL:
            return hit[1]

        found: dict[str, str] = {}
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            path = "" if page == 1 else f"page/{page}/"
            soup = self.get_soup(f"{self.home_url}{path}?s=table+of+content")
            if not self._tocs_in(soup, found):
                break

        if not found:
            raise LNException("No TOC posts found in the site search")
        _toc_cache[self.home_url] = (time.monotonic(), found)
        return found

    # -- search / browse ----------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen_titles = set()
        for url, title in self._toc_map().items():
            key = title.lower()
            if key in seen_titles:
                continue
            seen_titles.add(key)
            results.append(SearchResult(title=_split_title(title)[0], url=url))
        return results

    def search_novel(self, query: str) -> list[SearchResult]:
        query = query.strip()
        if not query:
            return []
        # The site search matches the TOC posts by title, author and Chinese title.
        soup = self.get_soup(f"{self.home_url}?s=table+of+content+{quote_plus(query)}")
        found: dict[str, str] = {}
        self._tocs_in(soup, found)
        return [
            SearchResult(title=_split_title(t)[0], url=u)
            for u, t in list(found.items())[:50]
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        toc_url = self.novel_url.split("?")[0]
        # The TOC post has no status field.
        self.status = NovelStatus.unknown
        soup = self.get_soup(toc_url)

        title_el = soup.select_one("h1.entry-title, h1")
        raw = title_el.get_text(" ", strip=True) if title_el else ""
        raw = _TOC_SUFFIX.sub("", raw).strip()
        if not raw:
            raise LNException(f"No title on {toc_url}")
        self.novel_title, author = _split_title(raw)
        if author:
            self.novel_author = author

        # No cover: og:image is the site's paper-journal logo on every post.

        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"No table of contents on {toc_url}")

        by_number: dict[int, tuple[bool, str]] = {}
        for a in content.select("a[href]"):
            href = str(a["href"]).split("?")[0]
            if not href.startswith(self.home_url):
                continue
            m = _CHAPTER_RE.search(href)
            if not m:
                continue
            num, part = int(m.group(1)), bool(m.group(2))
            if num not in by_number or (by_number[num][0] and not part):
                by_number[num] = (part, href)

        for num in sorted(by_number):
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=by_number[num][1],
                    title=f"Chapter {num}",
                )
            )

        syn = self._synopsis_link(soup, content, toc_url)
        if syn:
            self.novel_synopsis = self._synopsis(syn)

        if not self.chapters:
            logger.warning("No chapters found for %s", toc_url)
        # The TOC page itself has no synopsis that the core fallback should use.
        self.last_soup = None

    def _synopsis_link(self, soup: BeautifulSoup, content: Any, toc_url: str) -> Any:
        """The novel's synopsis post.

        In the TOC body it is the first link after a "Synopsis" heading paragraph. Otherwise it is a
        site-menu "Synopsis" link whose slug is this TOC's slug, with or without "-synopsis".
        """

        def other_post(a: Any) -> bool:
            return (
                a is not None
                and a["href"].split("?")[0].startswith(self.home_url)
                and a["href"].split("?")[0] != toc_url
            )

        for p in content.find_all("p"):
            if p.get_text(" ", strip=True) == "Synopsis":
                a = p.find_next("a", href=True)
                if other_post(a):
                    return a["href"].split("?")[0]
        stem = _TOC_SLUG_RE.sub("", toc_url.rstrip("/").rsplit("/", 1)[-1])
        for a in soup.select("a[href]"):
            href = str(a["href"]).split("?")[0]
            if (
                other_post(a)
                and a.get_text(" ", strip=True) == "Synopsis"
                and href.rstrip("/").rsplit("/", 1)[-1] in (stem, stem + "-synopsis")
            ):
                return href
        return None

    def _synopsis(self, url: str) -> str:
        """The novel's own "synopsis" post: its paragraphs, one per line."""
        body = self.get_soup(url).select_one(".entry-content")
        if body is None:
            raise LNException(f"No synopsis body at {url}")
        if any(
            _CHAPTER_RE.search(str(a["href"]).split("?")[0])
            for a in body.select("a[href]")
        ):
            return ""  # a chapter list under another slug, not a synopsis
        for bad in body.select(".sharedaddy, .jp-relatedposts, script, style"):
            bad.extract()
        paras = [p.get_text(" ", strip=True) for p in body.find_all("p")]
        return "\n".join(t for t in paras if t)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LockedChapter(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one(".entry-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, "
            ".wpcom-remote-login, .post-navigation"
        ):
            bad.extract()
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) < 80 and p.find("a", href=re.compile(r"table-of-content")):
                p.extract()

        return self.cleaner.extract_contents(body)
