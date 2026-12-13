"""Blleattl (blleattl.site) - Fictioneer theme.

``/stories/`` and ``/library/`` are 404 on this site, so browse uses the
WP REST type ``fcn_story`` (one or more pages of stories). Chapter rows
with a lock marker are skipped by the base template.
Chapter titles "<story> ch12" become "Chapter 12" and "ch32.1" becomes
"Chapter 32.1"; "Views: N" counter lines are removed from bodies. The synopsis is kept as plain paragraphs, and the
site's own account name is not used as the author.
"""

import re
from typing import ClassVar
from urllib.parse import urlparse

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter
from lncrawl.templates.fictioneer import FictioneerTemplate

_CH = re.compile(r"\bch(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_VIEWS = re.compile(r"^Views:\s*[\d,]+$")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


class BlleattlCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://blleattl.site/"]
    language = "en"
    has_mtl = False
    # story list comes from the WP REST fcn_story collection (see the template)
    rest_story_catalog = True

    def read_novel_info(self) -> None:
        super().read_novel_info()
        # an author equal to the site's account name (the domain label) is not a real author
        label = _norm((urlparse(self.home_url).hostname or "").split(".")[0])
        author = _norm(self.novel_author or "")
        if len(author) >= 5 and label.startswith(author):
            self.novel_author = ""
        if self.novel_synopsis and "<" in self.novel_synopsis:
            soup = self.make_soup(self.novel_synopsis)
            self.novel_synopsis = "\n".join(
                t for t in (p.get_text(" ", strip=True) for p in soup.select("p")) if t
            )
        for ch in self.chapters:
            m = _CH.search(ch.title or "")
            if m:
                whole, _, frac = m.group(1).partition(".")
                ch.title = f"Chapter {int(whole)}" + (f".{frac}" if frac else "")

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        body = self.make_soup(html).body
        if body is None:
            raise LNException(f"no chapter body for {chapter.url}")
        for el in list(body.find_all(["p", "div", "span"])):
            if not el.find(["p", "div"]) and _VIEWS.match(el.get_text(" ", strip=True)):
                el.decompose()
        return self.cleaner.extract_contents(body)
