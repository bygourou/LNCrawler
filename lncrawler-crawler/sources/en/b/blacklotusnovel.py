"""Black Lotus Novel (blacklotusnovel.com) - WordPress (GeneratePress), REST API.

Each novel is a WP category; its page is ``/<slug>/`` (same slug). Chapters are
posts. Patreon-only "Extra" chapters are not published on the site, so there
is nothing to skip. Novel page gives cover, status (badge) and a synopsis.
"""

import re
from typing import Any, ClassVar, cast

from bs4 import Tag

from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.templates.wp_categories import WPCategoryTemplate

_TITLE_RE = re.compile(r"^.*?[–—-]\s*(Chapter\s*\d+(?:\.\d+)?)\s*$")
_HEAD_RE = re.compile(r"^Chapter\s*\d+(?:\.\d+)?\b.{0,120}$")


class BlackLotusNovelCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://blacklotusnovel.com/"]
    language = "en"
    has_mtl = False

    def _cat_result(self, c: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=c.get("name", "").strip(),
            url=f"{self.home_url}{c['slug']}/",
            info=f"{c.get('count', 0)} chapters",
        )

    def read_novel_info(self) -> None:
        super().read_novel_info()
        for chapter in self.chapters:
            m = _TITLE_RE.match(chapter.title or "")
            if m:
                chapter.title = m.group(1)

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
        soup = self.make_soup(data["content"]["rendered"])
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        first = next(
            (
                el
                for el in cast(Tag, soup.body).children
                if getattr(el, "get_text", None) and el.get_text(strip=True)
            ),
            None,
        )
        if first is not None and _HEAD_RE.match(first.get_text(" ", strip=True)):
            first.decompose()
        return self.cleaner.extract_contents(soup.body)

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        soup = self.get_soup(self.novel_url)
        body = soup.select_one(".entry-content")
        if body is None:
            return

        classes = set((soup.select_one("article") or soup).get("class") or [])
        if "tag-ongoing" in classes:
            self.status = NovelStatus.ongoing
        elif "tag-completed" in classes:
            self.status = NovelStatus.completed

        img = body.select_one("figure img[data-orig-file], figure img[src]")
        if img is not None:
            self.novel_cover = str(
                img.get("data-orig-file") or self.image_url(img) or ""
            )

        heading = body.find(
            lambda t: t.name in ("h2", "h3") and t.get_text(strip=True) == "Synopsis"
        )
        if heading is not None:
            lines: list[str] = []
            for sib in heading.find_next_siblings():
                if sib.name != "p":
                    break
                text = sib.get_text(" ", strip=True)
                if text:
                    lines.append(text)
            if lines:
                self.novel_synopsis = "\n".join(lines)
