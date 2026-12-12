"""HangulPlanet (hangulplanet.com) — human English translations of Korean web novels.

Next.js App Router site. Novel and chapter pages carry no ``__NEXT_DATA__`` and
no ``/_next/data/<buildId>/`` route is used, so the source reads the rendered
HTML:

- novel metadata from the JSON-LD ``Book`` block (title, author, cover, genres,
  keywords, alternate names, status); synopsis from the "Synopsis" section;
- chapter list from the ``a.rounded-2xl`` rows, paged with ``?cpage=N``
  (about 50 per page, newest first);
- chapter body from ``div.reader-prose`` inside ``article[data-reader-article]``.

Catalog: ``/browse`` lists every novel on a single page (``page=2`` is empty),
and ``/browse?q=`` filters it server-side, so it serves as the site search.

Premium / early-access chapters (the "Premium chapters" accordion) are not
listed for logged-out readers. They are skipped and their count is logged.
"""

import json
import logging
import re
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_NOVEL_PATH_RE = re.compile(r"^/novel/([a-z0-9-]+)/?$")
_CPAGE_RE = re.compile(r"[?&]cpage=(\d+)")
_PREMIUM_RE = re.compile(r"Premium chapters\s*\(\s*(\d+)\s*\)", re.IGNORECASE)
_SYNOPSIS_LABEL_RE = re.compile(r"^\s*Synopsis\s*$", re.IGNORECASE)
# Aggregator promo paragraphs appended to every chapter (link to a Discord/Patreon/Ko-fi invite).
_PROMO_HREF_RE = re.compile(r"discord\.(gg|com)|patreon\.com|ko-fi\.com", re.IGNORECASE)
# Decorative divider paragraphs with no letters or digits (e.g. "⚬──────✧──────⚬").
_DIVIDER_RE = re.compile(r"[\s⚬─━═✧✦★☆※*~\-_=·•◆◇◈]*")
_MAX_CHAPTER_PAGES = 30

_STATUSES = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "finished": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.hiatus,
}


def _names(value: Any) -> list[str]:
    """Names from a JSON-LD value: a string, a Person/Organization dict, or a list of either."""
    if not value:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict):
        return _names(value.get("name"))
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(_names(item))
        return out
    return []


