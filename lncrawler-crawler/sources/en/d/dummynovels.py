"""dummynovels.com (Dummy Novels) — human English translations of Chinese web novels.

WordPress site (GeneratePress child theme, Elementor). Each novel has a page at
``/novel/<slug>/`` with the synopsis, author, translator and a table of contents.
Chapters are separate pages at ``/novel/<slug>/chapter-N/`` (or other slugs
inside the novel path). The chapter text is in the theme post-content widget.

The site has no JSON API for novels, so the catalog comes from the public
``/novels/`` listing pages and is cached on disk (``warm_catalog``); search and
browse read the cache only.

Chapters without readable text (paywalled or locked placeholders) are skipped
and counted.
"""

import logging
import random
import re
import time
from datetime import timedelta
from html import unescape
from typing import Any, ClassVar
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_NOVEL_RE = re.compile(r"^https://dummynovels\.com/novel/([^/]+)/?$")
_CHAPTER_RE = re.compile(r"^https://dummynovels\.com/novel/([^/]+)/([^/?#]+)/?$")
_LOCK_RE = re.compile(r"\b(locked|patreon only|early access)\b", re.IGNORECASE)
# On this site pages 2+ of the listing repeat the novels of page 1, so the walk
# stops at the first page that adds no new novel. The param is an Elementor widget id.
_LISTING_PAGES = 6
_LISTING_PARAM = "e-page-41293e8"
_CATALOG_KEY = "dummynovels_novels"
_CREDIT_RE = re.compile(
    r"^\s*(editor|translator|proofreader|proof-?read|cleaner|typesetter)s?\s*:",
    re.IGNORECASE,
)
_PROMO_RE = re.compile(
    r"ko-?fi|discord|patreon|reuploading|buying chapters|shubl|\bps\.|notifications every time"
    r"|react to the|has been stolen|anywhere except on|try these out|read next",
    re.IGNORECASE,
)
# Short watermark lines only, so a long translator's note that mentions VIP chapters is kept.
_SHORT_PROMO_RE = re.compile(
    r"currently translating|found at https?://|vip chapters|support (the )?author|author-?sama|jjwxc\.net|\btl by\b|you can try out",
    re.IGNORECASE,
)
_STATUS_RE = re.compile(r"\b(Completed|Ongoing|Hiatus)\b")
_EMPTY_FIELD = {"none", "-", "–", "—", "n/a"}
_BUTTON_TEXT = {"start reading", "read", "read now", "read more"}


def _is_promo(text: str) -> bool:
    if _PROMO_RE.search(text):
        return True
    return len(text) < 200 and bool(_SHORT_PROMO_RE.search(text))


def _is_other_novel_links(p: Any, slug: str) -> bool:
    # A paragraph made only of links to other novels on the site: a "related novels" list.
    links = p.find_all("a", href=True)
    if not links:
        return False
    text = p.get_text("", strip=True)
    if (
        not text
        or len(text) > 300
        or text != "".join(a.get_text("", strip=True) for a in links)
    ):
        return False
    return all(
        (m := _NOVEL_RE.match(a["href"].split("#")[0].split("?")[0]))
        and m.group(1) != slug
        for a in links
    )


class DummyNovelsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://dummynovels.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        """Union of the novel listing pages, keeping the first real title seen per slug."""
        found: dict[str, Any] = {}
        for page in range(1, _LISTING_PAGES + 1):
            if page > 1:
                time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            soup = self.get_soup(f"{self.home_url}novels/?{_LISTING_PARAM}={page}")
            new = 0
            for a in soup.select("a[href]"):
                href = self.absolute_url(a["href"]).split("#")[0].split("?")[0]
                m = _NOVEL_RE.match(href)
                if not m:
                    continue
                slug = m.group(1)
                if slug not in found:
                    found[slug] = {"url": href.rstrip("/") + "/", "title": ""}
                    new += 1
                # A card has an image link (empty text) and a "Read »" button before the title link.
                text = a.get_text(" ", strip=True)
                if (
                    not found[slug]["title"]
                    and text
                    and text.strip(" »").lower() not in _BUTTON_TEXT
                ):
                    found[slug]["title"] = text
            if new == 0:
                logger.info(
                    "Listing page %d added no new novels; stopping the walk", page
                )
                break
        catalog = [
            {"title": rec["title"] or slug.replace("-", " ").title(), "url": rec["url"]}
            for slug, rec in found.items()
        ]
        if not catalog:
            raise LNException("No novels found on the listing pages")
        return catalog

    def _catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            _CATALOG_KEY,
            self._build_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def warm_catalog(self) -> int:
        return len(self._catalog(build=True))

    # -- search / browse ----------------------------------------------- #

    @staticmethod
    def _record(rec: dict[str, Any]) -> SearchResult:
        return SearchResult(title=rec["title"], url=rec["url"], info="")

    def search_novel(self, query: str) -> list[SearchResult]:
        # The site search is limited; filter the cached catalog by title words.
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        return [
            self._record(r)
            for r in self._catalog()
            if all(w in r["title"].lower() for w in words)
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._record(r) for r in self._catalog()[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    @staticmethod
    def _field(text: str, label: str) -> str:
        # The lookbehind keeps "Co-Author:" from matching "Author:".
        m = re.search(rf"(?<![\w-]){label}\s*:\s*([^|\n]+)", text)
        value = m.group(1).strip() if m else ""
        return "" if value.lower() in _EMPTY_FIELD else value

    @staticmethod
    def _synopsis(lines: list[str]) -> str:
        # The synopsis heading appears twice; the text follows the last one.
        starts = [i for i, l in enumerate(lines) if re.fullmatch(r"\W*Synopsis\W*", l)]
        if not starts:
            return ""
        out: list[Any] = []
        for line in lines[starts[-1] + 1 :]:
            if re.match(
                r"\W*(Table of Contents|Translators?\s*:|Editors?\s*:|Proofreaders?\s*:)",
                line,
            ):
                break
            out.append(line)
        return "\n".join(out).strip()

    @staticmethod
    def _info_status(soup: BeautifulSoup) -> NovelStatus | None:
        # The info line reads "Chapters: N Translator: ... Editors: ... <Status> Schedule: ..."
        # across widgets, so the window after "Chapters:" is searched, up to "Schedule".
        full = soup.get_text(" ", strip=True)
        m = re.search(r"\bChapters\s*:(.{0,150})", full)
        if not m:
            return None
        s = _STATUS_RE.search(re.split(r"Schedule|Synopsis", m.group(1))[0])
        return NovelStatus(s.group(1)) if s else None

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        for t in soup(["script", "style"]):
            t.decompose()

        h1 = soup.select_one("h1")
        if h1:
            self.novel_title = unescape(h1.get_text(" ", strip=True))

        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")

        lines = [
            l.strip() for l in soup.get_text("\n", strip=True).split("\n") if l.strip()
        ]
        text = " | ".join(lines)

        author = self._field(text, "Author")
        if author:
            self.novel_author = author
        translator = self._field(text, "Translator")
        if translator:
            self.translators = [translator]
        editors = self._field(text, "Editors")
        if editors:
            self.editors = [e.strip() for e in editors.split(",") if e.strip()]

        # Status comes from the info line only, so a word in the synopsis cannot change it.
        status = self._info_status(soup)
        if status is not None:
            self.status = status

        self.novel_synopsis = self._synopsis(lines)

        slug = urlparse(self.novel_url).path.rstrip("/").split("/")[-1]
        seen = set()
        for a in soup.select("a[href]"):
            href = self.absolute_url(a["href"]).split("#")[0]
            m = _CHAPTER_RE.match(href)
            if not m or m.group(1) != slug or "replytocom" in href:
                continue
            if href in seen or m.group(2) in {"comments", "feed"}:
                continue
            seen.add(href)
            # The first link is the "Start Reading" button, so titles come from the slug then.
            text = re.sub(r"\s*\(NEW\)\s*$", "", a.get_text(" ", strip=True))
            if not text or text.lower() in _BUTTON_TEXT:
                text = m.group(2).replace("-", " ").title()
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=href, title=text)
            )

        if not self.chapters:
            logger.warning("No chapters found for %s", self.novel_url)

    @staticmethod
    def _story_widgets(soup: BeautifulSoup) -> list[Any]:
        # The chapter text is in the theme post-content widget; comments and the short
        # nav/credit widgets around it are not story text.
        widgets = [
            w
            for w in soup.select(".elementor-widget-container")
            if (
                (str(w.parent.get("data-widget_type") or ""))
                if isinstance(w.parent, Tag)
                else ""
            ).startswith("theme-post-content")
        ]
        if widgets:
            return widgets
        # Fallback: the non-comment text widget with the most paragraph text.
        best, best_len = None, 0
        for w in soup.select(".elementor-widget-container"):
            if (
                (str(w.parent.get("data-widget_type") or ""))
                if isinstance(w.parent, Tag)
                else ""
            ).startswith("post-comments"):
                continue
            n = sum(len(p.get_text(strip=True)) for p in w.find_all("p"))
            if n > best_len:
                best, best_len = w, n
        return [best] if best is not None else []

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        paragraphs = [p for w in self._story_widgets(soup) for p in w.find_all("p")]
        body_text = " ".join(p.get_text(" ", strip=True) for p in paragraphs)
        if not body_text:
            return ""
        if len(body_text) < 200 and _LOCK_RE.search(body_text):
            # Locked placeholder: returned empty so the caller skips it.
            logger.info("Locked chapter skipped: %s", chapter.url)
            return ""

        # Promo and theft notices appear at the head, middle and end of the text, in
        # paragraphs of up to ~600 characters: drop any paragraph that matches.
        slug_m = _CHAPTER_RE.match(chapter.url)
        slug = slug_m.group(1) if slug_m else ""
        kept = [
            p
            for p in paragraphs
            if not _is_promo(p.get_text(" ", strip=True))
            and not _is_other_novel_links(p, slug)
        ]

        # Credit lines open the chapter.
        start = 0
        while (
            start < len(kept)
            and len(kept[start].get_text(strip=True)) < 120
            and _CREDIT_RE.match(kept[start].get_text(" ", strip=True))
        ):
            start += 1

        wrap = soup.new_tag("div")
        for p in kept[start:]:
            wrap.append(p.extract())
        return self.cleaner.extract_contents(wrap)
