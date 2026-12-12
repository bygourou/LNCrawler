"""exploreandtry.blogspot.com (Explore and Try): English translations of Chinese novels, Blogger.

The blog has no labels. Novels are listed on the translation index page
(``/p/novel-translation.html``): each novel has a static page ``/p/<slug>.html``
with the metadata (``Author:``, optional ``Name:``/``Raw Status:``), a synopsis
before the chapter list, and links to its chapter posts (dated
``/YYYY/MM/<slug>.html`` posts). A novel page with no chapter links is not a
novel here (an about page, a notice, an empty entry) and is not listed.

Chapters are the novel page's chapter links, ordered by the chapter number in
their slug (``-<n>.html``) when every link has one, else in page order. A novel
page that links only its first chapter gets the rest by following each
chapter's "Next" link. Bodies are full text; site chrome (dark-mode toggle,
previous/next and table-of-contents links, patron and feed footers) is dropped.
"""

import logging
import re
from typing import ClassVar, cast
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_HOST_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?exploreandtry\.blogspot\.(?:com|ie)", re.IGNORECASE
)
_INDEX_PATH = "p/novel-translation.html"
# A novel's static page under /p/ (the index itself is excluded).
_NOVEL_PAGE_RE = re.compile(r"^/p/([^/]+)\.html$")
assert _NOVEL_PAGE_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
assert _NOVEL_PAGE_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
# Dated chapter posts: /YYYY/MM/<slug>.html
_CHAPTER_RE = re.compile(r"^/\d{4}/\d{2}/([^/]+)\.html$")
_NUM_RE = re.compile(r"-(\d+)$")
assert _NUM_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
assert _NUM_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
_MAX_CHAPTERS = 2000
_FEED_MAX_PAGES = 20
_SYNOPSIS_MAX_LEN = 4000
# Site chrome, dropped only when the paragraph is short (prose is never removed).
_FOOTER_RE = re.compile(
    r"dark mode|previous chapter|next chapter|table of content|^\s*(previous|next|synopsis)\s*$"
    r"|become a patron|feed maggie|^links:?$|patreon|support (me|us)|buy me a coffee|quiz"
    r"|^[\s\-–—=*_~|.•]*$",
    re.IGNORECASE,
)
_FOOTER_MAX_LEN = 160
# The first chapter-list line of a novel page: ends the synopsis.
_CHAPTER_LINE_RE = re.compile(
    r"^(chapter\s*\d+|ch\.?\s*\d+|read here!?)\b", re.IGNORECASE
)
_FIELD_RE = re.compile(
    r"^(Name|Author|Raw Status|Status|Label|Translator|Genre|Tags?)\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}


def _norm(url: str, base: str) -> str | None:
    """Absolute https URL on the blog's host (either .com or .ie), no fragment."""
    absu = urljoin(base, url or "")
    if not _HOST_RE.match(absu):
        return None
    p = urlparse(absu)
    return f"https://exploreandtry.blogspot.com{p.path}"


def _chapter_path(url: str) -> str | None:
    m = _CHAPTER_RE.match(urlparse(url).path)
    return m.group(1) if m else None


class ExploreAndTryCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://exploreandtry.blogspot.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._novels: list[tuple[str, str]] | None = None  # (title, url)

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[tuple[str, str]]:
        """Novels from the index: (title, page url). A novel page is kept only if
        it links to at least one chapter post."""
        if self._novels is not None:
            return self._novels
        index = self.get_soup(f"{self.home_url}{_INDEX_PATH}")
        body = index.select_one("div.post-body") or index
        seen = set()
        candidates: list[str] = []
        for a in body.select("a[href]"):
            url = _norm(str(a["href"]), self.home_url)
            if not url or url in seen:
                continue
            if not _NOVEL_PAGE_RE.match(urlparse(url).path):
                continue
            seen.add(url)
            candidates.append(url)
        novels: list[tuple[str, str]] = []
        for url in candidates:
            try:
                soup = self.get_soup(url)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Skipped %s: %s", url, e)
                continue
            if not self._chapter_links(soup, url):
                continue
            novels.append((self._page_title(soup, url), url))
        self._novels = novels
        return novels

    def _page_title(self, soup: BeautifulSoup, url: str) -> str:
        """Title from the page heading (post title), else the slug."""
        h = soup.select_one("h3.post-title, h1.post-title, h2.post-title, .post-title")
        if h:
            t = re.sub(r"\s+", " ", h.get_text(" ", strip=True)).strip()
            if t:
                return t
        slug = cast("re.Match[str]", _NOVEL_PAGE_RE.match(urlparse(url).path)).group(1)
        return slug.replace("-", " ").title()

    def _chapter_links(
        self, soup: BeautifulSoup, page_url: str
    ) -> list[tuple[str, str]]:
        """(title, url) of the chapter posts linked from a novel page, ordered by
        the chapter number in the slug when every link has one, else page order."""
        body = soup.select_one("div.post-body") or soup
        links: list[tuple[str, str]] = []
        seen = set()
        for a in body.select("a[href]"):
            url = _norm(str(a["href"]), page_url)
            if not url or url in seen or _chapter_path(url) is None:
                continue
            seen.add(url)
            title = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
            links.append((title, url))
        nums = [_NUM_RE.search(str(_chapter_path(u) or "")) for _, u in links]
        if links and all(nums):
            links.sort(
                key=str(
                    lambda x: (
                        int(
                            cast(
                                "re.Match[str]", _NUM_RE.search(_chapter_path(x[1]))
                            ).group(1)
                        )
                        or ""
                    )
                )
            )
        return links[:_MAX_CHAPTERS]

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        words = query.lower().split()
        results: list[SearchResult] = []
        for title, url in self._catalog():
            if all(w in title.lower() for w in words):
                results.append(SearchResult(title=title, url=url))
        return results[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        items = self._catalog()[offset : offset + limit]
        return [SearchResult(title=t, url=u) for t, u in items]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        self.novel_title = self._page_title(soup, self.novel_url)
        self._read_fields(soup)
        links = self._chapter_links(soup, self.novel_url)
        if not links:
            raise LNException(f"No chapter posts linked from {self.novel_url}")
        if len(links) == 1:
            links, broke = self._follow_next(links[0][1])
            if broke and links:
                links += self._feed_tail(links[-1][1])
        self.chapters = [
            Chapter(id=i, title=title or f"Chapter {i}", url=url, volume=1)
            for i, (title, url) in enumerate(links, 1)
        ]
        self.volumes = [Volume(id=1)]

    def _follow_next(self, first_url: str) -> list[tuple[str, str]]:
        """Chapter posts from ``first_url`` on, by their "Next" links."""
        out: list[tuple[str, str]] = []
        seen = set()
        url: str | None = first_url
        while url and url not in seen and len(out) < _MAX_CHAPTERS:
            seen.add(url)
            try:
                soup = self.get_soup(url)
            except Exception as e:
                # A "Next" link to an unpublished post ends the chain here.
                if not out:
                    raise
                logger.warning("Chapter chain stops at %s: %s", url, e)
                return out, True
            title_el = soup.select_one("h3.post-title, h1.post-title, .post-title")
            title = (
                re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip()
                if title_el
                else ""
            )
            out.append((title, url))
            nxt = None
            for a in (soup.select_one("div.post-body") or soup).select("a[href]"):
                if re.fullmatch(
                    r"\s*next\s*", a.get_text(" ", strip=True), re.IGNORECASE
                ):
                    cand = _norm(str(a["href"]), url)
                    if cand and _chapter_path(cand) is not None:
                        nxt = cand
                        break
            url = nxt
        return out, False

    def _feed_tail(self, last_url: str) -> list[tuple[str, str]]:
        """Posts after ``last_url`` that share its slug prefix (``whm-`` for
        ``whm-14``) and have a higher number, from the blog feed. Used when the
        "Next" chain breaks at an unpublished post."""
        m = re.match(r"^(.*-)(\d+)$", _chapter_path(last_url) or "")
        if not m:
            return []
        pat = re.compile(r"^" + re.escape(m.group(1)) + r"(\d+)$")
        last_no = int(m.group(2))
        found: dict[int, tuple[str, str]] = {}
        start = 1
        for _ in range(_FEED_MAX_PAGES):
            data = self.get_json(
                f"{self.home_url}feeds/posts/summary?alt=json&max-results=150&start-index={start}"
            )
            entries = (data.get("feed", {}) or {}).get("entry") or []
            for e in entries:
                href = next(
                    (
                        x["href"]
                        for x in e.get("link", [])
                        if x.get("rel") == "alternate"
                    ),
                    "",
                )
                url = _norm(href, self.home_url) if href else None
                mm = pat.match(_chapter_path(url) or "") if url else None
                if mm and int(mm.group(1)) > last_no:
                    title = re.sub(
                        r"\s+", " ", e.get("title", {}).get("$t", "")
                    ).strip()
                    found[int(mm.group(1))] = (title, url)
            if not entries:
                break
            start += len(entries)
        if found:
            logger.info(
                "Chain broke at %s: %d later post(s) from the feed",
                last_url,
                len(found),
            )
        return [found[k] for k in sorted(found)]

    def _read_fields(self, soup: BeautifulSoup) -> None:
        """Author, alt title, status, tags, cover and synopsis from the novel page."""
        body = soup.select_one("div.post-body")
        if body is None:
            return
        for img in body.select("img"):
            src = img.get("src", "")
            if src and "88x31" not in src:
                self.novel_cover = str(src or "")
                break
        fields: dict[str, str] = {}
        synopsis: list[str] = []
        for ln in [
            x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()
        ]:
            if _CHAPTER_LINE_RE.match(ln):
                break
            m = _FIELD_RE.match(ln)
            if m:
                fields.setdefault(m.group(1).lower(), m.group(2).strip())
                continue
            if not _FOOTER_RE.search(ln) and len(ln) <= 2000:
                synopsis.append(ln)
        author = fields.get("author", "")
        if author:
            self.novel_author = author
        name = fields.get("name", "")
        if name and name != self.novel_title:
            self.alternative_titles = [name]
        raw = fields.get("raw status") or fields.get("status") or ""
        word = re.split(r"[\s(]+", raw.lower().strip(), maxsplit=1)[0] if raw else ""
        self.status = _STATUS.get(word, NovelStatus.unknown)
        tags = fields.get("tags") or fields.get("tag") or fields.get("genre") or ""
        if tags:
            self.novel_tags = [t.strip() for t in re.split(r"[,/]", tags) if t.strip()]
        self.novel_synopsis = "\n".join(synopsis)[:_SYNOPSIS_MAX_LEN].strip() or None

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.post-body")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in list(body.find_all(["p", "div", "span", "a"])):
            if not isinstance(el, Tag):
                continue
            text = el.get_text(" ", strip=True)
            if (
                len(text) <= _FOOTER_MAX_LEN
                and _FOOTER_RE.search(text)
                and (el.name != "div" or not el.find(["p", "div"]))
            ):
                el.decompose()
        return self.cleaner.extract_contents(body)
