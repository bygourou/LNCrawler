"""Dreamy Translations (dreamytranslations.com), not dreamy-translations.com.

WordPress on the REST API: one category per novel, one post per chapter. The
category description is the novel page: a blurb, a reading guide, then labelled
lines (``Tags:``, ``Raw Title:``, ``Author`` with a fullwidth colon) and a cover
image. Metadata is read from those lines; the blurb is the text before the first
labelled line. No paywall was found in a 100-post sample or across the REST
excerpts, so no chapter is skipped.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.models import NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

# "Author︰" uses the fullwidth colon U+FE30; accept ":" and "︰" and "：".
_META_RE = re.compile(
    r"^(Reading Guide|Main Characters|One-Line Summary|Motto|Tags|Raw Title|Author)\s*[:︰：]",
    re.IGNORECASE,
)
_FIELD_RE = re.compile(r"^(Raw Title|Author|Tags)\s*[:︰：]\s*(.*)$", re.IGNORECASE)


class DreamyTranslationsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://dreamytranslations.com/"]
    language = "en"
    has_mtl = False

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        self.status = NovelStatus.unknown  # the site shows no status
        desc = cat.get("description") or ""
        if not desc:
            return
        soup = BeautifulSoup(desc, "lxml")
        lines = [x.strip() for x in soup.get_text("\n").split("\n") if x.strip()]

        blurb: list[str] = []
        for i, line in enumerate(lines):
            if (
                i == 0
                and line.strip().lower()
                == unescape(cat.get("name", "")).strip().lower()
            ):
                continue  # the title line
            if _META_RE.match(line):
                break
            if re.fullmatch(r"-{3,}", line) or re.fullmatch(r"\[.*\]", line):
                continue  # separators and the bracketed tag line
            blurb.append(line)
        if blurb:
            self.novel_synopsis = "\n".join(blurb)

        for line in lines:
            m = _FIELD_RE.match(line)
            if not m:
                continue
            key, value = m.group(1).lower(), m.group(2).strip()
            if not value:
                continue
            if key == "author":
                self.novel_author = value
            elif key == "tags":
                self.novel_tags = [t.strip() for t in value.split(",") if t.strip()]
            elif key == "raw title":
                self.alternative_titles = [value]

        img = soup.select_one("img[src*='wp-content/uploads']")
        if img is not None:
            self.novel_cover = self.image_url(img)
