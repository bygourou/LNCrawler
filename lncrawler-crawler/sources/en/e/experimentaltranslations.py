"""https://experimentaltranslations.com/ — experimentaltranslations.com (Experimental Translations), human English translations of light and web novels

WordPress.com-hosted blog, no REST API (wp-json 404) and no public search.
Each novel has a landing page (a table-of-contents post) whose entry content
links every chapter post in reading order, with "Volume N" / "Part N:"
headings where the site groups chapters. The novel landing pages are linked
from the project index pages (ongoing, finished, one-shots; the home nav is
read for the section links), so the catalog is built from those pages and
cached on disk (``warm_catalog``); search and browse read the cache only.
Chapter bodies are the post's ``.entry-content`` with the previous/next links
and the share/like footer removed.

No paywall, password-protected post or login gate was seen on the sampled
pages; a password-protected post would raise instead of being silently
emptied.
"""

import logging
import random
import re
import time
from collections.abc import Generator
from datetime import timedelta
from html import unescape
from typing import Any, ClassVar
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

_CATALOG_KEY = "experimentaltranslations_novels"
_INDEX_PAGES = [
    "ongoing/",
    "finished/",
    "oneshots/",
]  # defaults; the home nav is read too
_INDEX_SLUG_RE = re.compile(
    r"^(ongoing|finished|oneshots?|one-?shots?|completed|hiatus)$", re.IGNORECASE
)
# A landing page with fewer chapter links is not a novel: short series (1-4
# chapters) are left out of the catalog on purpose.
_MIN_CHAPTERS = 5
_VOLUME_RE = re.compile(r"^(volume|vol\.?|part|book)\s*\d+\b", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^(author|by|written by)\s*:\s*(.+)$", re.IGNORECASE)
# Index-page links that are chapters, not novels: "Chapter 3", "Ch. 3", "Part 2",
# "Episode 4", "12: Title", and the bare prologue/interlude/epilogue. The number
# or word boundary keeps titles such as "Chosen One Reborn" or "86 Eighty Six".
_CHAPTER_LIKE_RE = re.compile(
    r"^\s*((chapter|ch\.?|episode|vol\.?|volume|part)\s*\d|\d+\s*[:.]"
    r"|(prologue|interlude|epilogue)\b)",
    re.IGNORECASE,
)
_CHAPTER_SLUG_RE = re.compile(
    r"ch(apter)?-?\d|episode|interlude|epilogue|prologue", re.IGNORECASE
)
_NAV_RE = re.compile(
    r"^((previous|next)( (chapter|episode|post))?"
    r"|(chapter|episode)\s*\d+\s*[⊥|]\s*(chapter|episode)\s*\d+)$",
    re.IGNORECASE,
)
_NOT_NOVEL_FIRST = {
    "category",
    "tag",
    "author",
    "page",
    "feed",
    "wp-content",
    "wp-json",
    "wp-login.php",
    "comments",
    "contact",
    "about",
    "cart",
    "shop",
    "share",
    "will-work-for-food",
}
_REMOVE_CSS = (
    "script, style, iframe, form, ins, .sharedaddy, #jp-post-flair, "
    ".jetpack-likes-widget-wrapper, .sd-sharing, .post-navigation, "
    ".wp-block-post-navigation-link, .wp-block-post-navigation, "
    ".comments-area, .post-password-form"
)


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(text).replace("\xa0", " ")).strip()


class ExperimentalTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://experimentaltranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _host(self) -> str:
        return urlparse(self.home_url).netloc.lower().removeprefix("www.")

    def _index_urls(self) -> list[str]:
        """Section pages: the defaults plus the section links in the home nav."""
        urls = [urljoin(self.home_url, p) for p in _INDEX_PAGES]
        soup = self.get_soup(self.home_url)  # a failure aborts the build
        time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
        for a in soup.select("a[href]"):
            url = self._internal(str(a.get("href") or ""), self.home_url)
            if (
                url
                and _INDEX_SLUG_RE.match(urlparse(url).path.strip("/"))
                and url not in urls
            ):
                urls.append(url)
        return urls

    def _internal(self, href: str | None, page_url: str) -> str | None:
        """Absolute URL of a same-site post link, or None."""
        if not href:
            return None
        url = urljoin(page_url, href.strip())
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return None
        if p.netloc.lower().removeprefix("www.") != self._host():
            return None
        if p.query or p.fragment:
            return None
        parts = [x for x in p.path.split("/") if x]
        if not parts or parts[0].lower() in _NOT_NOVEL_FIRST:
            return None
        return f"{p.scheme}://{p.netloc}/" + "/".join(parts) + "/"

    def _is_index(self, url: str) -> bool:
        path = urlparse(url).path.strip("/")
        return bool(_INDEX_SLUG_RE.match(path)) and "/" not in path

    def _content(self, soup: BeautifulSoup) -> Tag | None:
        return soup.select_one(".entry-content")

    def _walk_toc(self, root: Tag, page_url: str) -> Generator[Any]:
        """Yield ('volume', title) and ('chapter', url, text) in document order."""
        for node in root.descendants:
            if isinstance(node, NavigableString):
                if node.find_parent("a") is not None:
                    continue
                text = _clean_space(str(node))
                if text and len(text) < 90 and _VOLUME_RE.match(text):
                    yield ("volume", text)
            elif isinstance(node, Tag) and node.name == "a":
                url = self._internal(str(node.get("href") or ""), page_url)
                if url and not self._is_index(url):
                    yield ("chapter", url, _clean_space(node.get_text(" ")))

    def _landing_info(
        self, root: Tag, soup: BeautifulSoup, page_url: str
    ) -> tuple[Any, ...]:
        """Title, author, alternative titles, synopsis, cover of a landing page."""
        title = ""
        # The page title sits in <main>, above the post content.
        for h1 in soup.select("main h1") + root.find_all("h1"):
            title = _clean_space(h1.get_text(" "))
            if title:
                break
        if not title and soup.title:
            title = _clean_space(soup.title.get_text(" ")).split(" – ")[0]
        if not title:
            t = soup.select_one(".entry-title")
            title = _clean_space(t.get_text(" ")) if t else ""
        title = re.sub(r"\s*~+\s*$", "", title).strip()

        author = ""
        alt_titles: list[str] = []
        synopsis: list[str] = []
        cover = None
        for el in root.find_all(["p", "h1", "h2", "h3", "h4", "img"]):
            if el.name == "img":
                if (
                    cover is None
                    and "/wp-content/uploads/" in (el.get("src") or "")
                    and "gravatar" not in (el.get("src") or "")
                ):
                    cover = self.image_url(el)
                continue
            text = _clean_space(el.get_text(" "))
            if re.match(r"^table of contents$", text, re.IGNORECASE):
                break
            # The chapter list starts at the first paragraph or heading with a post link.
            if any(
                self._internal(str(a.get("href") or ""), page_url)
                for a in el.find_all("a")
            ):
                break
            if not text or text.startswith("http") or re.fullmatch(r"[―\-–—_ ]+", text):
                continue
            m = _AUTHOR_RE.match(text)
            if m:
                value = m.group(2)
                value = re.split(
                    r"\s+(?:twitter|website|patreon|ko-fi|blog)\s*:|https?://",
                    value,
                    flags=re.IGNORECASE,
                )[0]
                author = author or value.strip()
                continue
            if el.name == "p":
                synopsis.append(text)
            # Alternative titles are headings with letters (a ★ or ✦ divider is not a title).
            elif (
                el.name != "h1"
                and not re.match(r"^[\x00-\x7f]*$", text)
                and re.search(r"[^\W\d_]", text)
            ):
                alt_titles.append(text)
        return title, author, alt_titles, "\n\n".join(synopsis), cover

    def _chapters_from(self, root: Tag, page_url: str) -> tuple[Any, ...]:
        """Return (chapters, volume_titles); chapter.volume is a 1-based index into volume_titles, or 0.

        Chapters before the first heading get volume 0 (no volume). Headings
        with no chapter link under them are dropped.
        """
        headings: list[str] = []
        entries: list[Any] = []  # (heading index 1-based or 0, url, title)
        seen = set()
        current = 0
        for item in self._walk_toc(root, page_url):
            if item[0] == "volume":
                headings.append(item[1])
                current = len(headings)
                continue
            _, url, text = item
            if url in seen:
                continue
            seen.add(url)
            entries.append((current, url, text))
        used = sorted({v for v, _, _ in entries if v})
        renumber = {old: new for new, old in enumerate(used, 1)}
        titles = [headings[v - 1] for v in used]
        return [(renumber.get(v, 0), u, t) for v, u, t in entries], titles

    # -- catalog ------------------------------------------------------- #

    def _candidates(self, soup: BeautifulSoup, index_url: str) -> list[str]:
        """Landing-page URLs linked from an index page (chapter, news and gallery posts removed)."""
        out: list[str] = []
        for a in soup.select("a[href]"):
            url = self._internal(str(a.get("href") or ""), index_url)
            if not url or self._is_index(url) or url in out:
                continue
            path = urlparse(url).path
            slug = path.rstrip("/").split("/")[-1]
            # dated chapter/news posts are not landing pages; "-images" is a
            # duplicate gallery of a series that has its own landing page
            if re.match(r"^/\d{4}/", path) and _CHAPTER_SLUG_RE.search(slug):
                continue
            if slug.endswith("-images"):
                continue
            if _CHAPTER_LIKE_RE.match(_clean_space(a.get_text(" "))):
                continue
            out.append(url)
        return out

    def _build_catalog(self) -> list[dict[str, Any]]:
        candidates: list[str] = []
        for index_url in self._index_urls():
            try:
                soup = self.get_soup(index_url)
            except Exception as e:
                # A missing section would silently shrink the catalog: keep the last good copy.
                raise LNException(f"Index page {index_url} failed: {e}") from e
            candidates += [
                u for u in self._candidates(soup, index_url) if u not in candidates
            ]
            time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive

        novels: list[dict[str, Any]] = []
        failed = 0
        for url in candidates:
            time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            try:
                soup = self.get_soup(url)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Landing page %s failed: %s", url, e)
                failed += 1
                continue
            root = self._content(soup)
            if root is None:
                continue
            entries, _ = self._chapters_from(root, url)
            if len(entries) < _MIN_CHAPTERS:
                continue
            title, author, alt, _, _ = self._landing_info(root, soup, url)
            if not title:
                continue
            novels.append(
                {
                    "title": title,
                    "url": url,
                    "author": author,
                    "alt": alt,
                    "chapters": len(entries),
                }
            )
        if failed:
            # A partial list must not be cached for a week: raise so cached_catalog keeps the last good copy.
            raise LNException(f"{failed} landing page(s) failed; catalog not updated")
        if not novels:
            raise LNException("No novel landing pages found on the index pages")
        return novels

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

    def _record(self, rec: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=rec["title"],
            url=rec["url"],
            info=f"{rec['chapters']} chapters",
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: list[Any] = []
        for rec in self._catalog():
            hay = " ".join(
                [rec["title"], rec.get("author") or ""] + rec.get("alt", [])
            ).lower()
            if all(t in hay for t in terms):
                results.append(self._record(rec))
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._record(r) for r in self._catalog()[offset : offset + limit]]

    # -- novel and chapters -------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        root = self._content(soup)
        if root is None:
            raise LNException(f"No landing content at {self.novel_url}")

        title, author, alt, synopsis, cover = self._landing_info(
            root, soup, self.novel_url
        )
        if not title:
            raise LNException(f"No novel title at {self.novel_url}")
        self.novel_title = title
        self.novel_author = author
        self.novel_synopsis = synopsis
        self.novel_cover = cover
        self.alternative_titles = alt

        entries, volume_titles = self._chapters_from(root, self.novel_url)
        if not entries:
            raise LNException(f"No chapter links on {self.novel_url}")

        self.volumes = [Volume(id=i, title=t) for i, t in enumerate(volume_titles, 1)]
        for i, (vol, url, text) in enumerate(entries, 1):
            self.chapters.append(
                Chapter(
                    id=i,
                    url=url,
                    title=text,
                    volume=vol or None,
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        root = self._content(soup)
        if root is None:
            raise LNException(f"No post content at {chapter.url}")
        if root.select_one("form.post-password-form, input[name=post_password]"):
            raise LNException(f"Password-protected post: {chapter.url}")

        for bad in root.select(_REMOVE_CSS):
            bad.decompose()

        # Share / like footer: cut from its first element to the end of the content.
        for s in root.find_all(string=re.compile(r"^\s*Share this:")):
            node = s.parent
            assert node is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
            while node.parent is not None and node.parent is not root:
                node = node.parent
                assert node is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
            if node is root or node.parent is not root:
                break
            for sib in list(node.find_next_siblings()):
                sib.decompose()
            node.decompose()
            break

        for el in root.find_all(["p", "div", "span", "h3", "h4"]):
            text = _clean_space(el.get_text(" "))
            if len(text) < 60 and el.find("a") is not None and _NAV_RE.match(text):
                el.decompose()

        # Bare link to the original post (a credit line) and empty paragraphs.
        for para in root.find_all("p"):
            text = para.get_text(" ", strip=True)
            if re.fullmatch(r"https?://\S+|table of contents", text, re.IGNORECASE) or (
                not text and not para.find(["img", "iframe", "br"])
            ):
                para.decompose()

        return self.cleaner.extract_contents(root)
