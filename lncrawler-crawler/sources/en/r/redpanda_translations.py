"""Redpanda Translations (redpanda-translations.com).

English translation group of Chinese web novels on the WordPress MangaStream
theme (sister site of Panda Translations). Novels are listed at /series/
(popular order). Chapters are in .eplister; the chapter text is inside
div.epcontent.entry-content > div.tts_content_wrapper_1.

Locked chapter rows (lock emoji, "[Locked]", "Protected:") are skipped by
MangaStreamTLTemplate. Measured on 11 sampled novels (every third card of the
first two list pages): 120 locked of 2896 chapters (4.1%). One audio-series
novel is mostly locked (120 of 150 chapters), its unlocked chapters are still
read.

Audio chapters open with an [ai_playlist] shortcode line, and text chapters
end with a Ko-fi footer line; both are removed from the body.
"""

from typing import ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.mangastream import MangaStreamTLTemplate


class RedpandaTranslations(PassiveChallengeMixin, MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://redpanda-translations.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        _tags = r"(?:<[^>]+>\s*)*"
        self.cleaner.bad_text_regex.update(
            {
                rf"^\s*{_tags}\[ai_playlist[^\]]*\]\s*{_tags}$",
                r"Subscribe Monthly on KoFi to Read More\. EPUB and PDF",
            }
        )

    def select_chapter_body(self, soup: BeautifulSoup) -> Tag:
        return soup.select_one(
            "div.tts_content_wrapper_1"
        ) or super().select_chapter_body(soup)
