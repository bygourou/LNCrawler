"""OssanTL (ossantl.my.id).

English translation group of Chinese web novels, WordPress MangaStream theme
with the stock markup. Novels are listed at /series/ (browsed by popularity);
chapters are listed in .eplister. Genres and tags are in the article's info
block; the sidebar genre menu is excluded.
"""

from typing import ClassVar

from lncrawl.templates.mangastream import MangaStreamTLTemplate


class OssanTL(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url: ClassVar[str | list[str]] = ["https://ossantl.my.id/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        # Per-chapter boilerplate lines added by the translator.
        # Paragraph text still carries inline tags (<em><strong>...), so the
        # patterns allow optional tags around the anchored phrase.
        _tags = r"(?:<[^>]+>\s*)*"
        self.cleaner.bad_text_regex.update(
            {
                rf"^\s*{_tags}Thanks, and enjoy the chapter\s*{_tags}$",
                rf"^\s*{_tags}Translator (&|&amp;|and) Proofreader: OssanTL\s*{_tags}$",
                rf"^\s*{_tags}If you like my work, you can Support me on Ko-Fi or SociaBuzz\s*\.?\s*{_tags}$",
                rf"^\s*{_tags}Any amount will be appreciated\s*{_tags}$",
                rf"^\s*{_tags}You can support me by becoming a member\. Activate it directly on the Membership Status page.*$",
            }
        )
