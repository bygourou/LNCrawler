"""nightingale33song.blogspot.com (Nightingale) — English group translations, Blogger.

One label = one novel, and the labels are the real titles (sidebar of the home
page), so the catalog is the default label list. Chapters are the label feed
("Title Chapter N Part M"); bodies are ``div.post-body``. The site has no novel
index page, so only the title is set; no author, cover, synopsis or tags exist.
"""

from typing import Any, ClassVar

from lncrawl.models import Chapter
from lncrawl.templates.blogger import BloggerLabelTemplate


class NightingaleCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://nightingale33song.blogspot.com/"]
    language = "en"
    has_mtl = False
    body_selector = "div.post-body"

    def read_novel_info(self) -> None:
        super().read_novel_info()
        # Some posts are published twice under new URLs with the same title and
        # text (chapter 374 Parts 1-4 on the site). Keep the first post per title.
        self.chapters = dedupe_titles(self.chapters)


def dedupe_titles(chapters: Any) -> list[Chapter]:
    seen = set()
    kept: list[Chapter] = []
    for ch in chapters:
        if ch.title in seen:
            continue
        seen.add(ch.title)
        kept.append(
            Chapter(id=len(kept) + 1, title=ch.title, url=ch.url, volume=ch.volume)
        )
    return kept
