"""Broken Mondays (brokenmondays.com) — original English web fiction.

Stock Fictioneer site: stories at ``/story/<slug>/``, listing at ``/stories/``,
one chapter group per story. The WordPress account that posts the stories is
``admin``, which is not a real author, so the author field is left empty.
Label-only blurb paragraphs such as "Author’s Note:" are dropped from the
synopsis. Search cards are labelled "Novel" (the template only accepts
"Story"), so this source accepts both labels.
"""

import logging
import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.models import SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

# WordPress accounts that are not authors
_WP_ACCOUNTS = {"admin"}
# a blurb paragraph that is only a short label, e.g. "Author’s Note:"
_LABEL_ONLY = re.compile(r"[^.!?]{1,40}:")
_STORY_LABELS = {"story", "stories", "novel", "novels"}


class BrokenMondaysCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://brokenmondays.com/"]
    language = "en"

    def parse_cards(self, soup: BeautifulSoup | Tag) -> list[SearchResult]:
        results: list[Any] = []
        for card in soup.select("li.card, .card-list > li"):
            label = card.select_one(".card__label")
            if label and label.get_text(strip=True).lower() not in _STORY_LABELS:
                continue
            res = self.parse_card(card)
            if res:
                results.append(res)
        return results

    def read_novel_info(self) -> None:
        super().read_novel_info()

        if (self.novel_author or "").strip().lower() in _WP_ACCOUNTS:
            self.novel_author = ""

        if self.novel_synopsis:
            soup = self.make_soup(self.novel_synopsis)
            root = soup.body or soup
            for p in list(root.find_all("p")):
                text = p.get_text(" ", strip=True)
                if text and _LABEL_ONLY.fullmatch(text):
                    p.decompose()
            self.novel_synopsis = self.cleaner.extract_contents(root)
