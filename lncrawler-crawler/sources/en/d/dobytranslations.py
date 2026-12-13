"""Doby Translations (dobytranslations.com).

WordPress MangaStream theme (Family B markup), the same markup as dobynovels.com:
novels at /series/<slug>/, chapter list in .eplister, body in .entry-content. The
catalog is /series/ (paged with ?page=N). Coin-locked chapters (.coin-price-pill) are
skipped and counted by the shared base.

Measured 2026-12-07 on the whole catalog (401 novels with chapters, 84,968 chapters):
30,294 chapters locked (35.7 percent). 182 novels were at least 80 percent free and
140 had no locked chapter.

The chapter list opens with two marker rows (tseplsfrst / tseplslst) that
repeat the first and latest chapters; the full list follows, newest first.
"""

import copy
import logging
import re
from collections.abc import Generator, Iterable
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.models import Chapter, Volume
from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

_MARKER_CLASSES = {"tseplsfrst", "tseplslst"}
_LOCK_SELECTOR = ".coin-price-pill, img[alt=Locked], .fa-lock"
_NUM_RE = re.compile(r"\d+")
_BARE_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
#: blurb paragraphs after which the site lists metadata (reading guide, content tags, ...)
_SYNOPSIS_STOP_RE = re.compile(
    r"^(reading guide|content tags|one-line summary|theme)\s*:", re.IGNORECASE
)
_CONTENT_TAGS_RE = re.compile(r"^content tags\s*:\s*", re.IGNORECASE)
#: ad slots and the prev / all / next chapter bars inside the chapter container
_BODY_JUNK_CSS = [".code-block", ".kln", ".bottomnav", ".naveps", ".navimedia"]


def _chapter_number(li: Tag) -> int | None:
    """Chapter number from the row's number label, else its first number in the title."""
    for el in (li.select_one(".epl-num"), li.select_one(".epl-title")):
        m = _NUM_RE.search(el.get_text(" ", strip=True)) if el is not None else None
        if m:
            return int(m.group())
    return None


class DobyTranslationsCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://dobytranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(_BODY_JUNK_CSS)

    def parse_chapter_item(self, tag: Tag, id: int, vol: Volume | None) -> Chapter:
        chapter = super().parse_chapter_item(tag, id, vol)
        # The row reads "<novel title> 114": after the novel name is stripped only
        # the number is left. Label it the way the chapter body heading does.
        title = (chapter.title or "").strip()
        if _BARE_NUMBER_RE.fullmatch(title):
            chapter.title = f"Chapter {title}"
        return chapter

    def parse_summary(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(".entry-content")
        if not isinstance(tag, Tag):
            return ""
        # Work on a copy: parse_genres reads the content tags from the same block.
        tag = copy.copy(tag)
        cut = False
        for el in tag.find_all(recursive=False):
            if not cut and _SYNOPSIS_STOP_RE.match(el.get_text(" ", strip=True)):
                cut = True
            if cut:
                el.decompose()
        return self.cleaner.extract_contents(tag)

    def parse_genres(self, soup: BeautifulSoup) -> Iterable[str]:
        yield from super().parse_genres(soup)
        yield from self._content_tags(soup)

    @staticmethod
    def _content_tags(soup: BeautifulSoup) -> Generator[Any]:
        """Content tags line of the blurb ("Content Tags: A | B | C")."""
        tag = soup.select_one(".entry-content")
        if not isinstance(tag, Tag):
            return
        for el in tag.find_all(recursive=False):
            text = el.get_text(" ", strip=True)
            if _CONTENT_TAGS_RE.match(text):
                for part in _CONTENT_TAGS_RE.sub("", text).split("|"):
                    part = part.strip(" .;")
                    if part:
                        yield part
                return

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
