"""SHMTranslations (shmtranslations.com) - WordPress (twentytwentythree), REST API.

Each novel is a WP category (``/category/<slug>/``) holding the chapter posts.
The novel page lives at ``/<status>/<slug>/`` with status ``ongoing``,
``completed`` or ``dropped``; it carries alternative titles, synopsis, author,
illustrator, tags and the raw source link. Category slugs do not always match
the novel page slug, so the page is accepted only when its h1 contains the
category name. Chapter bodies end with "Previous | ToC | Next" lines, removed
here. Chapter titles are kept as published.
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.models import NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_STATUS_DIRS: tuple[tuple[str, NovelStatus], ...] = (
    ("ongoing", NovelStatus.ongoing),
    ("completed", NovelStatus.completed),
    ("dropped", NovelStatus.unknown),
)
_FIELD_RE = re.compile(
    r"^(Alternative Titles|Synopsis|Raw|Author|Illustrator|Tags|More Info|"
    r"Anime Trailer|Vol\s*\d+\s*Trailer|Equivalent Chapters|Just a reminder|Please)\b\s*:?\s*(.*)$",
    re.IGNORECASE,
)
_NAV_TEXT = r"^\s*(Previous|Next|ToC|\|)(\s*\|?\s*(Previous|Next|ToC))*\s*\|?\s*$"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


class ShmTranslationsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://www.shmtranslations.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(_NAV_TEXT)

    # -- novel page ---------------------------------------------------- #

    def _find_novel_page(self, cat: dict[str, Any]) -> tuple[Any, ...] | None:
        want = _norm(cat.get("name", ""))
        if not want:
            return None
        for folder, status in _STATUS_DIRS:
            url = f"{self.home_url}{folder}/{cat['slug']}/"
            try:
                soup = self.get_soup(url)
            except Exception as e:  # 404 for the other status folders  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.debug("No novel page at %s: %s", url, e)
                continue
            h1 = soup.select_one("h1")
            if h1 is not None and want in _norm(h1.get_text(" ")):
                return url, status, soup
        return None

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        found = self._find_novel_page(cat)
        if found is None:
            logger.info("No novel page for category %s", cat.get("slug"))
            return
        _url, status, soup = found
        self.status = status

        og = soup.select_one("meta[property='og:image']")
        if og is not None and og.get("content"):
            self.novel_cover = og["content"]

        main = soup.select_one("main") or soup.body
        raw = main.find("a", href=re.compile(r"ncode\.syosetu\.com"))
        self.original_publisher = "Syosetu" if raw else None
        lines = [x.strip() for x in main.get_text("\n").split("\n") if x.strip()]

        # Collect "Label: value" blocks; a line starting with a known label
        # opens a block, any other field-like line closes it.
        fields: dict[str, Any] = {}
        current = None
        for line in lines:
            m = _FIELD_RE.match(line)
            if m:
                key = m.group(1).lower().split()[0]
                current = (
                    key
                    if key in ("alternative", "synopsis", "author", "tags")
                    else None
                )
                if current and m.group(2):
                    fields.setdefault(current, []).append(m.group(2))
                continue
            if current:
                fields.setdefault(current, []).append(line)

        alt = " ".join(fields.get("alternative", []))
        if alt:
            self.alternative_titles = [t.strip() for t in alt.split(",") if t.strip()]
        author = " ".join(fields.get("author", [])).strip()
        if author:
            self.novel_author = author
        tags = " ".join(fields.get("tags", []))
        if tags:
            self.novel_tags = [t.strip() for t in tags.split(",") if t.strip()]
        synopsis = "\n".join(fields.get("synopsis", []))
        if synopsis:
            self.novel_synopsis = synopsis
