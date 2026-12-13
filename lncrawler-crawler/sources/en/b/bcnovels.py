"""BC Novels (bcnovels.com) - WordPress, REST API.

Each novel is a WP category. A chapter post is only an announcement ("click
here to read chapter N"): its text is on the linked chapter page, so the body
comes from those pages (one post may link two chapters). Chapter pages are
WP pages with "Previous Chapter / Table of Contents / Next Chapter" nav,
removed here. A chapter page showing a password form raises LockedChapter.
Non-novel categories (BC Novels, Blogging, Manga) are excluded.
"""

import logging
import re
from collections import Counter
from typing import Any, ClassVar
from urllib.parse import urlparse

from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_CHAPTER_NO = re.compile(
    r"(Chapter\s*\d+(?:\.\d+)*(?:\s*(?:&|and)\s*\d+(?:\.\d+)*)?)", re.IGNORECASE
)
_HEAD = re.compile(r"^Chapter\s*[\d.]+\b", re.IGNORECASE)
_NAV = re.compile(
    r"^(?:[<>|\s]|Previous Chapter|Next Chapter|Table of Contents?)+$", re.IGNORECASE
)
# A chapter page carries the Previous/Next Chapter nav; an announcement or promo page does not.
_HAS_NAV = re.compile(r"Previous Chapter|Next Chapter", re.IGNORECASE)
# Project page fields: "Author : <name>" and "Genres : a, b, c" run together in the text.
_AUTHOR_RE = re.compile(
    r"\bAuthor\s*:\s*(.+?)(?=\s+(?:Genres|Translator|Table of Contents|Summary|Chapter)\b|$)"
)
_GENRES_RE = re.compile(
    r"\bGenres\s*:\s*(.+?)(?=\s+(?:Translator|Table of Contents|Summary|Chapter)\b|$)"
)


class BCNovelsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://bcnovels.com/"]
    language = "en"
    has_mtl = False
    excluded_categories = WPCategoryTemplate.excluded_categories | {
        "bc-novels",
        "blogging",
        "manga",
    }

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        # The project page /<slug>/ (same slug as the category) gives author, genres and cover.
        self.status = NovelStatus.unknown
        try:
            soup = self.get_soup(f"{self.home_url}{cat['slug']}/")
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.info("No project page for %s: %s", cat["slug"], e)
            return
        body = soup.select_one(".entry-content") or soup
        text = " ".join(body.get_text(" ", strip=True).split())
        m = _AUTHOR_RE.search(text)
        if m:
            self.novel_author = m.group(1).strip()[:100]
        m = _GENRES_RE.search(text)
        if m:
            self.novel_tags = [g.strip() for g in m.group(1).split(",") if g.strip()]
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")

    def read_novel_info(self) -> None:
        super().read_novel_info()
        full = {ch.id: ch.title or "" for ch in self.chapters}
        for ch in self.chapters:
            m = _CHAPTER_NO.search(full[ch.id])
            if m:
                ch.title = m.group(1).strip()
        # several posts can share a number ("33.5 (Part One)" / "33.5 (Part Two)"):
        # keep the full post title for those so the list stays distinct
        counts = Counter(ch.title for ch in self.chapters)
        for ch in self.chapters:
            if counts[ch.title] > 1:
                ch.title = full[ch.id].strip()

    def _chapter_links(self, html: str, own: str) -> list[str]:
        # Every bcnovels.com link is a candidate: chapter slugs do not always contain "chapter".
        # download_chapter_body decides which candidates are chapter pages.
        soup = self.make_soup(html)
        out: list[Any] = []
        for a in soup.select("a[href]"):
            href = str(a["href"]).split("#")[0]
            p = urlparse(href)
            if (
                p.netloc.endswith("bcnovels.com")
                and href != own
                and href not in out
                and "/category/" not in p.path
                and "/tag/" not in p.path
            ):
                out.append(href)
        return out

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
        links = self._chapter_links(data["content"]["rendered"], chapter.url)
        pages: list[Any] = []
        for href in links:
            try:
                soup = self.get_soup(href)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning(
                    "Unreachable linked page %s of %s: %s", href, chapter.url, e
                )
                continue
            if soup.select_one("form.post-password-form, input[name=post_password]"):
                raise LockedChapter(f"Password-protected chapter: {href}")
            body = soup.select_one(".entry-content") or soup.select_one("article")
            if body is None or not body.get_text(strip=True):
                logger.info("Empty linked page %s of %s", href, chapter.url)
                continue
            pages.append((href, soup, body))
        # Nav marks a chapter page. A page without nav is an announcement or notice, even when its
        # heading reads "Chapter N" (a licensing notice kept under a chapter title is one example).
        keep = [p for p in pages if _HAS_NAV.search(p[1].get_text(" ", strip=True))]
        for href, _, _ in pages:
            if not any(href == k[0] for k in keep):
                logger.info(
                    "Not a chapter page, skipped %s (linked from %s)", href, chapter.url
                )
        if not keep:
            logger.warning(
                "Skipped %s: no chapter page among %d linked page(s)",
                chapter.url,
                len(links),
            )
            raise LockedChapter(
                f"No chapter page for {chapter.url} (announcement only)"
            )
        parts: list[Any] = []
        for _, _, body in keep:
            for el in list(body.find_all(["p", "div", "span", "a"])):
                text = el.get_text(" ", strip=True)
                if text and _NAV.match(text) and not el.find(["p", "div"]):
                    el.decompose()
            parts.append(str(body))
        body = self.make_soup("".join(parts)).body
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        # the page repeats the chapter heading; the downloader adds its own
        first = body.find(
            lambda t: t.name in ("p", "h1", "h2", "h3") and t.get_text(strip=True)
        )
        if (
            first is not None
            and len(first.get_text(strip=True)) < 200
            and _HEAD.match(first.get_text(" ", strip=True))
        ):
            first.decompose()
        return self.cleaner.extract_contents(body)
