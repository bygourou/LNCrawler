"""taptotale.com - self-hosted WordPress, REST API, one category = one novel.

Novel metadata lives in the category description: an Author / Translator /
Schedule / Synopsis block and a cover image. Read from the category itself,
so no extra request per novel. The template's generic buckets (uncategorized,
announcements, ...) are the only exclusions needed.

- Synopsis: the labelled "Synopsis:" block when present, otherwise the first
  prose paragraph of the description (text only, no HTML).
- Chapters: a translator / proofreader credit block at the top of a body is
  removed (site-level pattern). Stored bodies are fixed by a body migration.
"""

import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.core import body_migrations
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

_LABEL = re.compile(r"^(Author|Translator|Schedule|Synopsis|Table of Contents)\s*:?$")
_SPLIT = re.compile(r"\s*[;,]\s*")
# Credit block opening a chapter body: "Translator: X from Site", "Proofreader: Y".
_CREDIT = re.compile(r"^\s*(Translator|Proofreader|Editor)\s*:", re.IGNORECASE)
_PROSE_MIN = 40


class TapToTaleCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://taptotale.com/"]
    language = "en"
    has_mtl = False
    is_adult = False
    version = 2
    body_migrations: ClassVar[dict[int, str]] = {2: "_migrate_v2"}

    def _migrate_v2(self, body: str, chapter: dict[str, Any]) -> str:
        return body_migrations.drop_matching(
            body, _CREDIT, re.IGNORECASE, max_length=200
        )

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        return body_migrations.drop_matching(
            html, _CREDIT, re.IGNORECASE, max_length=200
        )

    @staticmethod
    def _prose_paragraph(soup: BeautifulSoup) -> list[Any]:
        """First paragraph of plain prose (no label line), as text lines."""
        for p in soup.find_all("p"):
            lines = [
                x.strip() for x in p.get_text("\n", strip=True).split("\n") if x.strip()
            ]
            if not lines or any(_LABEL.match(x) for x in lines):
                continue
            if len(" ".join(lines)) >= _PROSE_MIN:
                return lines
        return []

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        desc = cat.get("description") or ""
        if not desc:
            return
        soup = self.make_soup(desc).body
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        fields: dict[str, Any] = {}
        synopsis: list[Any] = []
        key = None
        for line in soup.get_text("\n", strip=True).split("\n"):
            line = line.strip()
            m = _LABEL.match(line)
            if m:
                key = m.group(1)
                continue
            if key == "Synopsis":
                synopsis.append(line)
            elif (
                key in ("Author", "Translator", "Schedule")
                and line
                and key not in fields
            ):
                fields[key] = line

        def names(value: str) -> list[Any]:
            return [n for n in _SPLIT.split(value) if n]

        if fields.get("Author"):
            self.novel_author = ", ".join(names(fields["Author"]))
        if fields.get("Translator"):
            self.translators = names(fields["Translator"])
        if not synopsis:
            synopsis = self._prose_paragraph(soup)
        if synopsis:
            self.novel_synopsis = "\n".join(synopsis)
        img = soup.find("img")
        if img:
            self.novel_cover = self.image_url(img) or None
        self.status = NovelStatus.unknown
