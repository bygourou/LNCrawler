"""5201314translation.wordpress.com (5201314 Translation) — English translations of Chinese novels.

WordPress.com blog (theme pub). Novels are listed on ``/completed/`` and
``/ongoing/``. Each novel post links its chapter posts (``/YYYY/MM/DD/<slug>/``)
in ``.entry-content``. "One shot" entries whose text is an external Google Docs
link have no in-site chapter list and are skipped.
"""

import logging
import re
import time
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_LISTS = (("completed/", NovelStatus.completed), ("ongoing/", NovelStatus.ongoing))
_DATED_RE = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")
# Announcement and rules posts share the post format but are not chapters. Matched on the whole slug
# only, so a novel whose title merely starts with "rules" is kept.
_NOT_CHAPTER_SLUG_RE = re.compile(
    r"^(announcements?|rules)(-\d{4})?(-(update|guidelines|and-guidelines))?$",
    re.IGNORECASE,
)
# Novel pages list their chapters after a "Main Story" heading; links above it (rules, role sheets) are
# not chapters. A page without the heading keeps every link.
_MAIN_STORY_RE = re.compile(r"main\s+story", re.IGNORECASE)
# On the completed/ongoing lists, series entries follow a "Series" heading and one-shot entries follow
# a "One shot" heading. One-shots are not novels in the catalog.
_SERIES_RE = re.compile(r"series\b", re.IGNORECASE)
_ONE_SHOT_RE = re.compile(r"one[\s-]?shots?", re.IGNORECASE)
# Chapter nav line at the end of a body: "PREV TOC NEXT".
_NAV_LINE_RE = re.compile(r"^\s*((prev|previous|next|toc)\s*)+$", re.IGNORECASE)
# Novel pages title themselves "<Title> TOC"; the suffix is not part of the title.
_TOC_SUFFIX_RE = re.compile(
    r"[\s–\-~|:]*\b(table\s+of\s+contents?|toc)\s*$", re.IGNORECASE
)
_CACHE_TTL = 3600.0
# A chapter body that is only a link to an off-site copy (e.g. a Google Docs file) has little other text.
_URL_RE = re.compile(r"https?://\S+")
_OFFSITE_MAX_PROSE = 60


def _is_announcement_slug(slug: str) -> bool:
    """True only when the whole slug matches a known announcement/rules post pattern."""
    return _NOT_CHAPTER_SLUG_RE.fullmatch(slug) is not None


# home -> (time, {novel_url: (status, title)})
_catalog_cache: dict[str, tuple[float, dict[str, tuple[NovelStatus, str]]]] = {}


