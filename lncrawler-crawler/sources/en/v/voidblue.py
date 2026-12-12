"""VOID BLUE (voidblue.com) — English translations by the Void Blue and Voyager groups.

Fictioneer theme. The novel list is the home page (``/page/N/``); only the
story cards (``li#story-card-<id>``) are read, not the "latest chapters" links
on the same page. The author line on a story is the translation group, so it
is recorded as translator when the blurb names no author. Locked (Patreon)
and scheduled chapters are skipped by the template. A lock emoji in a chapter
title is only a badge, so it is removed.
"""

import re
from typing import ClassVar

from bs4 import BeautifulSoup

from lncrawl.templates.fictioneer import FictioneerTemplate

_AUTHOR_LINE = re.compile(
    r"^\s*(?:Original\s+)?Author\s*[:：]", re.IGNORECASE | re.MULTILINE
)
_LOCK_BADGE = re.compile(r"\s*🔒\s*")


class VoidBlueCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://voidblue.com/"]
    language = "en"
    stories_path = ""
    # /page/N/ repeats the same 10 cards: the story list comes from the REST catalog
    rest_story_catalog = True

    def read_novel_info(self) -> None:
        super().read_novel_info()

        summary = getattr(self, "summary_html", None) or ""
        text = BeautifulSoup(summary, "lxml").get_text("\n", strip=True)
        if self.novel_author and not _AUTHOR_LINE.search(text):
            self.translators = [
                t.strip() for t in self.novel_author.split(",") if t.strip()
            ]
            self.novel_author = ""

        for chapter in self.chapters:
            chapter.title = _LOCK_BADGE.sub(" ", chapter.title).strip()
