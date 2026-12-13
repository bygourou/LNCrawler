"""BLReads (blreads.tech) - Fictioneer theme.

Default Fictioneer layout (``/stories/``). Browse comes from the template.
Scheduled rows are skipped by the base template.
"""

import re
from typing import ClassVar
from urllib.parse import urlparse

from lncrawl.models import Chapter
from lncrawl.templates.fictioneer import FictioneerTemplate

_TAGS = re.compile(r"\s*\[[^\]]*\]")
_PREFIX = re.compile(
    r"^(?:translated_)|^[A-Za-z]{2,6}\s*[–—-]\s*(?=Chapter)|^[A-Za-z]{2,6}\s+(?=Chapter\s*\d)"
)
_RATING = re.compile(r"^\d(?:\.\d)?/5\b")
_RATE_PROMPT = re.compile(r"^Rate this Story\b", re.IGNORECASE)
_CODE_SUFFIX = re.compile(r"\s+(?:C\d{3}|Ch\.\s*\d+)$")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


_DATE = re.compile(r"^[A-Z][a-z]+ \d{1,2}, \d{4}")
_WATERMARK = re.compile(r"^This site\b.*\bPermanent domain:", re.IGNORECASE)


class BLReadsCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://blreads.tech/"]
    language = "en"
    has_mtl = False

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        body = self.make_soup(html).body
        if body is None:
            return html
        # aggregator domain-announcement paragraph
        for el in body.find_all(["p", "div", "span"]):
            if not el.find(["p", "div"]) and _WATERMARK.match(
                el.get_text(" ", strip=True)
            ):
                el.decompose()
        # the body repeats the chapter title as its first line; the downloader adds its own heading
        first = body.find(
            lambda t: t.name in ("p", "h1", "h2", "h3") and t.get_text(strip=True)
        )
        a, b = (
            _norm(first.get_text(" ", strip=True)) if first else "",
            _norm(chapter.title or ""),
        )
        # a separator such as "***" normalises to "": only a real text line may match
        if (
            first is not None
            and a
            and (a == b or (len(a) >= 12 and b.startswith(a[:20])))
        ):
            first.decompose()
        return self.cleaner.extract_contents(body)

    def read_novel_info(self) -> None:
        super().read_novel_info()
        self.novel_title = _TAGS.sub("", self.novel_title).strip()
        # an author equal to the site's account name (the domain label) is not a real author
        label = _norm((urlparse(self.home_url).hostname or "").split(".")[0])
        author = _norm(self.novel_author or "")
        if len(author) >= 5 and label.startswith(author):
            self.novel_author = ""
        if self.novel_synopsis:
            soup = self.make_soup(self.novel_synopsis)
            for el in soup.select("figure, img"):
                el.decompose()
            self.novel_synopsis = "\n".join(
                t
                for t in (p.get_text(" ", strip=True) for p in soup.select("p"))
                if t and not _RATING.match(t) and not _RATE_PROMPT.match(t)
            )
        for ch in self.chapters:
            title = _CODE_SUFFIX.sub("", ch.title or "").strip()
            title = _PREFIX.sub("", title).strip()
            ch.title = "" if _DATE.match(title) else title
