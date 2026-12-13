"""Beauty Brute (beautybrute.com) - WordPress (GeneratePress), REST API.

Each novel is a WP category. The category description links to the novel page
(``/<slug>-<abbr>/``), which holds the alternate title, author, genre, translator
and a DESCRIPTION blurb (no status field). Pseudo-categories such as
"uncategorised" have no such link and are dropped. Chapter titles read
"ABBR: Chapter-N"; the abbreviation is stripped. Bodies carry "PREV | NEXT"
navigation lines, removed here.
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_LINK_RE = re.compile(r'href="(https?://[^"]+)"')
_ABBR_TITLE_RE = re.compile(r"^[A-Z][A-Z0-9]+:\s*(Chapter[\s-]*\d+(?:\.\d+)?)$")
_FIELD_RE = re.compile(
    r"^(Alternate Title|Author|Genre|Translator|Total chapters)\s*:\s*(.+)$"
)
_NAV_RE = re.compile(
    r"^\s*(PREV|NEXT|CONTENT|\|)(\s*\|?\s*(PREV|NEXT|CONTENT))*\s*\|?\s*$",
    re.IGNORECASE,
)
_CREDIT_RE = re.compile(r"^\(?\s*Translated by Beauty Brute\.?\s*\)?$", re.IGNORECASE)
_NAV_TEXT = (
    r"^\s*(PREV|Prev|NEXT|Next|CONTENT|Content|\|)"
    r"(\s*\|?\s*(PREV|Prev|NEXT|Next|CONTENT|Content))*\s*\|?\s*$"
)


class BeautyBruteCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://beautybrute.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(_NAV_TEXT)

    # -- catalog ------------------------------------------------------- #

    @staticmethod
    def _novel_page(cat: dict[str, Any]) -> str:
        m = _LINK_RE.search(cat.get("description") or "")
        return m.group(1) if m else ""

    def _categories(self, query: str, pages: int) -> list[dict[str, Any]]:
        cats = super()._categories(query, pages)
        return [c for c in cats if self._novel_page(c)]

    # -- novel --------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
        html = data["content"]["rendered"]
        if self.locked_body_re and self.locked_body_re.search(html[:3000]):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        soup = self.make_soup(html)
        # "PREV | CONTENT | NEXT" nav sits in <h3>/<p> with no line break
        # before the text, so drop it element-wise, not by paragraph text.
        for el in soup.find_all(["h3", "h4", "p", "div"]):
            text = el.get_text(" ", strip=True)
            if (
                text
                and len(text) < 60
                and (_NAV_RE.match(text) or _CREDIT_RE.match(text))
            ):
                el.decompose()
        return self.cleaner.extract_contents(soup.body)

    def read_novel_info(self) -> None:
        super().read_novel_info()
        for chapter in self.chapters:
            m = _ABBR_TITLE_RE.match(chapter.title or "")
            if m:
                chapter.title = m.group(1)
        self.status = NovelStatus.unknown  # the site shows no status

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        page = self._novel_page(cat)
        if not page:
            return
        soup = self.get_soup(page)
        body = soup.select_one(".entry-content") or soup.body
        if body is None:
            return

        lines = [x.strip() for x in body.get_text("\n").split("\n") if x.strip()]
        meta: dict[str, Any] = {}
        for line in lines:
            m = _FIELD_RE.match(line)
            if m:
                meta.setdefault(m.group(1), m.group(2).strip())

        if meta.get("Alternate Title"):
            self.alternative_titles = [meta["Alternate Title"]]
        if meta.get("Author"):
            self.novel_author = meta["Author"]
        if meta.get("Genre"):
            self.novel_tags = [t.strip() for t in meta["Genre"].split(",") if t.strip()]
        if meta.get("Translator"):
            self.translators = [meta["Translator"]]

        desc: list[str] = []
        on = False
        for line in lines:
            if line.upper() == "DESCRIPTION":
                on = True
                continue
            if line.lower().startswith("table of content"):
                break
            if on and not re.match(r"^\{.*\}$", line):
                desc.append(line)
        if desc:
            self.novel_synopsis = "\n".join(desc)

        img = body.select_one("img[src*='wp-content/uploads']")
        if img is not None:
            self.novel_cover = self.image_url(img)
