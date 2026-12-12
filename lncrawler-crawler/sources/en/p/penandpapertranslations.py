"""Pen and Paper Translations (penandpapertranslations.com), WordPress (gourmetto).

One WordPress category per novel, posts are chapters (REST API). The category
pages carry no information. A novel page (WordPress Page, sometimes with a
different slug, e.g. ``with-the-gods-of-acting``) gives the cover and a blurb
before its "Translator Notes" / chapter list; it shows no author or status,
so those stay empty. Chapter titles are "<Novel> Chapter N"; the novel name
is trimmed. Body: ``.entry-content`` of the post via the REST API.
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_STOP_WORDS = {"the", "a", "an", "of", "in", "to", "with", "is", "im", "my", "and"}
_STOP_BLURB = re.compile(
    r"^\s*translator notes?\s*[:：]?\s*$|^.{0,120}\bchapter\s*\d+\s*$", re.IGNORECASE
)
_CHAPTER_TITLE = re.compile(r"(chapter\s*\d+(?:\.\d+)?)\s*$", re.IGNORECASE)
# Ko-fi / Patreon begging lines and prev/next nav that some posts carry.
_WATERMARK = re.compile(
    r"(?:support|buy|join|follow)\b.{0,40}\b(?:ko-?fi|patreon)|ko-?fi\.com|patreon\.com"
    r"|enjoying the story\?|start reading"
    r"|^\s*(?:←|→|«|»)?\s*(?:previous|next)(?: chapter)?\s*(?:←|→|«|»)?\s*$",
    re.IGNORECASE,
)


def _tokens(slug: str) -> list[str]:
    return [t for t in slug.lower().split("-") if t and t not in _STOP_WORDS]


def _chapter_title(title: str) -> str:
    title = title.strip()
    m = _CHAPTER_TITLE.search(title)
    if not m:
        return title
    return re.sub(r"^chapter", "Chapter", m.group(1), flags=re.IGNORECASE)


class PenAndPaperTranslationsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://penandpapertranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(_WATERMARK)

    def read_novel_info(self) -> None:
        super().read_novel_info()
        for chapter in self.chapters:
            chapter.title = _chapter_title(chapter.title or "")

    def _novel_page_url(self, cat: dict[str, Any]) -> str | None:
        want = _tokens(cat.get("slug", ""))
        if not want:
            return None
        pages = self.get_json(
            f"{self.api}pages?search={cat['name'].replace(' ', '%20')}"
            "&per_page=20&_fields=slug,link"
        )
        best = None
        for page in pages if isinstance(pages, list) else []:
            slug = page.get("slug", "")
            have = set(_tokens(slug))
            if all(t in have for t in want) and (
                best is None or len(slug) < len(best["slug"])
            ):
                best = page
        return best["link"] if best else None

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        url = self._novel_page_url(cat)
        if not url:
            logger.info("No novel page found for %s", cat.get("slug"))
            return
        soup = self.get_soup(url)
        content = soup.select_one(".entry-content")
        if content is None:
            return

        og = soup.select_one("meta[property='og:image']")
        if og and og.get("content"):
            self.novel_cover = str(og["content"]).strip()

        blurb: list[Any] = []
        for p in content.find_all("p"):
            text = p.get_text(" ", strip=True).strip("\xa0 ")
            if not text:
                continue
            if _STOP_BLURB.match(text):
                break
            blurb.append(text)
            if len(blurb) >= 20:
                break
        self.novel_synopsis = "\n".join(blurb)
