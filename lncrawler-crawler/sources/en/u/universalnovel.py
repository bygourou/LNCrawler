"""Universal Novel (universalnovel.com) - WordPress (lightnovel theme), REST API.

Catalog = the site's own ``/series/`` index (paged with ``?page=N``). A novel is
a WP category with the same slug; its posts are the chapters. Index entries
without a category that has posts are not novels here and are not listed.
"""

import re
from functools import cached_property
from typing import Any, ClassVar

from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.templates.wp_categories import WPCategoryTemplate

_MAX_INDEX_PAGES = 40
_NOT_NOVELS = {"feed", "list-mode"}
_HEADING_RE = re.compile(r"^\s*<p>\s*<b>\s*Chapter\s*(\d+)\b[^<]*</b>\s*</p>\s*")


class UniversalNovelCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://universalnovel.com/"]
    language = "en"
    has_mtl = False

    @cached_property
    def _index(self) -> dict[str, Any]:
        """slug -> title for every novel card on the /series/ index (fetched once per run)."""
        out: dict[str, Any] = {}
        for page in range(1, _MAX_INDEX_PAGES + 1):
            url = f"{self.home_url}series/" + (f"?page={page}" if page > 1 else "")
            soup = self.get_soup(url)
            new = 0
            for a in soup.select("div.listupd a.tip[href*='/series/']"):
                slug = str(a["href"]).rstrip("/").split("/")[-1]
                if slug and slug not in _NOT_NOVELS and slug not in out:
                    out[slug] = str(a.get("title", "") or "").strip() or slug
                    new += 1
            if not new:
                break
        return out

    @cached_property
    def _category_map(self) -> dict[str, Any]:
        """slug -> WP category, fetched once per run."""
        return {c["slug"]: c for c in self._categories("", 3)}

    def _novels(self) -> list[SearchResult]:
        cats = self._category_map
        out: list[SearchResult] = []
        for slug, title in self._index.items():
            cat = cats.get(slug)
            if cat is None:
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=f"{self.home_url}series/{slug}/",
                    info=f"{cat.get('count', 0)} chapters",
                )
            )
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower().strip()
        return [r for r in self._novels() if q in r.title.lower()][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._novels()[offset : offset + limit]

    def read_novel_info(self) -> None:
        super().read_novel_info()
        # Titles are "<abbrev> Chapter N ...": keep "Chapter N ..." only.
        for chapter in self.chapters:
            m = re.match(r"^(.{1,40}?)\s+(?=Chapter\s*\d)", chapter.title or "")
            if m:
                chapter.title = chapter.title[m.end() :]

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        soup = self.get_soup(self.novel_url)
        if cat.get("description"):
            self.novel_synopsis = cat["description"].strip()
        img = soup.select_one("div.thumb img")
        if img is not None:
            self.novel_cover = self.image_url(img)
        blurb = soup.select_one("div.entry-content")
        if blurb is not None and not self.novel_synopsis:
            for junk in blurb.select("script, .code-block"):
                junk.decompose()
            self.novel_synopsis = blurb.get_text("\n", strip=True)
        for span in soup.select("div.spe span"):
            label, _, value = span.get_text(" ", strip=True).partition(":")
            label, value = label.strip().lower(), value.strip()
            if label == "status":
                self.status = {
                    "ongoing": NovelStatus.ongoing,
                    "completed": NovelStatus.completed,
                    "hiatus": NovelStatus.hiatus,
                }.get(value.lower(), NovelStatus.unknown)
            elif label == "author" and value:
                self.novel_author = value
            elif label == "posted by" and value:
                self.translators = [value]
        self.alternative_titles = [
            a.get_text(strip=True)
            for a in soup.select("span.alter")
            if a.get_text(strip=True)
        ]
        self.novel_tags = [
            a.get_text(strip=True)
            for a in soup.select("div.genxed a, div.bottom.tags a")
        ]

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        # A leading "<b>Chapter N: Title</b>" repeats the chapter heading the downloader adds.
        m = _HEADING_RE.match(html)
        num = re.match(r"Chapter\s*(\d+)\b", chapter.title or "")
        if m and num and num.group(1) == m.group(1):
            html = html[m.end() :]
        return html
