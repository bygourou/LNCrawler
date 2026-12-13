"""Dewdrop Library (dewdrop-library.online) - English translations on Fictioneer.

Novel pages live at ``/story/<slug>``; the paged listing is ``/all-stories/``
(the trailing slash matters, without it the paging URL breaks). Search works.

The synopsis opens with a label block (``Raw title:``, ``Author:``,
``Total Chapter:``, ``Update Schedule:``) and a "Raw Source" line linking to the
raw-source site (gongzicp.com). Labels and values can sit in separate tags, so
they are read as label / next-line pairs. The WordPress account is the translator
group and is recorded in ``translators``; the real author comes from the label
block. Chapter bodies start with a "TL: <name>" credit line and some end with a
store promo, both removed.
"""

import logging
import re
from collections.abc import Sequence
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.models import SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

# "Key: value" lines; a colon followed by "//" is a URL, not a label.
_LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z ()/-]{1,30}?)\s*[:：](?!//)\s*(.*)$")
_LABEL_BLOCK = re.compile(
    r"^\s*(raw title|raw source|author|total chapters?|update schedule)\b",
    re.IGNORECASE,
)
_PROMO = re.compile(r"purchase (the )?complete translation", re.IGNORECASE)
_SOURCE_HOSTS = {"gongzicp": "Gongzicp"}


def _labels(summary: Any) -> dict[str, Any]:
    """Return {lowercase key: value} for label lines in a synopsis block."""
    lines = [x.strip() for x in summary.get_text("\n", strip=True).split("\n")]
    lines = [x for x in lines if x]
    found: dict[str, Any] = {}
    for i, line in enumerate(lines):
        m = _LABEL.match(line)
        if not m:
            continue
        key = m.group(1).strip().lower()
        value = m.group(2).strip()
        # the value sits on the next line when the label is in its own tag
        if not value and i + 1 < len(lines) and not _LABEL.match(lines[i + 1]):
            value = lines[i + 1].strip()
        found.setdefault(key, value)
    return found


class DewdropLibraryCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://dewdrop-library.online/"]
    language = "en"
    stories_path = "all-stories/"
    # story-page summary HTML, copied before the template's cleaner edits it
    _summary_html = ""

    def get_soup(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> BeautifulSoup:
        soup = super().get_soup(url, *args, **kwargs)
        node = soup.select_one(".story__summary")
        if node is not None:
            self._summary_html = str(node)
        return soup

    def parse_cards(self, soup: BeautifulSoup | Tag) -> list[SearchResult]:
        # Listing pages repeat some stories and include an empty placeholder
        # card; the template dedupes across pages but not within one page.
        out, seen = [], set()
        for r in super().parse_cards(soup):
            if not r.title or r.url in seen or r.url == self.home_url:
                continue
            seen.add(r.url)
            out.append(r)
        return out

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".chapter__support", ".chapter__footer"])
        # "TL: Hua" credit paragraph at the top of chapter bodies
        self.cleaner.bad_text_regex.add(r"^\s*TL:\s*[^\n]{1,40}$")
        # store promo paragraph (orange blockquote) at the end of some chapters
        self.cleaner.bad_text_regex.add(r"You can purchase (the )?complete translation")

    def read_novel_info(self) -> None:
        super().read_novel_info()
        soup = cast(BeautifulSoup, self.last_soup)
        summary = self._summary()
        labels = _labels(summary) if summary is not None else {}

        # Real author from the label block; never the WP translator account.
        self.novel_author = labels.get("author", "")

        raw_title = labels.get("raw title", "")
        if raw_title:
            self.alternative_titles = [raw_title]

        if summary is not None:
            for a in summary.select("a[href]"):
                host = urlparse(a["href"]).netloc.lower()
                for key, name in _SOURCE_HOSTS.items():
                    if key in host:
                        self.original_publisher = name
            self.novel_synopsis = self.cleaner.extract_contents(
                self._synopsis_only(summary)
            )

        accounts = [
            a.get_text(" ", strip=True)
            for a in soup.select(".story__identity-meta a.author")
        ]
        self.translators = list(dict.fromkeys(a for a in accounts if a))

    def _summary(self) -> Any:
        """A fresh copy of the story summary node, or None."""
        if self._summary_html:
            return BeautifulSoup(self._summary_html, "lxml").select_one(
                ".story__summary"
            )
        return cast(BeautifulSoup, self.last_soup).select_one(".story__summary")

    @staticmethod
    def _synopsis_only(summary: Any) -> Any:
        """Blurb only: no label block, source line, promo, rules or leading headings."""
        seen_blurb = False
        # labels sit in p, h5 or h6 depending on the novel; walk the top level
        for el in list(summary.find_all(recursive=False)):
            text = el.get_text(" ", strip=True)
            if (
                el.name == "hr"
                or _LABEL_BLOCK.match(text)
                or _PROMO.search(text)
                or el.find(
                    "a", href=re.compile(r"gongzicp|novelupdates", re.IGNORECASE)
                )
            ):
                el.decompose()
                continue
            if el.name in ("h1", "h2", "h3", "h4", "h5", "h6") and not seen_blurb:
                el.decompose()
                continue
            if text:
                seen_blurb = True
        return summary
