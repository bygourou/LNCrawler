"""Panda Translations (panda-translations.com).

English translation group of Chinese web novels on the WordPress MangaStream
theme. Novels are listed at /series/ (popular order). Chapters are in
.eplister; the chapter text is in div.epcontent.entry-content.

Locked chapter rows are skipped by MangaStreamTLTemplate (see _row_locked
there). Measured on 14 sampled novels (every third card of the first two list
pages): 67 locked of 1971 chapters (3.4%); 3 of 14 novels have any locked rows.

Some unlocked chapters, typically the last free one before a paywall, carry a
"Dear Panda Reader" notice; those paragraphs are removed from the body.
"""

from typing import ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.mangastream import MangaStreamTLTemplate


class PandaTranslations(PassiveChallengeMixin, MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://panda-translations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        # WordPress embed card at the end of chapters, repeats the novel title.
        self.cleaner.bad_css.add("blockquote.wp-embedded-content")
        _tags = r"(?:<[^>]+>\s*)*"
        self.cleaner.bad_text_regex.update(
            {
                rf"^\s*{_tags}Dear Panda Reader~?\s*{_tags}$",
                rf"^\s*{_tags}Thank you for reading and supporting this series\. To help protect the work\b",
                rf"^\s*{_tags}If you would like to unlock the remaining chapters\b",
                rf"^\s*{_tags}Thank you again for your support, and happy reading~?\s*{_tags}$",
                rf"^\s*{_tags}How to Access Locked Chapters\s*{_tags}$",
            }
        )

    def select_chapter_body(self, soup: BeautifulSoup) -> Tag:
        return soup.select_one(
            "div.epcontent.entry-content"
        ) or super().select_chapter_body(soup)
