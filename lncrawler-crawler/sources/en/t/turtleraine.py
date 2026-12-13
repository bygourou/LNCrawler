"""Turtle Raine (turtleraine.com) - human English translations on Fictioneer.

Novel pages live at ``/story/<slug>/``. ``/stories/`` redirects to the
homepage, so the catalogue comes from the WP REST listing
(``wp-json/wp/v2/fcn_story``); the homepage pages are the fallback.

The story synopsis opens with a label block (``Raw Title:``, ``Author:``,
``Raw Link:``, ``Chapters:``) that holds the real author, the raw title and the
raw-source link. The WordPress account on the page is the translator (the
copyright notice names the translator as "Translations by ..."). The label
block is removed from the synopsis, and so are the translator notes that
follow the blurb (after the first separator).
"""

import logging
import re
from collections.abc import Sequence
from html import unescape
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.models import SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

# "Key: value" lines; a colon followed by "//" is a URL, not a label.
_LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z ()/-]{1,30}?)\s*[:：](?!//)\s*(.*)$")
_META_LABEL = re.compile(
    r"^\s*(raw title|author|raw link|original link|chapters?|total chapters?)\s*:",
    re.IGNORECASE,
)
_SYNOPSIS_LABEL = re.compile(r"^\s*synopsis\s*:?\s*$", re.IGNORECASE)
_TRANSLATED_BY = re.compile(r"Translations? by\s+([^.\n]+)", re.IGNORECASE)
_SOURCE_HOSTS = {"jjwxc": "JJWXC"}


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
        # value may sit on the next line when the label is in its own tag
        if not value and i + 1 < len(lines) and not _LABEL.match(lines[i + 1]):
            value = lines[i + 1].strip()
        found.setdefault(key, value)
    return found


class TurtleRaineCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://turtleraine.com/"]
    language = "en"
    stories_path = ""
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

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(
            [
                ".sharedaddy",
                ".sd-block",
                ".jetpack-likes-widget-wrapper",
                ".chapter__support",
                ".chapter__footer",
            ]
        )

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # The homepage pages repeat each other (about 16 stories in total) -> list[SearchResult] -> list[SearchResult];
        # the WP API lists every story, 100 per request.
        results: list[SearchResult] = []
        seen: set[str] = set()
        try:
            for page in range(1, 6):
                url = (
                    f"{self.home_url}wp-json/wp/v2/fcn_story"
                    f"?per_page=100&page={page}&_fields=link,title"
                )
                data = self.get_json(url)
                if not isinstance(data, list) or not data:
                    break
                for item in data:
                    link = item.get("link") or ""
                    title = (item.get("title") or {}).get("rendered", "")
                    title = unescape(title).strip()
                    if link and title and link not in seen:
                        seen.add(link)
                        results.append(SearchResult(title=title, url=link))
                if len(data) < 100:
                    break
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.debug("wp-json listing failed: %s", e)
        if not results:
            return super().browse_novels(offset, limit)
        return results[offset : offset + limit]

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
        summary = self._summary()
        labels = _labels(summary) if summary is not None else {}

        # Real author from the label block; never the WP account.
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

        notice = soup.select_one(".story__copyright-notice")
        m = _TRANSLATED_BY.search(notice.get_text(" ", strip=True)) if notice else None
        if m:
            self.translators = [m.group(1).strip()]
        else:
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
        """Blurb only: no label block, heading, share widgets or translator notes."""
        for el in summary.select(
            ".sharedaddy, .sd-block, .jetpack-likes-widget-wrapper"
        ):
            el.decompose()
        kept, cut = False, False
        for el in list(summary.find_all(recursive=False)):
            if cut:
                el.decompose()
                continue
            text = el.get_text(" ", strip=True)
            if el.name == "hr":
                # the first separator after the blurb starts the translator notes
                cut = kept
                el.decompose()
                continue
            if (
                el.name == "blockquote"
                or _SYNOPSIS_LABEL.match(text)
                or _META_LABEL.match(text)
            ):
                el.decompose()
                continue
            if text:
                kept = True
        return summary
