"""cclawtranslations.home.blog (CClaw Translations) — English translations of light novels.

WordPress.com blog. The project list is in two static pages, ``/ongoing-projects/``
and ``/completed-projects/``; each project has a table of contents page ending in
``-toc/`` that lists its volumes (``h2`` "Volume N") and chapter posts. Chapter
text is the post ``.entry-content``.

The public WordPress.com API (``public-api.wordpress.com``) is not used: every
post is in one category, so it does not separate the novels. The project pages
are the catalog, so search and browse read them (about 30 projects, two requests).
Licensed and dropped projects are not listed: their pages carry no readable TOC.
"""

import logging
import re
import time
from typing import Any, ClassVar, cast

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_VOLUME_RE = re.compile(r"^\s*Volume\s+(\d+)", re.IGNORECASE)
_SKIP_TITLE_RE = re.compile(r"^\s*illustrations?\s*$", re.IGNORECASE)
_BOILERPLATE_RE = re.compile(
    r"^\s*(join the discord|if you like our work)", re.IGNORECASE
)
# The project lists change rarely; one hour keeps a batch download from
# re-reading them for every novel (each novel gets a new crawler instance).
_PROJECT_CACHE_TTL = 3600.0
_project_cache: dict[
    str, tuple[Any, ...]
] = {}  # home_url -> (monotonic time, project map)
_LISTS = (
    ("ongoing-projects/", NovelStatus.ongoing),
    ("completed-projects/", NovelStatus.completed),
)


class CclawTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://cclawtranslations.home.blog/"]
    language = "en"

    # -- helpers ------------------------------------------------------- #

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _project_lists(self) -> dict[str, tuple[Any, ...]]:
        """Map each project TOC URL to (status, title), read from the project pages."""
        hit = _project_cache.get(self.home_url)
        if hit and time.monotonic() - hit[0] < _PROJECT_CACHE_TTL:
            return cast(dict[str, tuple[Any, ...]], hit[1])

        found: dict[str, tuple[Any, ...]] = {}
        for path, status in _LISTS:
            soup = self.get_soup(f"{self.home_url}{path}")
            for a in soup.select("a[href]"):
                href = str(a["href"]).split("?")[0]
                if href.endswith("-toc/") and href.startswith(self.home_url):
                    text = a.get_text(" ", strip=True)
                    # An image link has no text; keep the first titled link instead.
                    if text and href not in found:
                        found[href] = (status, text)
        if not found:
            raise LNException("No projects found on the project pages")
        _project_cache[self.home_url] = (time.monotonic(), found)
        return found

    # -- search / browse ----------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        return [
            SearchResult(title=title, url=toc_url, info=status.value)
            for toc_url, (status, title) in self._project_lists().items()
        ]

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        status_by_url = self._project_lists()
        status, _ = status_by_url.get(
            self.novel_url.split("?")[0], (NovelStatus.unknown, "")
        )
        self.status = status

        title_el = soup.select_one("h1.entry-title, h1")
        raw = title_el.get_text(" ", strip=True) if title_el else ""
        self.novel_title = re.sub(r"\s+ToC\s*$", "", raw, flags=re.IGNORECASE).strip()
        if not self.novel_title:
            raise LNException(f"No title on {self.novel_url}")

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])

        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"No table of contents on {self.novel_url}")

        volume_id = 0
        volume_titles: dict[int, str] = {}
        covers: dict[int, str] = {}
        seen = set()
        for el in content.find_all(True):
            if el.name in ("h2", "h3"):
                m = _VOLUME_RE.match(el.get_text(" ", strip=True))
                if m:
                    volume_id = int(m.group(1))
                    volume_titles[volume_id] = f"Volume {volume_id}"
                continue
            if el.name == "img" and volume_id and volume_id not in covers:
                src = self.image_url(el)
                if src:
                    covers[volume_id] = src
                continue
            if el.name != "a" or not el.get("href"):
                continue
            href = str(el["href"]).split("?")[0]
            text = el.get_text(" ", strip=True)
            if "cclawtranslations.home.blog/20" not in href or _SKIP_TITLE_RE.match(
                text
            ):
                continue
            if href in seen or not text:
                continue
            seen.add(href)
            vol = volume_id or 1
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=href,
                    title=text,
                    volume=vol,
                )
            )

        used = sorted({c.volume for c in self.chapters if c.volume is not None})
        self.volumes = [
            Volume(
                id=v,
                title=volume_titles.get(v, f"Volume {v}"),
                cover_url=covers.get(v),
            )
            for v in used
        ]
        if not self.chapters:
            logger.warning("No chapters found for %s", self.novel_url)
        # The TOC carries no synopsis; its meta description is the chapter list.
        # Drop the page so the core fallback does not pick that text up.
        self.last_soup = None

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one(".entry-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, .wpcom-remote-login"
        ):
            bad.extract()
        for p in body.find_all("p"):
            if _BOILERPLATE_RE.match(p.get_text(" ", strip=True)):
                p.extract()

        return self.cleaner.extract_contents(body)
