"""Fly on the Walls (flyonthewalls.blog) — English translations of Korean BL novels.

Fictioneer WordPress theme. The catalog is the WP REST ``fcn_story`` collection
(the homepage shows only a slice). Story page: ``/story/<slug>/``. The author is
the byline the page shows (a WordPress account name); an explicit "Author:"
line in the blurb overrides it. Rows with ``_premium`` / ``_password`` / a lock
icon are skipped and counted; the scheduled ``_future`` rows are skipped by the
base. The rating span on the story page sets ``is_adult``.
"""

import logging
import re
from collections.abc import Sequence
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from lncrawl.models import NovelStatus
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hiatus": NovelStatus.hiatus,
}
# Rating and warning labels that appear among the genre pills.
_RATING_TAGS = {"adult", "mature", "18+"}
_ADULT_RATINGS = {"adult", "mature"}
_AUTHOR_LINE = re.compile(
    r"^\s*(?:Original\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE | re.MULTILINE
)
# A labelled metadata line in the blurb ("Tags:", "Background/Genre:",
# "Story Keywords:"). It and everything after it is site metadata.
_LABEL = re.compile(
    r"^\s*(?:Background\s*/\s*)?(?:Story\s+)?(?:Genre|Keywords?|Tags?|Setting)\s*[:：]",
    re.IGNORECASE | re.MULTILINE,
)


def _is_keyword_line(text: str) -> bool:
    """True for an unlabeled tag list such as 'a、b, c、d'."""
    items = [x.strip() for x in re.split(r"[、,，]", text) if x.strip()]
    return (
        len(items) >= 3
        and all(len(x.split()) <= 6 for x in items)
        and not re.search(r"[.!?。！？…”\"]", text)
    )


def _cut_at_label(summary: Tag) -> None:
    """Remove the first labelled metadata line and everything after it."""
    for s in summary.find_all(string=True):
        m = _LABEL.search(str(s))
        if not m:
            continue
        head = re.sub(r"[\s∞⋆*~=_·•-]+$", "", str(s)[: m.start()])
        text_node = NavigableString(head)
        s.replace_with(text_node)
        walk: Tag | NavigableString | None = text_node
        while walk is not None and walk is not summary:
            for sib in list(walk.next_siblings):
                sib.extract()
            walk = walk.parent
        return


class FlyOnTheWallsCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://flyonthewalls.blog/"]
    language = "en"
    stories_path = ""
    # The homepage lists only a slice of the catalog; the REST collection has all.
    rest_story_catalog = True

    _story_page: BeautifulSoup | None = None

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".jp-relatedposts", ".wordads-tag"])

    def get_soup(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> BeautifulSoup:
        # The base parser fetches the novel page itself; reuse the page
        # already fetched in read_novel_info instead of a second request.
        if self._story_page is not None and url == self.novel_url:
            return self._story_page
        return super().get_soup(url, *args, **kwargs)

    @staticmethod
    def _trim_synopsis(page: BeautifulSoup) -> None:
        summary = page.select_one(".story__summary")
        if summary is None:
            return
        for junk in summary.select(
            ".jp-relatedposts, .wordads-tag, .code-block, script, style"
        ):
            junk.decompose()
        _cut_at_label(summary)
        # drop trailing divider paragraphs such as "∞ ∞ ∞"
        tail = summary.find_all(True, recursive=False)
        while tail and re.fullmatch(
            r"[\s∞⋆*~=_·•\-]*", tail[-1].get_text("", strip=True)
        ):
            tail.pop().decompose()
        tail = summary.find_all(True, recursive=False)
        while tail and _is_keyword_line(tail[-1].get_text(" ", strip=True)):
            tail.pop().decompose()

    def read_novel_info(self) -> None:
        page = super().get_soup(self.novel_url)
        self._trim_synopsis(page)
        self._story_page = page
        try:
            super().read_novel_info()
        finally:
            self._story_page = None

        # A blurb "Author:" line, when present, names the author; otherwise the
        # byline the base read stays.
        summary = page.select_one(".story__summary")
        if summary:
            m = _AUTHOR_LINE.search(summary.get_text("\n", strip=True))
            if m:
                self.novel_author = m.group(1).strip()

        for rating in page.select(".story__rating"):
            if rating.get_text(" ", strip=True).lower() in _ADULT_RATINGS:
                self.is_adult = True

        self.novel_tags = [t for t in self.novel_tags if t.lower() not in _RATING_TAGS]

        status = self._parse_status(page)
        if status is not None:
            self.status = status

    @staticmethod
    def _parse_status(page: BeautifulSoup) -> NovelStatus | None:
        for el in page.select(".story__status, .story__meta-item"):
            key = el.get_text(" ", strip=True).lower()
            if key in _STATUS:
                return _STATUS[key]
        return None
