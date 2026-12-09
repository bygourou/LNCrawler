# -*- coding: utf-8 -*-
"""yourhiddenpoem.blogspot.com (Your Hidden Poem) — English translations, Blogger.

One label = one novel, and the labels are the real titles, so the catalog is
the default label list. Post titles are short codes ("VWB 149"), kept as
chapter titles. Bodies are ``div.post-body``. The
site has no novel index page, so only the title is set.
"""
import re

from lncrawl.models import Chapter
from lncrawl.templates.blogger import BloggerLabelTemplate

# "END" may follow the chapter code on the first line, e.g. "THR 65 END".
_END_SUFFIX = re.compile(r"\s+END$", re.IGNORECASE)


def _key(text: str) -> str:
    return re.sub(r"\W", "", text).lower()


class YourHiddenPoemCrawler(BloggerLabelTemplate):
    base_url = ["https://yourhiddenpoem.blogspot.com/"]
    language = "en"
    is_disabled = True
    has_mtl = True
    disable_reason = "Fan machine-translated content: the disclaimer says all works are fan MTL, not the official version; intentionally excluded"
    body_selector = "div.post-body"

    def initialize(self) -> None:
        super().initialize()
        # Nav line ("← Previous Index Next →").
        self.cleaner.bad_text_regex.add(r"^\W*(←\s*Previous\s*)?Index\s*Next\s*→\W*$")

    def download_chapter_body(self, chapter: Chapter) -> str:
        body = super().download_chapter_body(chapter)
        return self._drop_code_line(body, chapter.title or "")

    def _drop_code_line(self, body: str, title: str) -> str:
        """Drop the first paragraph when it is the chapter code repeated in the body
        ("THR 65", optionally followed by "END"), i.e. it equals the chapter title.
        Other lines, such as a poem line "MI 6", are kept."""
        key = _key(title)
        if not key:
            return body
        soup = self.make_soup(body)
        # Skip image-only paragraphs (the banner image comes first on these pages).
        first = next((p for p in soup.find_all("p") if p.get_text(strip=True)), None)
        if first is None:
            return body
        if _key(_END_SUFFIX.sub("", first.get_text(" ", strip=True))) != key:
            return body
        first.decompose()
        return "".join(str(p) for p in soup.find_all("p"))
