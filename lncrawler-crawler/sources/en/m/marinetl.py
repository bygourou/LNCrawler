"""MarineTL (marinetl.xyz) — English web novels (cultivation, xianxia).

WP Fictioneer child theme. The REST API answers 401 (rest_insufficient_permission),
so everything comes from HTML. The host sometimes answers 403 "Checking your
browser" (server: hcdn); the PassiveChallengeMixin passes it in a headless browser.

- Stories at ``/story/<slug>/``, listing at ``/stories/``.
- Chapter rows ``li._password`` (about 5% of rows) are password-protected and
  skipped and counted by the template.
- Chapter titles are like "<novel> C01" and "<novel> C287 (Jan 18th)"; they are
  reduced to the chapter label ("C01", "C287").
- Each chapter body carries ``div.marinetl-chapter-ad`` blocks, removed here.
- No author is shown on the story page, so ``novel_author`` stays empty.
"""

import re
from typing import ClassVar

from bs4 import BeautifulSoup

from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.fictioneer import FictioneerTemplate

# "<novel name> C287 (Jan 18th)" -> "C287"
_CHAPTER_LABEL = re.compile(r"^.*?\b(C\d+)\s*(?:\([^)]*\))?$")


class MarineTLCrawler(PassiveChallengeMixin, FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://marinetl.xyz/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.add(".marinetl-chapter-ad")

    def parse_chapter_groups(self, soup: BeautifulSoup) -> None:
        super().parse_chapter_groups(soup)
        for chapter in self.chapters:
            m = _CHAPTER_LABEL.match(chapter.title or "")
            if m:
                chapter.title = m.group(1)
