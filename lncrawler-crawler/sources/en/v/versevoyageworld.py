"""versevoyageworld.com (Verse Voyage) — English translations, Blogger.

One label = one novel ("BST - Chapter N"). Catalog, novel page, early-access
(Ko-fi) skipping and chapter bodies are shared in
``lncrawl.templates.blogger.BloggerKofiTemplate``. The site shows no author,
translator or tags, so none are set.
"""

import re
from typing import Any, ClassVar

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter
from lncrawl.templates.blogger import BloggerKofiTemplate

# Synopsis labels that follow the real blurb on the novel page.
_SYNOPSIS_CUT = re.compile(r"^\s*(Content Warnings|Metadata|Tags:)", re.IGNORECASE)


class VerseVoyageWorldCrawler(BloggerKofiTemplate):
    base_url: ClassVar[str | list[str]] = ["https://www.versevoyageworld.com/"]
    language = "en"

    # The "Get instant access to all the chapters now." footer is on every
    # chapter of the label, including the free ones with the full text, so it
    # is not an early-access lock here. The footer is dropped from the body.
    def _scan_entry(self, content: str) -> tuple[bool, str | None]:
        _, heading = super()._scan_entry(content)
        return False, heading

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for node in body.select("h2.chapter__title, .chapter__promo"):
            node.decompose()
        parts = [self.cleaner.extract_contents(body)]
        notes = soup.select_one("aside.chapter__footnotes")
        if notes is not None:
            for node in notes.select(".chapter__promo"):
                node.decompose()
            if notes.get_text(strip=True):
                parts.append(self.cleaner.extract_contents(notes))
        return "\n".join(parts)

    def parse_novel_extras(self, label: str) -> None:
        super().parse_novel_extras(label)
        if self.novel_synopsis:
            kept: list[Any] = []
            for line in self.novel_synopsis.split("\n"):
                if _SYNOPSIS_CUT.match(line):
                    break
                kept.append(line)
            self.novel_synopsis = "\n".join(kept).strip()
