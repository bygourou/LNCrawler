"""98Novels (98novels.com) — English translations on Fictioneer.

The site answers curl_cffi with an hcdn passive JS challenge (403 "Checking
your browser") on many requests, so the crawler is ``PassiveChallengeMixin``
plus ``FictioneerTemplate``: the mixin lets headless Chromium pass the
interstitial once and reuses its cookies. Interactive challenges are never
solved.

Stories live at ``/story/<slug>/``, the listing at ``/stories/``. The synopsis
opens with a label block (``Title:`` = raw Chinese title, ``Author:``,
``Total Chapters:``, ``Description:``): the labels are read into fields and the
rest is the blurb. ``Original Title:`` (raw Chinese/Japanese title) becomes an
alternative title; the WordPress byline account is recorded as the translator
since the real author is in the ``Author:`` label. Support boilerplate ("Support
me on Kofi", "(1Ch/Kofi)", "Novel Updates") is dropped. Story pages split
chapters into groups (e.g. "1. Prologue", "2. Smiling Gas"), which become
volumes. Chapter bodies carry AdSense slots, removed.
"""

import logging
import re
from collections.abc import Sequence
from html import escape
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

_KNOWN_LABELS = {
    "title",
    "original title",
    "raw title",
    "author",
    "translator",
    "total chapters",
    "total chapter",
    "status in coo",
    "description",
}
_LABEL = re.compile(r"^\s*([A-Za-z][A-Za-z ]{0,30}?)\s*[:：]\s*(.*)$")
_BOILERPLATE = re.compile(
    r"ko-?fi|patreon|support me|^novel updates$|^\(\d+\s*ch|^summary:?$", re.IGNORECASE
)
_BLANK = re.compile(r"^[\s\-–—]*$")


class NovelsCrawler98(PassiveChallengeMixin, FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://98novels.com/"]
    language = "en"
    _has_thumbnail = False

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".adsbygoogle", "[class*='code-block']"])

    def get_soup(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> BeautifulSoup:
        soup = super().get_soup(url, *args, **kwargs)
        if url == getattr(self, "novel_url", None):
            self._has_thumbnail = soup.select_one(".story__thumbnail") is not None
        return soup

    def _split_summary(self) -> tuple[Any, ...]:
        """Return ({lowercase label: value}, [blurb paragraphs])."""
        html = getattr(self, "summary_html", "")
        if not html:
            return {}, []
        soup = self.make_soup(html)
        lines = [x.strip() for x in soup.get_text("\n", strip=True).split("\n")]
        lines = [x for x in lines if x]
        labels: dict[str, str] = {}
        blurb: list[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            i += 1
            m = _LABEL.match(line)
            if m and m.group(1).strip().lower() in _KNOWN_LABELS:
                key = m.group(1).strip().lower()
                value = m.group(2).strip()
                # the value sits on the next line when the label has its own tag
                if (
                    not value
                    and key != "description"
                    and i < len(lines)
                    and not _LABEL.match(lines[i])
                ):
                    value = lines[i]
                    i += 1
                if key == "description":
                    if value:
                        blurb.append(value)
                    continue
                labels.setdefault(key, value)
            elif _BOILERPLATE.search(line) or _BLANK.match(line):
                continue
            else:
                blurb.append(line)
        return labels, blurb

    def read_novel_info(self) -> None:
        super().read_novel_info()

        # the template takes the byline; dewdroptl leaves it empty
        byline = self.novel_author or ""
        labels, blurb = self._split_summary()

        self.novel_author = labels.get("author", "")
        if byline and byline != self.novel_author:
            self.translators = [byline]

        for key in ("title", "original title", "raw title"):
            alt = labels.get(key, "").strip()
            if alt and alt != self.novel_title and alt not in self.alternative_titles:
                self.alternative_titles.append(alt)

        if getattr(self, "summary_html", ""):
            self.novel_synopsis = "".join(f"<p>{escape(p)}</p>" for p in blurb)

        # without a story thumbnail the template falls back to og:image, which
        # is the site header graphic
        if not self._has_thumbnail:
            self.novel_cover = None
