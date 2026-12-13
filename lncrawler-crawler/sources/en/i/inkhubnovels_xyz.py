"""InkHub Novels (inkhubnovels.xyz). Madara theme with the coin/premium chapter plugin.

Paywall is per novel. In the sampled catalog (24 novels) 12 are fully free and the
rest have a free prefix of chapters followed by coin-locked ones. Locked chapter
pages show "This chapter is locked!" with no body.

- catalog: ``/manga/`` and ``/manga/page/N/``, minus the entries listed under a
  manga/manhwa/comic genre (the site's type categories); search: ``/?s=<q>&post_type=wp-manga``;
- novel page: metadata, ``chapter count`` ("555 Chapters"), genres (``/manga-genre/``),
  tags (``/manga-tag/``), cover in ``data-src`` (``src`` is a placeholder SVG);
- chapter list: Madara TOC via POST ``<novel>/ajax/chapters/`` (fallback:
  ``admin-ajax.php`` action ``manga_get_chapters`` with the ``data-id`` of
  ``#manga-chapters-holder``), so one request per novel. Rows marked premium/locked
  (``premium``/``coin`` class or a lock icon) are skipped and counted. Chapter URLs
  are used as listed: some carry a title suffix and bare ``chapter-N/`` pages can
  have no body.
- body: ``.reading-content .text-left`` without the promo and support boxes.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_LOCKED = "This chapter is locked"
_PROMO_RE = re.compile(
    r"Sect Missions|Sponsor Mass Release|Login to Donate|Tip the translator|"
    r"Support the Translator|bonus chapters?\b.*Inks|\d+\s*/\s*\d+\s*Inks|"
    r"^\[?(?:content\s+)?tags\s*:",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hold": NovelStatus.hiatus,
}
_UPLOADER = {"ink hub", "inkhub", "translator"}
_NOVEL_RE = re.compile(r"^https?://inkhubnovels\.xyz/manga/([a-z0-9-]+)/?$")
# Genre slugs that mark a comic, not a novel (site type categories).
_NON_NOVEL_GENRE_RE = re.compile(
    r"^(manga|manhwa|manhua|comics?|webtoons?)$", re.IGNORECASE
)
_SYN_LABEL_RE = re.compile(
    r"^(official\s+)?(synopsis|summary|description)(\s*&\s*teaser)?\s*:?$",
    re.IGNORECASE,
)


class InkHubCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://inkhubnovels.xyz/"]
    language = "en"
    _excluded: set[Any] | None = None

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _cover(img: Any) -> str | None:
        if img is None:
            return None
        for attr in ("data-src", "data-lazy-src", "data-cfsrc", "src"):
            value = (img.get(attr) or "").strip()
            if value and not value.startswith("data:"):
                return value
        return None

    @staticmethod
    def _readable(soup: BeautifulSoup) -> bool:
        return soup.select_one(
            ".reading-content"
        ) is not None and _LOCKED not in soup.get_text(" ")

    @staticmethod
    def _first_url(soup: BeautifulSoup, slug: str) -> str:
        """The novel page's 'Read First' link (the first chapter's real URL)."""
        prefix = f"https://inkhubnovels.xyz/manga/{slug}/"
        for a in soup.select(".free-chap a[href]"):
            href = (str(a.get("href") or "")).split("?")[0]
            if href.startswith(prefix) and href != prefix:
                return href
        return ""

    def _toc_soup(self, soup: BeautifulSoup) -> Any:
        """The full Madara chapter list, one request: ajax/chapters, else admin-ajax."""
        try:
            toc = self.submit_form_for_soup(
                self.novel_url.rstrip("/") + "/ajax/chapters/"
            )
            if toc.select("li.wp-manga-chapter"):
                return toc
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.debug("ajax/chapters failed: %s", e)
        holder = soup.select_one("#manga-chapters-holder[data-id]")
        if holder:
            try:
                return self.submit_form_for_soup(
                    f"{self.home_url}wp-admin/admin-ajax.php",
                    data={"action": "manga_get_chapters", "manga": holder["data-id"]},
                )
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.debug("manga_get_chapters failed: %s", e)
        return soup

    @staticmethod
    def _locked_row(row: Any) -> bool:
        cls = " ".join(row.get("class") or []).lower()
        if re.search(r"premium|coin|vip|locked", cls):
            return True
        return row.select_one(".fa-lock, .fas.fa-lock, i[class*=lock]") is not None

    def _chapter_urls(self, soup: BeautifulSoup) -> list[str]:
        """Free chapter URLs in reading order from the Madara TOC."""
        toc = self._toc_soup(soup)
        rows = toc.select("li.wp-manga-chapter")
        free, locked = [], 0
        for row in rows:
            a = row.select_one("a[href]")
            if not a:
                continue
            href = a["href"].split("?")[0]
            if self._locked_row(row) or not href.startswith("http") or href == "#":
                locked += 1
                continue
            free.append(href)
        # the TOC lists newest first
        free.reverse()
        free = list(dict.fromkeys(free))
        if locked:
            logger.info("%s: skipped %d locked/premium row(s)", self.novel_url, locked)
        return free

    # -- listings ------------------------------------------------------ #

    def _items(self, soup: BeautifulSoup) -> list[SearchResult]:
        out, seen = [], set()
        for item in soup.select(".page-item-detail"):
            a = item.select_one(".item-thumb a[href]") or item.select_one("h3 a[href]")
            if not a:
                continue
            m = _NOVEL_RE.match(str(a["href"]).rstrip("/") + "/")
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            out.append(
                str(
                    SearchResult(
                        title=unescape(
                            a.get("title") or a.get_text(" ", strip=True)
                        ).strip(),
                        url=a["href"],
                        info="",
                        cover=self._cover(item.select_one("img")),
                    )
                )
            )
        return out

    def _non_novel_urls(self) -> set[Any]:
        """Novel URLs (without trailing slash) listed under a manga/manhwa/comic genre archive."""
        if self._excluded is None:
            excluded: set[Any] = set()
            genres = {
                str(a["href"]).rstrip("/")
                for a in self.get_soup(f"{self.home_url}manga/").select(
                    'a[href*="/manga-genre/"]'
                )
                if _NON_NOVEL_GENRE_RE.match(
                    str(a["href"]).rstrip("/").rsplit("/", 1)[-1]
                )
            }
            for genre in sorted(genres):
                for page in range(1, 41):
                    soup = self.get_soup(
                        genre + ("/" if page == 1 else f"/page/{page}/")
                    )
                    items = self._items(soup)
                    excluded.update(i.url.rstrip("/") for i in items)
                    if not items or not soup.select_one("a.next, link[rel=next]"):
                        break
            # a comic genre tag is not proof: keep entries whose readable chapter is text
            for url in sorted(excluded):
                if self._is_text_novel(url):
                    logger.info("Kept text novel listed under a comic genre: %s", url)
                    excluded.discard(url)
            self._excluded = excluded
        return self._excluded

    def _is_text_novel(self, url: str) -> bool:
        """True when the first readable chapter is prose (paragraphs, no page images)."""
        soup = self.get_soup(url + "/")
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        first = self._first_url(soup, slug)
        if not first:
            return False
        chapter = self.get_soup(first)
        if not self._readable(chapter):
            return False
        body = cast(Tag, chapter.select_one(".reading-content"))
        return len(body.select("p")) >= 5 and not body.select("img")

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(
            f"{self.home_url}?s={quote_plus(query)}&post_type=wp-manga"
        )
        excluded = self._non_novel_urls()
        out, seen = [], set()
        for h in soup.select(".post-title a[href]"):
            m = _NOVEL_RE.match(str(h["href"]).rstrip("/") + "/")
            if not m or m.group(1) in seen or str(h["href"]).rstrip("/") in excluded:
                continue
            seen.add(m.group(1))
            out.append(
                str(
                    SearchResult(
                        title=h.get_text(" ", strip=True), url=h["href"], info=""
                    )
                )
            )
        return out[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        out: list[SearchResult] = []
        excluded = self._non_novel_urls()
        seen = set()
        page = 1
        while len(out) < offset + limit and page <= 40:
            url = (
                f"{self.home_url}manga/"
                if page == 1
                else f"{self.home_url}manga/page/{page}/"
            )
            soup = self.get_soup(url)
            items = self._items(soup)
            if not items:
                break
            for it in items:
                key = it.url.rstrip("/")
                if key not in seen and key not in excluded:
                    seen.add(key)
                    out.append(it)
            if not soup.select_one("a.next, link[rel=next]"):
                break
            page += 1
        return out[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        m = _NOVEL_RE.match(self.novel_url.rstrip("/") + "/")
        if not m:
            raise LNException(f"Not a novel URL: {self.novel_url}")
        slug = m.group(1)
        soup = self.get_soup(f"{self.home_url}manga/{slug}/")

        title = soup.select_one(".manga-title")
        if title:
            self.novel_title = title.get_text(" ", strip=True)
        else:
            og = str(soup.select_one('meta[property="og:title"]') or "")
            self.novel_title = (
                (og.get("content") if og else "")
                .replace(" - Ink Hub Novels", "")
                .strip()
            )
        # the summary image is a 300px thumbnail; og:image is the full cover
        og_img = str(soup.select_one('meta[property="og:image"]'))
        self.novel_cover = (og_img.get("content") or "").strip() if og_img else ""
        self.novel_cover = self.novel_cover or self._cover(
            soup.select_one(".summary_image img")
        )

        genres = [
            a.get_text(" ", strip=True) for a in soup.select('a[href*="/manga-genre/"]')
        ]
        tags = [
            a.get_text(" ", strip=True) for a in soup.select('a[href*="/manga-tag/"]')
        ]
        self.novel_tags = list(dict.fromkeys(t for t in genres + tags if t))

        # the info row reads "Author: Translator: <name>" when only a translator is credited
        for box in soup.select(".manga-author, .author-content"):
            text = re.sub(r"\s+", " ", box.get_text(" ", strip=True)).strip()
            text = re.sub(r"^(?:authors?\s*:\s*)+", "", text, flags=re.IGNORECASE)
            tm = re.search(r"translators?\s*:\s*(.+)$", text, re.IGNORECASE)
            if tm:
                self.translators = [
                    x.strip() for x in tm.group(1).split(",") if x.strip()
                ]
                text = text[: tm.start()].strip(" ,")
            if text and text.lower() not in _UPLOADER:
                self.novel_author = text

        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        status_m = re.search(
            r"Chapters\s+(Completed|OnGoing|Ongoing|On Hold|Hiatus|Dropped)\b",
            text,
            re.IGNORECASE,
        )
        if status_m:
            self.status = _STATUS.get(status_m.group(1).lower(), NovelStatus.unknown)
        total_m = re.search(r"(\d+)\s+Chapters", text)
        total = int(total_m.group(1)) if total_m else 0

        excerpt = soup.select_one(".manga-excerpt")
        if excerpt:
            for junk in excerpt.select(
                "script, style, .ink-quest-board, .isl-support-box, .idb-box, .code-block"
            ):
                junk.decompose()
            paras = [
                re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
                for p in excerpt.find_all("p")
            ]
            body_paras: list[Any] = []
            for p in paras:
                # a bare separator line starts another title's promo block: stop here
                if re.fullmatch(r"[=\-_*~#\s]{3,}", p):
                    break
                body_paras.append(p)
            paras = [
                p
                for p in body_paras
                if re.search(r"\w", p)
                and not _PROMO_RE.search(p)
                and not _SYN_LABEL_RE.match(p)
            ]
            self.novel_synopsis = "\n".join(dict.fromkeys(paras))

        self.volumes = [Volume(id=1)]
        if total < 1:
            logger.warning("No chapter count on %s", self.novel_url)
            return
        urls = self._chapter_urls(soup)
        logger.info("%s: %d of %d chapters free", slug, len(urls), total)
        for n, url in enumerate(urls, 1):
            self.chapters.append(Chapter(id=n, title=f"Chapter {n}", url=url, volume=1))
        if total > len(urls):
            logger.info(
                "Skipped %d locked chapter(s) of %s", total - len(urls), self.novel_url
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if _LOCKED in soup.get_text(" "):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        body = soup.select_one(".reading-content .text-left")
        if body is None:
            raise LNException(f"No body for {chapter.url}")
        for junk in body.select(
            "script, style, iframe, form, input, button, .ink-quest-board, "
            ".isl-support-box, .idb-box, .code-block, .chapter-warning"
        ):
            junk.decompose()
        # the translator's "Cultural Lore & Footnotes Index" is a notes block after the
        # story text; drop it and everything after it
        marker = body.find(
            string=re.compile(r"Cultural Lore\s*(&|&amp;)\s*Footnotes", re.IGNORECASE)
        )
        if marker is not None:
            block = marker.find_parent("p") or marker.parent
            assert block is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
            for sib in list(block.find_next_siblings()):
                sib.decompose()
            block.decompose()
        return self.cleaner.extract_contents(body)
