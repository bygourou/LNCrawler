"""itslovetranslation.blogspot.com: Blogger translation blog, built on BloggerLabelTemplate.

One novel is one label: ``Novel: <title>`` or ``NL Novel: <title>``. Other labels
(``Author: ...``, ``Summaries``) are not novels. The title is the label without its
prefix. Summary posts ("... Summary") that carry a novel label are not chapters.
"""

import re
from typing import Any, ClassVar

from lncrawl.core import body_migrations as bm
from lncrawl.models import Chapter
from lncrawl.templates.blogger import BloggerLabelTemplate

_NOVEL_LABEL = re.compile(r"^(?:NL\s+)?Novel:\s*", re.IGNORECASE)


class ItsLoveTranslationCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://itslovetranslation.blogspot.com/"]
    language = "en"
    # v2: the "<title> by <author>" line opening the body is dropped (non-breaking).
    version = 2
    body_migrations: ClassVar[dict[Any, Any]] = {2: "_migrate_v2"}
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents)\b|\bsummary\s*$",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        super().initialize()
        # The part-link line between the parts of one chapter.
        self.cleaner.bad_text_regex.add(r"^\s*Continue to Part \d+\s*$")
        # "Proofreader/Editor: <name>" credit line under the title.
        self.cleaner.bad_text_regex.add(
            r"^\s*(?:Editor|Proofreader)(?:\s*/\s*(?:Editor|Proofreader))?\s*:\s*[^<>]{1,80}$"
        )

    def download_chapter_body(self, chapter: Chapter) -> str:
        return self._strip_header(super().download_chapter_body(chapter))

    def _migrate_v2(self, body: str, chapter: Chapter) -> Any:
        # Without a known title the chapter is refetched.
        return self._strip_header(body) if self.novel_title else None

    def _strip_header(self, body: str) -> str:
        """Drop the "<novel title> by <author>" block at the start of a chapter body."""
        if not self.novel_title:
            return body
        pattern = re.compile(
            rf"^{re.escape(self.novel_title)}\s+by\s+\S", re.IGNORECASE
        )
        soup = bm.parse(body)
        for tag in soup.find_all(recursive=False):
            text = bm.block_text(tag)
            if not text:  # image-only block
                continue
            if pattern.match(text):
                tag.decompose()
                return str(soup)
            break
        return body

    def list_labels(self) -> list[Any]:
        return [t for t in super().list_labels() if _NOVEL_LABEL.match(t)]

    def label_title(self, label: str) -> str:
        return _NOVEL_LABEL.sub("", label).strip()
