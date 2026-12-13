"""Primodial Translation (primodialtranslation.com).

English translation group, WordPress MangaStream theme. Novels are listed at
/series/ (browsed by popularity); chapters are listed in .eplister, with the
novel name repeated in each chapter title. The Artist row credits the
translator ("Renegade ( TL )"). No locked chapters seen in the list.
"""

import re
from typing import ClassVar

from bs4 import Tag

from lncrawl.core.exeptions import LNException
from lncrawl.templates.mangastream import MangaStreamTLTemplate

# Promo blocks added by the site: a link to Patreon / Ko-fi / Novel Updates, or
# an ask to support or review the novel. Only short blocks are candidates, and
# labelled translator notes ("TN:", "Translator's note") are kept.
_PROMO_LINK_RE = re.compile(r"patreon\.com|ko-fi\.com|novelupdates\.com", re.IGNORECASE)
_PROMO_TEXT_RE = re.compile(
    r"\b(support|check out|join|rate|review)\b.{0,40}\b(patreon|ko-?fi|novel ?updates|this novel|the (translation|translators?|team))\b"
    r"|\badvance chapters?\b.{0,40}\bpatreon\b",
    re.IGNORECASE,
)
_TRANSLATOR_NOTE_RE = re.compile(
    r"^(tl|tn|t/n|translator|author|note)\b", re.IGNORECASE
)
_PROMO_MAX_CHARS = 300
_BLOCK_TAGS = ["p", "div", "section", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"]


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _is_promo(block: Tag) -> bool:
    text = _text(block)
    if not text or len(text) > _PROMO_MAX_CHARS or _TRANSLATOR_NOTE_RE.match(text):
        return False
    linked = any(
        _PROMO_LINK_RE.search(str(a.get("href") or ""))
        for a in block.find_all("a", href=True)
    )
    return linked or bool(_PROMO_TEXT_RE.search(text))


def _strip_promo(root: Tag) -> None:
    # Deepest blocks first: once a promo child is gone, a wrapper that still
    # holds story text no longer reads as promo and is kept.
    for block in reversed(root.find_all(_BLOCK_TAGS)):
        if _is_promo(block):
            prev = block.find_previous_sibling()
            block.decompose()
            if prev is not None and prev.name == "hr":
                prev.decompose()


class PrimodialTranslation(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://primodialtranslation.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        # Site-added promo at the end of some chapters: a flex div with an
        # inline-styled "Rate on NovelUpdates" and a related-series button.
        self.cleaner.bad_css.update({'.entry-content div[style*="display: flex"]'})

    def parse_chapter_body(self, tag: Tag | None) -> str:
        # A missing body must fail loudly, never save an empty chapter.
        if tag is None:
            raise LNException("No chapter body found")
        _strip_promo(tag)
        return super().parse_chapter_body(tag)
