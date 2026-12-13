"""Novelib (novelib.com) — English translations of Asian web novels.

Fictioneer WordPress theme. Catalog: ``/browse/`` (cards, ``/browse/page/N/``).
Story page: ``/story/<slug>/`` with every chapter row in the HTML; rows of
the premium tab (``_premium``, lock icon) are paid and skipped and counted.
Author and status come from ``.story-author-meta`` / ``.story-status-meta``;
the adult flag is the "Adult" genre pill. The synopsis is the blurb only:
the "Genre/Setting", "Keywords", character and "Read at" blocks that follow
it in the same element are cut before the base extracts it.
"""

import logging
import re
from collections.abc import Sequence
from typing import Any, ClassVar

from bs4 import BeautifulSoup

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
_RATING_TAGS = {"adult", "mature", "everyone", "teen", "18+"}
# First paragraph of the synopsis block that is not part of the blurb.
_SYNOPSIS_END = re.compile(
    r"^\s*(Genre/Setting|Keywords|Top \(|Bottom \(|Sub-Bottom|Recommended for|Key Quote|Read at|Tags?\s*:)",
    re.IGNORECASE,
)


def _is_keyword_line(text: str) -> bool:
    """True for an unlabeled tag list such as 'a、b, c、d'."""
    items = [x.strip() for x in re.split(r"[、,，]", text) if x.strip()]
    return (
        len(items) >= 3
        and all(len(x.split()) <= 6 for x in items)
        and not re.search(r"[.!?。！？…”\"]", text)
    )


def _strip_trailing_keywords(summary: BeautifulSoup) -> None:
    """Drop a 'a、b、c' keyword list that ends the blurb's last paragraph."""
    last = summary.find_all(True, recursive=False)
    if not last:
        return
    texts = last[-1].find_all(string=True)
    if not texts:
        return
    node = texts[-1]
    m = re.search(r"(?:^|[.!?。！？”\s])([^.!?。！？”]*、[^.!?。！？”]*)$", str(node))
    if m and _is_keyword_line(m.group(1)):
        node.replace_with(str(node)[: m.start(1)].rstrip())


class NovelibCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://novelib.com/"]
    language = "en"
    stories_path = "browse/"

    _story_page: BeautifulSoup | None = None

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".code-block", ".wordads-tag", ".jp-relatedposts"])

    def get_soup(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> BeautifulSoup:
        # The base parser fetches the novel page itself; hand it the page
        # already fetched and trimmed in read_novel_info.
        if self._story_page is not None and url == self.novel_url:
            return self._story_page
        return super().get_soup(url, *args, **kwargs)

    def read_novel_info(self) -> None:
        page = super().get_soup(self.novel_url)
        self._trim_synopsis(page)
        self._story_page = page
        try:
            super().read_novel_info()
        finally:
            self._story_page = None

        authors = [
            a.get_text(" ", strip=True)
            for a in page.select(".story-author-meta a.author-name")
        ]
        if authors:
            self.novel_author = ", ".join(dict.fromkeys(x for x in authors if x))

        status = self._parse_status(page)
        if status is not None:
            self.status = status

        pills = page.select(".story-genres a.tag-pill, .tag-group a.tag-pill")
        if any("_taxonomy-slug-adult" in (a.get("class") or []) for a in pills):
            self.is_adult = True
        self.novel_tags = [t for t in self.novel_tags if t.lower() not in _RATING_TAGS]

    @staticmethod
    def _parse_status(page: BeautifulSoup) -> NovelStatus | None:
        for el in page.select(".story-status-meta"):
            key = el.get_text(" ", strip=True).lower()
            if key in _STATUS:
                return _STATUS[key]
        return None

    @staticmethod
    def _trim_synopsis(page: BeautifulSoup) -> None:
        """Keep the blurb: drop the site blocks that follow it in the summary."""
        summary = page.select_one(".story__summary")
        if summary is None:
            return
        # the keyword block (.custom-story-tags) repeats tags already taken from the pills
        for junk in summary.select(
            ".code-block, .wordads-tag, .jp-relatedposts, .custom-story-tags, .tag-group, script, style"
        ):
            junk.decompose()
        children = summary.find_all(True, recursive=False)
        for i, child in enumerate(children):
            if _SYNOPSIS_END.search(child.get_text(" ", strip=True)):
                for rest in children[i:]:
                    rest.decompose()
                break
        # an unlabeled keyword line can still trail the blurb
        tail = summary.find_all(True, recursive=False)
        while tail and _is_keyword_line(tail[-1].get_text(" ", strip=True)):
            tail.pop().decompose()
        _strip_trailing_keywords(summary)