class Translation5201314Crawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://5201314translation.wordpress.com/"]
    language = "en"

    # -- helpers ------------------------------------------------------- #

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _series_links(self, soup: BeautifulSoup) -> list[tuple[str, str]]:
        """(url, title) of the series entries on a completed/ongoing list page."""
        out: list[Any] = []
        for article in soup.select("article"):
            one_shot = False
            for el in article.descendants:
                name = getattr(el, "name", None)
                if name == "p":
                    text = el.get_text(" ", strip=True)
                    if _ONE_SHOT_RE.fullmatch(text):
                        one_shot = True
                    elif _SERIES_RE.match(text):
                        one_shot = False
                elif (
                    name == "a"
                    and isinstance(el, Tag)
                    and el.get("href")
                    and not one_shot
                ):
                    href = str(el["href"]).split("?")[0]
                    text = el.get_text(" ", strip=True)
                    if (
                        text
                        and href.startswith(self.home_url)
                        and _DATED_RE.search(href)
                    ):
                        out.append((href, text))
        return out

    def _has_in_site_chapters(self, url: str) -> bool:
        """True when the novel's post links chapter posts on this site (not only an external reader)."""
        content = self.get_soup(url).select_one(".entry-content")
        if content is None:
            return False
        for a in content.select("a[href]"):
            href = str(a["href"]).split("?")[0]
            if (
                href != url
                and href.startswith(self.home_url)
                and _DATED_RE.search(href)
            ):
                return True
        return False

    def _novel_map(self) -> dict[str, tuple[NovelStatus, str]]:
        hit = _catalog_cache.get(self.home_url)
        if hit and time.monotonic() - hit[0] < _CACHE_TTL:
            return hit[1]

        found: dict[str, tuple[NovelStatus, str]] = {}
        for path, status in _LISTS:
            soup = self.get_soup(f"{self.home_url}{path}")
            for href, text in self._series_links(soup):
                if href not in found and self._has_in_site_chapters(href):
                    found[href] = (status, text)
        if not found:
            raise LNException("No novels found on the completed/ongoing lists")
        _catalog_cache[self.home_url] = (time.monotonic(), found)
        return found

    # -- search / browse ----------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        return [
            SearchResult(title=title, url=url, info=status.value)
            for url, (status, title) in self._novel_map().items()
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
        novel_url = self.novel_url.split("?")[0]
        status, listed_title = self._novel_map().get(
            novel_url, (NovelStatus.unknown, "")
        )
        self.status = status

        soup = self.get_soup(novel_url)
        title_el = soup.select_one("h1.entry-title, h1")
        title = (title_el.get_text(" ", strip=True) if title_el else "") or listed_title
        self.novel_title = _TOC_SUFFIX_RE.sub("", title).strip()
        if not self.novel_title:
            raise LNException(f"No title on {novel_url}")

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])

        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"No novel content on {novel_url}")

        m = re.search(r"Author\s*[:：]\s*([^\n|]+)", content.get_text("\n", strip=True))
        if m:
            self.novel_author = m.group(1).strip()

        # Blurb: paragraphs above the "Status :" line (the chapter links come after it).
        blurb: list[Any] = []
        for p in content.find_all("p"):
            text = p.get_text(" ", strip=True)
            if re.match(r"Status\s*[:：]", text) or p.find("a", href=True):
                break
            if text:
                blurb.append(text)
        self.novel_synopsis = "\n".join(blurb)

        has_main = any(
            _MAIN_STORY_RE.fullmatch(p.get_text(" ", strip=True))
            for p in content.find_all("p")
        )
        in_main = not has_main
        seen = set()
        skipped = 0
        for el in content.find_all(["p", "a"]):
            if el.name == "p":
                if _MAIN_STORY_RE.fullmatch(el.get_text(" ", strip=True)):
                    in_main = True
                continue
            if not el.get("href"):
                continue
            href = str(el["href"]).split("?")[0]
            text = el.get_text(" ", strip=True)
            if not text or href in seen or href == novel_url:
                continue
            if not href.startswith(self.home_url) or not _DATED_RE.search(href):
                continue
            seen.add(href)
            if not in_main:
                continue
            slug = href.rstrip("/").rsplit("/", 1)[-1]
            if _is_announcement_slug(slug):
                skipped += 1
                logger.debug(
                    "Skipped announcement/rules post %r on %s", slug, novel_url
                )
                continue
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=href, title=text)
            )

        if skipped:
            logger.info(
                "Skipped %d announcement/rules post(s) on %s", skipped, novel_url
            )
        if not self.chapters:
            # External-only posts (a bare link to an off-site reader) have no chapter list here.
            logger.warning(
                "No in-site chapters on %s (external or one-shot post); skipped",
                novel_url,
            )
        self.last_soup = None

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            # Paywalled: the core skips and counts LockedChapter instead of failing the job.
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
            if _NAV_LINE_RE.match(p.get_text(" ", strip=True)):
                p.extract()

        text = body.get_text(" ", strip=True)
        urls = _URL_RE.findall(text)
        prose = _URL_RE.sub("", text).strip(" :-–")
        if (
            urls
            and len(prose) < _OFFSITE_MAX_PROSE
            and not any(u.startswith(self.home_url) for u in urls)
        ):
            # Off-site only: the text lives elsewhere, so the chapter is skipped like a locked one.
            raise LockedChapter(f"Off-site chapter (link only): {chapter.url}")
        return self.cleaner.extract_contents(body)
