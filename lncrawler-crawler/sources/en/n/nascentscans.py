"""Nascent Scans (nascentscans.com).

English site, WordPress MangaStream theme (Family B markup): novels at
/series/<slug>/, chapter list in .eplister, body in .entry-content. Genres are
/genre/ links of the info block; the site shows no writer or translator
credit. Coin-locked chapters (.coin-price-pill) are skipped and counted by the
shared base.

Two site quirks handled here:
- the chapter list opens with two marker rows (tseplsfrst / tseplslst) that
  repeat the first and latest chapters; the full list follows, newest first;
- the synopsis carries the free-unlock schedule line, separator lines and a
  "Content Tags:" block (tags already in the info block) before the blurb.
"""

import logging
import re
from collections.abc import Generator
from typing import ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

_MARKER_CLASSES = {"tseplsfrst", "tseplslst"}
_LOCK_SELECTOR = ".coin-price-pill, img[alt=Locked], .fa-lock"
_SCHEDULE_RE = re.compile(r"^\d+\s+(free\s+)?unlocks?\s+every\b", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"^[*\-_=~\s]+$")
_TAGS_LINE_RE = re.compile(r"^content tags\s*:", re.IGNORECASE)
_NUM_RE = re.compile(r"\d+")


def _chapter_number(li: Tag) -> int | None:
    """Chapter number from the row's number label, else its first number in the title."""
    for el in (li.select_one(".epl-num"), li.select_one(".epl-title")):
        m = _NUM_RE.search(el.get_text(" ", strip=True)) if el is not None else None
        if m:
            return int(m.group())
    return None


class NascentScansCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://nascentscans.com/"]
    language = "en"

    def parse_summary(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(".entry-content")
        if isinstance(tag, Tag):
            cut = False
            for child in list(tag.find_all(recursive=False)):
                text = " ".join(child.get_text(" ", strip=True).split())
                if cut or _TAGS_LINE_RE.match(text):
                    cut = True
                    child.decompose()
                elif _SCHEDULE_RE.match(text) or _SEPARATOR_RE.match(text):
                    child.decompose()
        return super().parse_summary(soup)

    def select_chapter_tags(self, parent: Tag) -> Generator[Tag]:
        rows = [li for li in parent.select(".eplister li") if li.select_one("a[href]")]
        markers = [li for li in rows if _MARKER_CLASSES & set(li.get("class") or [])]
        assert markers is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        assert markers is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        body = [li for li in rows if not _MARKER_CLASSES & set(li.get("class") or [])]
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if not body:
            return
        # The full list is newest first and ends with chapter 1, which is also
        # the first marker's link. Fall back to newest first when no marker exists.
        newest_first = True
        if markers:
            first_href = cast(Tag, markers[0].select_one("a[href]"))["href"]
            newest_first = (
                cast(Tag, body[-1].select_one("a[href]"))["href"] == first_href
            )
        ordered = list(reversed(body)) if newest_first else list(body)
        # Stable sort by chapter number: a stray row out of order (same number,
        # different slug) lands next to its number; equal numbers keep site order.
        nums = [_chapter_number(li) for li in ordered]
        if all(n is not None for n in nums):
            ordered = [
                li
                for _, li in sorted(zip(nums, ordered), key=lambda p: cast(int, p[0]))
            ]

        seen = set()
        locked = 0
        for li in ordered:
            link = cast(Tag, li.select_one("a[href]"))
            url = self.absolute_url(link["href"])
            if url in seen:
                continue
            seen.add(url)
            if li.select_one(_LOCK_SELECTOR):
                locked += 1
                continue
            yield link
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
