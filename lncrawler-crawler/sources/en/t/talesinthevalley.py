"""Tales in the Valley (talesinthevalley.com) - English web-fiction on Fictioneer.

Novel pages live at ``/story/<slug>/``, chapters at ``/chapter/<slug>/`` and
the paged listing at ``/stories/`` (default template paths). Chapter rows of
the ``_premium`` tab are paid (coin price shown on the row) and are skipped by
the template with a log line.

The only byline on the story page is a WordPress account (the uploader); no
separate author credit is shown, so the account goes to ``translators`` and
``novel_author`` stays empty rather than naming the uploader as the author.
The synopsis drops its "Novel Synopsis:" label and the "Other Stories You May
Like" widget.
"""

import logging
import re
from collections.abc import Sequence
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.models import SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

_SYNOPSIS_LABEL = re.compile(r"^\s*(novel\s+)?synopsis\s*:?\s*$", re.IGNORECASE)
_SYNOPSIS_PREFIX = re.compile(r"^\s*(novel\s+)?synopsis\s*:\s*", re.IGNORECASE)


class TalesInTheValleyCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://talesinthevalley.com/"]
    language = "en"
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

    def read_novel_info(self) -> None:
        super().read_novel_info()
        soup = cast(BeautifulSoup, self.last_soup)
        # The template took the WP account as the author; it is the uploader.
        accounts = [
            a.get_text(" ", strip=True)
            for a in soup.select(".story__identity-meta a.author")
        ]
        self.novel_author = ""
        self.translators = list(dict.fromkeys(a for a in accounts if a))
        summary = self._summary()
        if summary is not None:
            self.novel_synopsis = self.cleaner.extract_contents(
                self._synopsis_only(summary)
            )

    def _summary(self) -> Any:
        """A fresh copy of the story summary node, or None."""
        if self._summary_html:
            return BeautifulSoup(self._summary_html, "lxml").select_one(
                ".story__summary"
            )
        return cast(BeautifulSoup, self.last_soup).select_one(".story__summary")

    @staticmethod
    def _synopsis_only(summary: Any) -> Any:
        """Blurb only: drop the widget and the label, keep the text."""
        for el in summary.select(".related-stories-block, [class*=related-stories]"):
            el.decompose()
        for el in list(summary.find_all(recursive=False)):
            text = el.get_text(" ", strip=True)
            if _SYNOPSIS_LABEL.match(text) or (el.name == "p" and not text):
                el.decompose()
                continue
            # the blurb sometimes starts with "Synopsis: " in the same paragraph
            for s in el.find_all(string=True):
                if _SYNOPSIS_PREFIX.match(s):
                    s.replace_with(_SYNOPSIS_PREFIX.sub("", s, count=1))
                    break
        return summary
