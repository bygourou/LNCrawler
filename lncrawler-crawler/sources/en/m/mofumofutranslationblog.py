"""mofumofutranslationblog.wordpress.com - fan translations, WordPress.com.

Chapters are WordPress.com pages, not category posts, so the category template
does not apply. A novel is a top-level page (``/<novel>/``) that links to its own chapter
pages in reading order.

Catalog: the novels are the site's top-level pages that link to chapter pages;
menu, announcement and list pages link to none and are left out. Chapter pages
are recognised by their slug (``...-volume-<n>-<part>``, where the part is a
chapter, a prologue, an epilogue or another unnumbered part).

Quirks handled here:
- Chapter pages are grouped by volume (from the slug); the volume names are the
  site's "Volume N: <name>" headings on the novel page when present.
- Chapter titles are the site's own part names ("Prologue", "Chapter 3").
  Unnumbered parts that repeat across volumes get their volume appended.
- Navigation runs ("Previous Chapter Main Page Next Chapter") are removed from
  inside paragraphs as well as from whole paragraphs.
"""

import logging
import re
from collections import Counter
from html import unescape
from typing import Any, ClassVar
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

_CHAPTER_SLUG = re.compile(r"-volume-(\d+)-([a-z][a-z0-9]*(?:-[a-z0-9]+)*)$")
_NAV_LINE = re.compile(
    r"^\s*(?:Main Page|Next Chapter|Previous Chapter|Prev Chapter|Next|Previous|Prev|Table of Contents)\s*$",
    re.IGNORECASE,
)
_NAV_PHRASE = r"(?:(?:Previous|Prev|Next)\s+Chapter|Main\s+Page|Table\s+of\s+Contents)"
_NAV_RUN = re.compile(
    rf"{_NAV_PHRASE}(?:\s*[|/·•→>-]*\s*(?:{_NAV_PHRASE}|Previous|Prev|Next))*",
    re.IGNORECASE,
)
_ARROW_LINE = re.compile(r"(?:->|→)\s*$")
# whole path segments of WordPress system and archive pages (not novels)
_SKIP_SEGMENT = re.compile(
    r"wp-[a-z.-]*|category|tag|author|page|feed|search|\d{4}", re.IGNORECASE
)


def _part_title(part: str) -> str:
    """'chapter-4-2' -> 'Chapter 4.2'; 'prologue' -> 'Prologue'."""
    m = re.fullmatch(r"chapter-(\d+(?:-\d+)*)", part)
    if m:
        return "Chapter " + m.group(1).replace("-", ".")
    return part.replace("-", " ").capitalize()


class MofuMofuTranslationCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://mofumofutranslationblog.wordpress.com/"
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._novels_cache: list[dict[str, Any]] | None = None

    # -- site structure ------------------------------------------------ #

    def _path(self, href: str) -> str | None:
        href = (href or "").split("#")[0].split("?")[0]
        if not href.startswith(self.home_url):
            return None
        return href[len(self.home_url) :].strip("/")

    def _slug_of(self, href: str) -> str | None:
        """Slug of a top-level page on this site."""
        path = self._path(href)
        if not path or "/" in path or _SKIP_SEGMENT.fullmatch(path):
            return None
        return path

    def _chapter_slug_of(self, href: str) -> str | None:
        """Last path segment of a page link, so nested URLs like /<novel>/<chapter>/ work."""
        path = self._path(href)
        if not path or _SKIP_SEGMENT.fullmatch(path.split("/")[0]):
            return None
        return path.rsplit("/", 1)[-1]

    def _novel_page(self, slug: str) -> dict[str, Any] | None:
        soup = self.get_soup(f"{self.home_url}{slug}/")
        body = soup.select_one(".entry-content") or soup.body
        if body is None:
            return None
        text = body.get_text(" ", strip=True)

        seen = set()
        chapters: list[Any] = []
        for a in body.select("a[href]"):
            cslug = self._chapter_slug_of(str(a["href"]))
            if not cslug or cslug == slug or cslug in seen:
                continue
            m = _CHAPTER_SLUG.search(cslug)
            if not m:
                continue
            seen.add(cslug)
            chapters.append((cslug, int(m.group(1)), m.group(2)))
        if not chapters:
            return None

        vol_names: dict[Any, Any] = {}
        for el in body.find_all(["h1", "h2", "h3", "h4", "h5", "p", "strong"]):
            hm = re.match(
                r"\s*Volume\s+(\d+)\s*[:：]\s*(.+)", el.get_text(" ", strip=True)
            )
            if hm and int(hm.group(1)) not in vol_names:
                vol_names[int(hm.group(1))] = hm.group(2).strip()

        author = re.search(
            r"Author\s*:\s*(.+?)\s*(?=Illustrator|Artist|Synopsis|Story Synopsis|Contents|Volume \d|$)",
            text,
        )
        synopsis = re.search(
            r"Synopsis\s*:?\s*(.+?)\s*(?=Volume \d|Contents|Characters introduction|Share this|$)",
            text,
        )
        title = (
            unescape(soup.title.string or "").split(" | ")[0].strip()
            if soup.title
            else slug
        )

        return {
            "slug": slug,
            "url": f"{self.home_url}{slug}/",
            "title": title,
            "author": author.group(1).strip() if author else "",
            "synopsis": synopsis.group(1).strip() if synopsis else "",
            "vol_names": vol_names,
            "chapters": chapters,
        }

    def _novels(self) -> list[dict[str, Any]]:
        if self._novels_cache is not None:
            return self._novels_cache
        home = self.get_soup(self.home_url)
        seen = set()
        out: list[Any] = []
        for a in home.select("a[href]"):
            slug = self._slug_of(str(a["href"]))
            if not slug or slug in seen or _CHAPTER_SLUG.search(slug):
                continue
            seen.add(slug)
            page = self._novel_page(slug)
            if page:
                out.append(page)
        self._novels_cache = out
        return out

    # -- template hooks ------------------------------------------------ #

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [
            SearchResult(
                title=n["title"], url=n["url"], info=f"{len(n['chapters'])} chapters"
            )
            for n in self._novels()
            if q in n["title"].lower()
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            SearchResult(
                title=n["title"], url=n["url"], info=f"{len(n['chapters'])} chapters"
            )
            for n in self._novels()
        ][offset : offset + limit]

    def read_novel_info(self) -> None:
        slug = urlparse(self.novel_url).path.strip("/").split("/")[0]
        page = self._novel_page(slug)
        if not page:
            raise LNException(f"Not a novel page: {self.novel_url}")

        self.novel_title = page["title"]
        self.novel_author = page["author"]
        self.novel_synopsis = page["synopsis"]

        vols: dict[str, Any] = {}
        rows: list[Any] = []
        for cslug, vol, part in page["chapters"]:
            if vol not in vols:
                name = page["vol_names"].get(vol, f"Volume {vol}")
                vols[vol] = Volume(id=vol, title=name)
            rows.append((cslug, vol, _part_title(part)))
        repeated = Counter(title for _, _, title in rows)
        for i, (cslug, vol, title) in enumerate(rows, start=1):
            if not title.startswith("Chapter ") and repeated[title] > 1:
                title = f"{title} (Volume {vol})"
            self.chapters.append(
                Chapter(
                    id=i,
                    url=f"{self.home_url}{cslug}/",
                    title=title,
                    volume=vol,
                    volume_title=vols[vol].title,
                )
            )
        self.volumes = list(vols.values())

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        entry = soup.select_one(".entry-content")
        if entry is None:
            raise LNException(f"No content at {chapter.url}")
        for p in entry.select("p"):
            text = p.get_text(" ", strip=True)
            if _NAV_LINE.match(text) or (len(text) < 60 and _ARROW_LINE.search(text)):
                p.decompose()
        for s in entry.find_all(string=True):
            if _NAV_RUN.search(s):
                rest = _NAV_RUN.sub("", s)
                if rest.strip():
                    s.replace_with(rest)
                else:
                    s.extract()
        return self.cleaner.extract_contents(entry)
