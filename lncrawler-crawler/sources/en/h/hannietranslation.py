"""hannietranslation.wordpress.com (Hannie Translation) — English translations of Chinese web novels.

WordPress.com blog. The homepage and its navigation pages link each novel's
"Table of Contents" post. Each TOC post is a flat numbered list (``01`` ..
``NNN``, no volume groups) of chapter posts under ``/YYYY/MM/DD/<novel-slug>-NN/``.
Chapter text is the post ``.entry-content``; the "TOC | Next" navigation line is
removed. Search and browse read the homepage and its navigation pages (no WordPress REST API use).
"""

import logging
import re
import time
from typing import Any, ClassVar, cast

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

# Full nav line: pipe-separated Previous/TOC/Next/EPUB items that include TOC. A bare
# "Next." story line has no pipe and is kept.
_NAV_LINE_RE = re.compile(
    r"^\s*(?=.*\b(?:toc|table of contents)\b)"
    r"(?:(?:previous|next|toc|table of contents|epub)\s*\|\s*)+(?:previous|next|toc|table of contents|epub)\s*$",
    re.IGNORECASE,
)
_CACHE_TTL = 3600.0
_BARE_TITLE_RE = re.compile(r"\d+(?:\s*(?:\(END\)|♡))?|SS\d+", re.IGNORECASE)
_STATUS_RE = re.compile(r"Status\s*:\s*([A-Za-z]+)", re.IGNORECASE)
assert _STATUS_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
assert _STATUS_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
_STATUS_MAP = {
    "completed": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
}
_catalog_cache: dict[
    str, tuple[float, dict[str, tuple[str, NovelStatus, str]]]
] = {}  # home -> (time, {toc_url: (title, status, synopsis)})


class HannieTranslationCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://hannietranslation.wordpress.com/"]
    language = "en"

    # -- helpers ------------------------------------------------------- #

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    @staticmethod
    def _is_toc(url: str, content: Any) -> bool:
        """A TOC page links its chapter posts: dated URLs whose slug starts with the page's slug."""
        pat = re.compile(
            r"/\d{4}/\d{2}/\d{2}/"
            + re.escape(url.rstrip("/").rsplit("/", 1)[-1])
            + r"-"
        )
        return any(pat.search(a["href"]) for a in content.select("a[href]"))

    def _toc_map(self) -> dict[str, tuple[str, NovelStatus, str]]:
        """Map each novel TOC URL to (title, status, synopsis), read from the two list pages.

        A novel block is: centred title, images, blurb paragraphs, "Table of Contents" link,
        then "Status : Completed (N chapters)". The first block seen for a URL wins.
        """
        hit = _catalog_cache.get(self.home_url)
        if hit and time.monotonic() - hit[0] < _CACHE_TTL:
            return hit[1]

        found: dict[str, list[Any]] = {}  # toc_url -> [title, status or None, synopsis]
        home = self.get_soup(self.home_url)
        # Navigation pages: list pages with novel blocks, or novel TOC pages with the link text as title.
        nav: dict[str, str] = {}
        for a in home.select("a.wp-block-pages-list__item__link[href]"):
            href = str(a["href"]).split("?")[0]
            if href.startswith(self.home_url) and href.rstrip(
                "/"
            ) != self.home_url.rstrip("/"):
                nav.setdefault(href, a.get_text(" ", strip=True))
        nav_tocs: list[str] = []
        for path, soup in [(self.home_url, home)] + [
            (u, self.get_soup(u)) for u in nav
        ]:
            content = soup.select_one(".entry-content")
            if content is None:
                continue
            if path in nav and self._is_toc(path, content):
                nav_tocs.append(path)
            title, toc = "", None  # toc: URL whose Status line may follow
            blurb: list[str] = []
            for p in content.find_all("p"):
                text = p.get_text(" ", strip=True)
                link = p.find("a", href=True)
                if not text:
                    continue
                if "has-text-align-center" in (p.get("class") or []):
                    title, blurb, toc = text, [], None
                elif link and text.lower() == "table of contents":
                    href = str(link["href"]).split("?")[0]
                    if not href.startswith(self.home_url) or re.search(
                        r"/\d{4}/\d{2}/\d{2}/", href
                    ):
                        continue
                    toc = href
                    if href not in found:
                        found[href] = [title, None, "\n".join(blurb)]
                elif _STATUS_RE.match(text):
                    word = (
                        cast("re.Match[str]", _STATUS_RE.match(text)).group(1).lower()
                    )
                    if toc and found[toc][1] is None:
                        found[toc][1] = _STATUS_MAP.get(word, NovelStatus.unknown)
                    toc = None
                elif not link:
                    blurb.append(text)

        # A navigation TOC whose slug is already listed is a duplicate copy of that novel: skip it.
        for href in nav_tocs:
            slug = href.rstrip("/").rsplit("/", 1)[-1]
            if not any(u.rstrip("/").rsplit("/", 1)[-1] == slug for u in found):
                found[href] = [nav[href], None, ""]

        if not found:
            raise LNException("No novels found on the home or navigation pages")
        result: dict[str, tuple[str, NovelStatus, str]] = {}
        for href, (title, status, synopsis) in found.items():
            if not title:
                slug = href.rstrip("/").rsplit("/", 1)[-1]
                title = " ".join(w.capitalize() for w in slug.split("-") if w)
            result[href] = (
                title,
                status if status is not None else NovelStatus.unknown,
                synopsis,
            )
        _catalog_cache[self.home_url] = (time.monotonic(), result)
        return result

    # -- search / browse ----------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        return [
            SearchResult(title=title, url=url, info=status.value)
            for url, (title, status, _) in self._toc_map().items()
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
        toc_url = self.novel_url.split("?")[0]
        slug = toc_url.rstrip("/").rsplit("/", 1)[-1]
        # Title, status and blurb come from the list pages (the TOC post has none of them).
        listed = self._toc_map().get(toc_url)
        listed_title, self.status, self.novel_synopsis = listed or (
            "",
            NovelStatus.unknown,
            "",
        )
        soup = self.get_soup(toc_url)

        # Fallback when the list page had no title: og:title keeps the punctuation. On the
        # TOC post the h1 is the site name, so the slug is the last fallback.
        raw = listed_title
        if not raw:
            og_title = soup.select_one('meta[property="og:title"]')
            raw = (str(og_title.get("content") or "")).strip() if og_title else ""
            if not raw:
                title_el = soup.select_one("h1.entry-title, h1")
                raw = title_el.get_text(" ", strip=True) if title_el else ""
            raw = re.sub(
                r"\s*[–-]?\s*Table of Contents\s*$", "", raw, flags=re.IGNORECASE
            ).strip()
            raw = re.sub(
                r"\s*[–-]\s*Hannie Translation\s*$", "", raw, flags=re.IGNORECASE
            ).strip()
            if not raw or raw.lower() == "hannie translation":
                raw = " ".join(w.capitalize() for w in slug.split("-") if w)
        self.novel_title = raw

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])

        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"No table of contents on {toc_url}")

        # Posts are a prologue, "-chapter-N" or "-N" ("-N-end" for the last), and
        # "-side-story-N". Keep the TOC order, which is the reading order.
        chapter_re = re.compile(
            r"/\d{4}/\d{2}/\d{2}/"
            + re.escape(slug)
            + r"-(?:(prologue)|side-story-(\d+)|(?:chapter-)?(\d+)(?:-end)?)/?$"
        )
        seen = set()
        for a in content.select("a[href]"):
            href = str(a["href"]).split("?")[0]
            m = chapter_re.search(href)
            if not m or not href.startswith(self.home_url) or href in seen:
                continue
            seen.add(href)
            prologue, side, num = m.group(1), m.group(2), m.group(3)
            if prologue:
                default = "Prologue"
            elif side:
                default = f"Side Story {int(side)}"
            else:
                default = f"Chapter {int(num)}"
            text = a.get_text(" ", strip=True)
            # The TOC text is a bare number ("01", "180 (END)") or "SS1": use the post's own kind then.
            title = default if not text or _BARE_TITLE_RE.fullmatch(text) else text
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=href, title=title)
            )

        if not self.chapters:
            logger.warning("No chapters found for %s", toc_url)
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
            ".wpcom-remote-login, .post-navigation, .wp-block-jetpack-subscriptions"
        ):
            bad.extract()
        for p in body.find_all("p"):
            if _NAV_LINE_RE.match(p.get_text(" ", strip=True)):
                p.extract()

        return self.cleaner.extract_contents(body)
