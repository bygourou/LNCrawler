"""awanderingpotato.com (A Wandering Potato) - English translations of Chinese web novels.

Not a WordPress category site: categories are genres, so ``WPCategoryTemplate``
does not fit. Novels are listed on the genre pages linked from the site menu (discovered
from the home page, kept when grouped under status headings). Each novel page lists its
chapters as dated WordPress posts (``/YYYY/MM/DD/slug/``); bodies are read from
those post pages. Novels hosted elsewhere (external links) are not listed.

No lock: the REST API reports ``content.protected`` false for all 5422 posts.
No MTL markers on the site (no "machine translation" claim; human-style English).
"""

import logging
import re
from collections import Counter
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_HEADINGS = {"ongoing", "completed", "on hold", "teaser", "dropped"}
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "on hold": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}
_LABEL_RE = re.compile(
    r"^(title|author|作者|translator|status|chapters?|synopsis)\s*[:：]", re.IGNORECASE
)
_NAV_RE = re.compile(r"\bTOC\b|Novelupdates|^CH\d", re.IGNORECASE)
# Chapter slug: <prefix>-ch-<n>, <prefix>-ch-<n>-<part> or <prefix>-<n>-<part> (part 1 of 82 = 82.1).
# Safety cap on REST search pages (100 posts each) per novel; hitting it is logged.
_REST_MAX_PAGES = 50
_CH_RE = re.compile(r"^(.+?)-(?:ch(?:apter)?-?)?(\d+)(?:-(\d+))?$", re.IGNORECASE)


def _text(tag: Tag | None) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag is not None else ""


def _chapter_key(slug: str) -> Any:
    """(chapter, part) of a chapter slug, None when the slug has no chapter number."""
    m = _CH_RE.match(slug)
    return (int(m.group(2)), int(m.group(3) or 0)) if m else None


def _date(url: str) -> str:
    """Publish date (YYYY/MM/DD) from the post URL: the tie-breaker for chapter order."""
    return "/".join(url.split("/")[3:6])


class AwanderingPotatoCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://awanderingpotato.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    @property
    def api(self) -> str:
        return f"{self.home_url}wp-json/wp/v2/"

    def _post_re(self) -> re.Pattern[str]:
        return re.compile(r"^https://awanderingpotato\.com/\d{4}/\d{2}/\d{2}/[^/]+/$")

    def _genre_pages(self) -> list[tuple[Any, ...]]:
        """(url, label) of the site-menu pages: one-segment paths linked from the nav."""
        out: list[tuple[Any, ...]] = []
        for a in self.get_soup(self.home_url).select("nav a[href], header a[href]"):
            url = str(a["href"]).split("#")[0].split("?")[0]
            if not url.startswith(self.home_url):
                continue
            path = url[len(self.home_url) :].strip("/")
            label = _text(a)
            if (
                path
                and "/" not in path
                and label
                and url.rstrip("/") + "/" not in [u for u, _ in out]
            ):
                out.append((url.rstrip("/") + "/", label))
        return out

    def _catalog(self) -> list[dict[str, Any]]:
        if getattr(self, "_novels", None) is None:
            seen: dict[str, dict[str, Any]] = {}
            for genre, label in self._genre_pages():
                ec = self.get_soup(genre).select_one(".entry-content")
                if ec is None:
                    continue
                # A genre list is grouped under status headings; other menu pages
                # (novel pages, policy pages) have none and are not catalogue pages.
                if not any(_text(p).lower() in _HEADINGS for p in ec.find_all("p")):
                    continue
                status = ""
                for p in ec.find_all("p"):
                    text = _text(p)
                    if text.lower() in _HEADINGS:
                        status = text
                        continue
                    if re.match(r"^(Chapter|Arc)\b", text) or "|" in text:
                        continue  # chapter rows of a novel page, not catalog entries
                    for a in p.select("a[href]"):
                        url = str(a["href"]).split("#")[0]
                        if (
                            url.startswith(self.home_url)
                            and url not in seen
                            and _text(a)
                        ):
                            seen[url] = {
                                "url": url,
                                "title": _text(a),
                                "status": status,
                                "genre": label,
                            }
            if not seen:
                raise LNException("No novel lists found in the site menu")
            self._novels = list(seen.values())
        return self._novels

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=n["title"], url=n["url"], info=n["status"] or n["genre"]
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        return [self._result(n) for n in self._catalog() if q in n["title"].lower()][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._catalog()[offset : offset + limit]]

    def read_novel_info(self) -> None:
        try:
            soup = self.get_soup(self.novel_url)
        except Exception as e:
            # The genre pages still list some novels whose page was removed (404).
            if getattr(getattr(e, "response", None), "status_code", None) == 404:
                raise LNException(
                    f"Novel page not found (HTTP 404), the catalogue entry is stale: {self.novel_url}"
                ) from e
            raise
        ec = soup.select_one(".entry-content")
        if ec is None:
            raise LNException(f"No novel content at {self.novel_url}")
        listed = next((n for n in self._catalog() if n["url"] == self.novel_url), {})
        self.novel_title = _text(soup.select_one("h1")) or listed.get("title", "")
        self.novel_tags = [listed["genre"]] if listed.get("genre") else []
        status = listed.get("status", "").lower()
        self.status = _STATUS.get(status, NovelStatus.unknown)

        img = next(
            (
                i
                for i in ec.select("img")
                if not re.search(r"kofi|button", str(i.get("src") or ""))
            ),
            None,
        )
        if img is not None:
            self.novel_cover = self.image_url(img)

        synopsis: list[str] = []
        for p in ec.find_all("p"):
            t = _text(p)
            if p.select_one("a[href]") or re.match(r"^(TOC|CH\d)", t):
                break
            m = re.match(r"^(author|作者)\s*[:：]\s*(.+)$", t, re.IGNORECASE)
            if m:
                self.novel_author = m.group(2).strip()
                continue
            m = re.match(r"^status\s*[:：]\s*(\w+)", t, re.IGNORECASE)
            if m and m.group(1).lower() in _STATUS:
                self.status = _STATUS[m.group(1).lower()]
                continue
            if _LABEL_RE.match(t) or len(t) <= 2:
                continue
            synopsis.append(t)
        self.novel_synopsis = "\n".join(synopsis)

        # The novel page only lists some chapters (often 4 of 56), so the REST
        # posts that share the chapter slug prefix are added as well.
        found: dict[str, tuple[Any, ...]] = {}
        post_re = self._post_re()
        prefixes: Counter[Any] = Counter()
        for a in ec.select("a[href]"):
            url = str(a["href"]).split("#")[0]
            if not post_re.match(url) or url == self.novel_url:
                continue
            slug = url.rstrip("/").split("/")[-1]
            m = _CH_RE.match(slug)
            if m:
                prefixes[m.group(1)] += 1
            found.setdefault(url, (_text(a) or slug, _chapter_key(slug)))
        if prefixes:
            for url, title in self._rest_chapters(
                prefixes.most_common(1)[0][0]
            ).items():
                found.setdefault(
                    url, (title, _chapter_key(url.rstrip("/").split("/")[-1]))
                )
        # Numbered chapters by (chapter, part); unnumbered posts last, by publish date.
        ordered = sorted(
            found.items(),
            key=lambda kv: (kv[1][1] is None, kv[1][1] or (0, 0), _date(kv[0])),
        )
        for url, (title, _) in ordered:
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=title, url=url, volume=1)
            )
        self.volumes = [Volume(id=1)]

    def _rest_chapters(self, prefix: str) -> dict[str, str]:
        out: dict[str, str] = {}
        term = quote_plus(prefix.replace("-", " "))
        for page in range(1, _REST_MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}posts?search={term}&per_page=100&page={page}&_fields=link,title"
            )
            if not isinstance(data, list) or not data:
                break
            for p in data:
                slug = p["link"].rstrip("/").split("/")[-1]
                m = _CH_RE.match(slug)
                if m and m.group(1) == prefix:
                    out[p["link"]] = unescape(p["title"]["rendered"]).strip()
            # A search page can hold only other novels' posts while later pages
            # still hold this one's, so paging stops only at the last page.
            if len(data) < 100:
                break
        else:
            logger.warning("Stopped at %d REST pages for %r", _REST_MAX_PAGES, prefix)
        return out

    def download_chapter_body(self, chapter: Chapter) -> str:
        ec = self.get_soup(chapter.url).select_one(".entry-content")
        if ec is None:
            raise LNException(f"No content at {chapter.url}")
        for el in ec.select("script, style, .code-block"):
            el.decompose()
        for p in ec.find_all("p"):
            t = _text(p)
            if (len(t) < 120 and _NAV_RE.search(t)) or p.select_one("img[src*=kofi]"):
                p.decompose()
        return self.cleaner.extract_contents(ec)