def _split_keywords(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [k.strip() for k in str(value or "").split(",") if k.strip()]


class HangulPlanetCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://hangulplanet.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _json_ld_book(self, soup: BeautifulSoup) -> dict[str, Any]:
        for tag in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(tag.get_text() or "")
            except ValueError, TypeError:
                continue
            for item in data if isinstance(data, list) else [data]:
                if isinstance(item, dict) and item.get("@type") == "Book":
                    return item
        return {}

    def _browse_cards(self, query: str = "") -> list[SearchResult]:
        url = f"{self.home_url}browse"
        if query:
            url += "?q=" + quote_plus(query)
        soup = self.get_soup(url)

        results: list[SearchResult] = []
        seen = set()
        for a in soup.select('a[href^="/novel/"]'):
            match = _NOVEL_PATH_RE.match(
                str(a.get("href") or "").split("?")[0].split("#")[0]
            )
            if not match or match.group(1) in seen:
                continue
            title_tag = a.select_one("h2")
            title = " ".join(title_tag.get_text().split()) if title_tag else ""
            if not title:
                continue
            seen.add(match.group(1))
            rating = a.select_one("p")
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(str(a["href"]).split("?")[0]),
                    info=" ".join(rating.get_text().split()) if rating else None,
                    cover=self.image_url(a.select_one("img")),
                )
            )
        return results

    def _chapter_rows(
        self, soup: BeautifulSoup, slug: str
    ) -> list[tuple[int, str, str]]:
        """(number, url, title) for each chapter link of this novel on the page."""
        rows: list[Any] = []
        pattern = re.compile(rf"^/novel/{re.escape(slug)}/chapter-(\d+)/?$")
        for a in soup.select('a[href*="/chapter-"]'):
            href = str(a.get("href") or "").split("?")[0].split("#")[0]
            match = pattern.match(href)
            if not match:
                continue
            title_tag = a.select_one("span.line-clamp-1")
            title = " ".join(title_tag.get_text().split()) if title_tag else ""
            rows.append((int(match.group(1)), self.absolute_url(href), title))
        return rows

    def _premium_count(self, soup: BeautifulSoup) -> int:
        match = _PREMIUM_RE.search(soup.get_text())
        return int(match.group(1)) if match else 0

    def _chapter_page_count(self, soup: BeautifulSoup) -> int:
        pages = [1]
        for a in soup.select('a[href*="cpage="]'):
            match = _CPAGE_RE.search(str(a.get("href") or ""))
            if match:
                pages.append(int(match.group(1)))
        return min(max(pages), _MAX_CHAPTER_PAGES)

    def _synopsis(self, soup: BeautifulSoup) -> str:
        label = soup.find(string=_SYNOPSIS_LABEL_RE)
        if label is None:
            return ""
        node = label.find_parent()
        for _ in range(4):
            if node is None:
                break
            paras = [" ".join(p.get_text().split()) for p in node.find_all("p")]
            paras = [p for p in paras if p]
            if paras:
                return "\n".join(paras)
            node = node.find_parent()
        return ""

    # -- contract ------------------------------------------------------ #

    def search_novel(self, query: str) -> list[SearchResult]:
        """Site search (``/browse?q=``), first page only, as the site returns it."""
        return self._browse_cards(query)

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        """The whole catalog is one page; slice it."""
        return self._browse_cards()[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        book = self._json_ld_book(soup)
        if not book:
            raise LNException("Novel metadata (JSON-LD Book) not found")

        base = self.novel_url.split("?")[0].split("#")[0].rstrip("/")
        slug = base.rsplit("/novel/", 1)[-1]
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise LNException(f"Unexpected novel URL: {self.novel_url}")

        self.novel_title = str(book.get("name") or "").strip()
        if not self.novel_title:
            h1 = soup.select_one("h1")
            self.novel_title = " ".join(h1.get_text().split()) if h1 else ""

        self.novel_author = ", ".join(dict.fromkeys(_names(book.get("author"))))

        cover = book.get("image")
        if isinstance(cover, list):
            cover = cover[0] if cover else None
        if isinstance(cover, dict):
            cover = cover.get("url")
        if cover:
            self.novel_cover = self.absolute_url(str(cover))
        else:
            meta = soup.select_one('meta[property="og:image"]')
            self.novel_cover = (
                self.absolute_url(meta["content"])
                if meta and meta.get("content")
                else None
            )

        self.novel_synopsis = self._synopsis(soup)

        tags = _names(book.get("genre")) + _split_keywords(book.get("keywords"))
        self.novel_tags = list(dict.fromkeys(t for t in tags if t))

        alt = [
            a
            for a in _split_keywords(book.get("alternateName"))
            if a != self.novel_title
        ]
        self.alternative_titles = list(dict.fromkeys(alt))

        status = str(book.get("creativeWorkStatus") or "").strip().lower()
        self.status = _STATUSES.get(status, NovelStatus.unknown)

        # Chapter list: free chapters, newest first, paged with ?cpage=N.
        found: dict[int, tuple[str, str]] = {}
        pages = self._chapter_page_count(soup)
        for page in range(1, pages + 1):
            page_soup = (
                soup
                if page == 1
                else self.get_soup(f"{self.novel_url.split('?')[0]}?cpage={page}")
            )
            added = 0
            for number, url, title in self._chapter_rows(page_soup, slug):
                if number not in found:
                    found[number] = (url, title)
                    added += 1
                elif not found[number][1] and title:
                    found[number] = (found[number][0], title)
            if added == 0:
                break

        premium = self._premium_count(soup)
        total = len(found) + premium
        if premium:
            logger.info(
                "%s: skipped %d premium/early-access chapter(s) (locked for logged-out readers)",
                self.novel_title,
                premium,
            )
        if total and premium * 2 > total:
            logger.warning(
                "%s: more than half of the chapters are locked (%d of %d)",
                self.novel_title,
                premium,
                total,
            )

        self.chapters = [
            Chapter(id=index, url=found[number][0], title=found[number][1])
            for index, number in enumerate(sorted(found), start=1)
        ]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(
            "article[data-reader-article] div.reader-prose"
        ) or soup.select_one("div.reader-prose")
        if body is None:
            raise LNException(f"Chapter body not found: {chapter.url}")
        for para in body.find_all("p"):
            text = " ".join(para.get_text().split())
            if para.find("a", href=_PROMO_HREF_RE) or _DIVIDER_RE.fullmatch(text):
                para.decompose()
        return self.cleaner.extract_contents(body)
