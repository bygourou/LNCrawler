"""Two Moons Library (twomoonslibrary.com) — English translations of Korean BL.

Fictioneer theme, but with its own markup in places, so ``read_novel_info`` is
overridden:

- Stories live at ``/stories/<slug>/`` (not ``/story/``).
- Title: ``h1.story__title`` (there is no ``story__identity-title``).
- Author: ``.story__author a``; cover: ``img.story__cover``;
  blurb: ``.story__synopsis`` (not ``.story__summary``).
- Chapters are one ``.chapter-group`` with ``li.chapter-group__heading`` rows
  ("Volume N") between the chapter rows, so volumes are read in document order.
- Each chapter row carries the title plus an ``<time>`` and a word count; only
  the ``.chapter-group__list-item-title`` text is used as the chapter title.

The synopsis's labelled metadata (``Background/Genre:``, ``Work Keywords:``,
setting/keyword sections, update schedule) repeats the tags and is dropped; a
label inside a blurb paragraph cuts that paragraph from the label on. Character
profiles and the blurb stay.
"""

import logging
import re
from typing import ClassVar, cast
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hiatus": NovelStatus.hiatus,
}
_LOCKED_ROW = re.compile(r"(^|\s)_(password|premium|private)(\s|$)")
_UNRELEASED_ROW = re.compile(r"(^|\s)_(scheduled|future|draft)(\s|$)")
_META_LABEL = re.compile(r"background|genre|setting|keyword", re.IGNORECASE)
# a block that opens with a metadata label: "Work Keywords: ...", "• Genre: ..."
_BLOCK_LABEL = re.compile(
    r"^[^\w]*(?:background|genre|keywords?|setting)[^:]{0,40}:", re.IGNORECASE
)
_SCHEDULE = re.compile(r"^[^\w]*(?:update|release) schedule", re.IGNORECASE)
_STORY_HREF = re.compile(r"/stories/[^/?#]+/?$")
# country-of-origin labels that the site files under genre taxonomy (e.g. KR)
_ORIGIN_TAGS = {"kr", "cn", "jp", "tw"}
# zero-width and word-joiner characters the site inserts into some titles
_INVISIBLE = re.compile(r"[\u200b-‍⁠-⁤﻿]")


class TwoMoonsLibraryCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://twomoonslibrary.com/"]
    language = "en"

    stories_path = "stories/"

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        # Private stories redirect anonymous requests to the WordPress login page.
        if soup.select_one("form#loginform"):
            raise LNException(
                f"Private story: requires login (not readable anonymously): {self.novel_url}"
            )
        title = soup.select_one("h1.story__title")
        if not title:
            raise LNException(f"Not a Two Moons Library story page: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        authors = [a.get_text(" ", strip=True) for a in soup.select(".story__author a")]
        self.novel_author = ", ".join(dict.fromkeys(a for a in authors if a))

        cover = soup.select_one("img.story__cover")
        if cover is not None:
            self.novel_cover = self.image_url(cover)
        if not self.novel_cover:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                self.novel_cover = self.absolute_url(og["content"])

        synopsis = soup.select_one(".story__synopsis")
        if synopsis:
            self.novel_synopsis = self._synopsis_html(synopsis)

        self.novel_tags = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select(".story-tags a")
                if a.get_text(strip=True)
                and a.get_text(strip=True).lower() not in _ORIGIN_TAGS
            )
        )

        status = soup.select_one(".story__status")
        if status:
            self.status = _STATUS.get(
                status.get_text(" ", strip=True).lower(), NovelStatus.unknown
            )

        rating = soup.select_one(".story__rating")
        if rating and rating.get_text(" ", strip=True).lower() in ("adult", "mature"):
            self.is_adult = True

        self.parse_volumes(soup)

    def search_novel(self, query: str) -> list[SearchResult]:
        # The search page is a grid of ``a.cover-card`` links to stories and
        # chapters mixed together; keep only the story links of the first page.
        soup = self.get_soup(
            f"{self.home_url}?s={quote_plus(query)}&post_type=fcn_story"
        )
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a.cover-card[href]"):
            if not _STORY_HREF.search(str(a["href"])):
                continue
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)
            title_el = a.select_one(".cover-card__title")
            title = (title_el or a).get_text(" ", strip=True)
            results.append(SearchResult(title=title, url=url, info="", cover=None))
        return results[:50]

    # -- helpers ------------------------------------------------------- #

    def _synopsis_html(self, container: Tag) -> str:
        """Blurb without the keyword/setting blocks and the update schedule."""
        root = (
            self.make_soup(str(container)).select_one(".story__synopsis") or container
        )
        # the blurb sits in div.story__content; flatten it so headings are siblings
        for wrap in root.select("div.story__content"):
            wrap.unwrap()
        drop = False
        for el in list(root.children):
            if not isinstance(el, Tag):
                continue
            text = el.get_text(" ", strip=True)
            if el.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                label = text.strip(" ❣︎:").lower()
                drop = bool(_META_LABEL.search(label))
                if drop or label == "synopsis":
                    el.decompose()
                continue
            if drop:
                el.decompose()
                continue
            if _SCHEDULE.match(text) or _BLOCK_LABEL.match(text):
                el.decompose()
                continue
            label = cast(
                Tag,
                next(
                    (
                        s
                        for s in el.select("strong, b")
                        if s.get_text(" ", strip=True).endswith(":")
                        and _META_LABEL.search(s.get_text(" ", strip=True))
                    ),
                    None,
                ),
            )
            if label is None:
                continue
            if text.startswith(label.get_text(" ", strip=True)):
                el.decompose()
                continue
            # label inside a blurb paragraph: cut from the label to the end
            for node in [label, *list(label.next_siblings)]:
                node.extract()
            while el.contents and (
                getattr(el.contents[-1], "name", None) == "br"
                or not str(el.contents[-1]).strip()
            ):
                el.contents[-1].extract()
        return self.cleaner.extract_contents(root)

    def parse_volumes(self, soup: BeautifulSoup) -> None:
        """Walk the chapter list in document order; each "Volume N" heading opens a volume."""
        heading_title: str | None = None
        need_volume = True
        seen = set()
        locked = 0
        current_vol: int | None = None

        for li in soup.select(
            ".chapter-group li.chapter-group__heading, "
            ".chapter-group li.chapter-group__list-item"
        ):
            if "chapter-group__heading" in (li.get("class") or []):
                heading_title = li.get_text(" ", strip=True)
                need_volume = True
                continue

            classes = " ".join(li.get("class") or [])
            if _UNRELEASED_ROW.search(classes):
                continue
            a = li.select_one("a.chapter-group__list-item-link[href]")
            if not a:
                continue
            if _LOCKED_ROW.search(classes) or li.select_one(".fa-lock"):
                locked += 1
                continue
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)

            if need_volume or current_vol is None:
                current_vol = len(self.volumes) + 1
                self.volumes.append(Volume(id=current_vol, title=heading_title or ""))
                need_volume = False

            title_el = a.select_one(".chapter-group__list-item-title")
            title = _INVISIBLE.sub("", (title_el or a).get_text(" ", strip=True))
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=title,
                    url=url,
                    volume=current_vol,
                )
            )

        if len(self.volumes) == 1:
            self.volumes[0].title = ""
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
