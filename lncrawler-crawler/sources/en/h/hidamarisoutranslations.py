"""Hidamarisou Translations (hidamarisoutranslations.com) - self-hosted WordPress.

One post category is one novel; posts are chapters. The catalog, chapter list
and bodies all come from the public REST API through ``WPCategoryTemplate``.
Uncategorized is excluded by the template. Protected or "Protected:" posts
are skipped and counted in the log. The site shows no cover or author on the
category page (its only byline is the translation group), so those fields are
left empty.

Status comes from the site menu: the status-headed groups ("Weekly ongoing
...", "Completed ...", "Dropped ...") list each novel's page, and a novel takes
the group of the menu page whose content links to most of its chapters. The
Patreon call and the "<<Previous Chapter Index Next Chapter>>" line that the
site appends to chapter bodies are removed.
"""

import re
from typing import Any, ClassVar
from urllib.parse import unquote

from bs4 import Tag

from lncrawl.core.body_migrations import drop_blocks
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

_MAX_PAGES = 50
_MENU_STATUS = (
    (re.compile(r"dropped|cancel", re.IGNORECASE), NovelStatus.cancelled),
    (re.compile(r"complet", re.IGNORECASE), NovelStatus.completed),
    (re.compile(r"ongoing|weekly|sporadic", re.IGNORECASE), NovelStatus.ongoing),
)
_PATREON_LINE = re.compile(r"^Join my patreon\b", re.IGNORECASE)
_NAV_LINE = re.compile(r"<<\s*Previous Chapter\b", re.IGNORECASE)


def _norm(url: str) -> str:
    return unquote(url).rstrip("/")


def _is_boilerplate(text: str, tag: Tag) -> bool:
    return len(text) <= 200 and bool(
        _PATREON_LINE.search(text) or _NAV_LINE.search(text)
    )


class HidamariSouTranslationsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://hidamarisoutranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._menu: tuple[list[Any], dict[str, Any]] | None = (
            None  # (status groups, page links), read once per run
        )

    def download_chapter_body(self, chapter: Chapter) -> str:
        return drop_blocks(super().download_chapter_body(chapter), _is_boilerplate)

    def _load_menu(self) -> tuple[list[Any], dict[str, Any]]:
        soup = self.get_soup(self.home_url)
        groups: list[
            Any
        ] = []  # (status, [page keys]) for each status-headed menu group
        for li in soup.select("li.menu-item-has-children"):
            head = li.find("a", recursive=False)
            if head is None or head.get("href"):
                continue
            status = next(
                (
                    s
                    for rx, s in _MENU_STATUS
                    if rx.search(head.get_text(" ", strip=True))
                ),
                None,
            )
            if status is None:
                continue
            keys = [_norm(str(a["href"])) for a in li.select("ul.sub-menu a[href]")]
            groups.append((status, keys))
        page_links: dict[str, Any] = {}
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}pages?per_page=100&page={page}&_fields=link,content.rendered"
            )
            if not isinstance(data, list) or not data:
                break
            for p in data:
                body = (p.get("content") or {}).get("rendered", "")
                hrefs = self.make_soup(body).select("a[href]")
                page_links[_norm(p.get("link", ""))] = {
                    _norm(str(a["href"])) for a in hrefs
                }
            if len(data) < 100:
                break
        return groups, page_links

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        if self._menu is None:
            self._menu = self._load_menu()
        groups, page_links = self._menu
        chapter_urls = {_norm(c.url) for c in self.chapters}
        best, best_hits = None, 0
        for status, keys in groups:
            for key in keys:
                hits = len(chapter_urls & page_links.get(key, set()))
                if hits > best_hits:
                    best, best_hits = status, hits
        if best is not None:
            self.status = best
