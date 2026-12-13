"""Jade Lanterns (jadelanterns.space) — English translations on Fictioneer.

Stock Fictioneer site: stories at ``/story/<slug>/``, catalogue at ``/stories/``
(paginated, 14 stories, 10 with chapters). Chapter rows are ``_publish`` on every
story page; no row carries a lock, password or premium marker, and the sampled
chapter bodies (10 of 10, first and last of six novels) are full text with no
password form. Stories with no published chapters yield no chapters.
"""

import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.models import Chapter, SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

# the translator credit opens every chapter body; the reader already sees it in the novel info
_CREDIT = re.compile(r"<p><i>Translator:[^<]*</i></p>")
# supporter thank-you that opens some chapter bodies ("Thank you, <name>, for your support on Ko-fi!")
_KOFI_THANKS = re.compile(
    r"<p>(?:(?!</p>).)*for your support on Ko-fi(?:(?!</p>).)*</p>", re.DOTALL
)


class JadeLanternsCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://jadelanterns.space/"]
    language = "en"

    def parse_cards(self, soup: BeautifulSoup | Tag) -> list[SearchResult]:
        # the listing renders some stories twice on one page (large and small card) -> list[SearchResult] -> list[SearchResult];
        # the template only dedupes across pages
        seen = set()
        out: list[Any] = []
        for r in super().parse_cards(soup):
            if r.url not in seen:
                seen.add(r.url)
                out.append(r)
        return out

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        html = _CREDIT.sub("", html, count=1)
        return _KOFI_THANKS.sub("", html, count=1)
