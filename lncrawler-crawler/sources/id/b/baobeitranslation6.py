"""baobeitranslation6.blogspot.com (Baobei Translation): Indonesian translations, Blogger.

Labels are opaque codes ("LABEL A", "LABEL C (QT)", ...). Each novel's label is
shared with a "DAFTAR ISI" index post that carries the title, author, genres,
status, synopsis and cover. The site marks machine translations with "(MT)" in
the label; those novels set ``has_mtl`` and are left out of browse and search.

- Chapters: "Bab N" posts, with a two-letter group code suffix removed from the
  title. Other posts (index, announcements) are skipped.
"""

import re
from typing import Any, ClassVar, cast
from urllib.parse import quote

from bs4 import BeautifulSoup

from lncrawl.models import NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

_STATUS = {
    "complete": NovelStatus.completed,
    "completed": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
}
_DASH = re.compile(r"[-\s]")
_INDEX = "DAFTAR ISI"
# Site marker for machine-translated novels, in the label ("LABEL F (MT)").
_MT = re.compile(r"\(MT\)", re.IGNORECASE)


class BaobeiTranslationCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://baobeitranslation6.blogspot.com/"]
    language = "id"
    # The index post itself is not a novel label.
    excluded_label_re = re.compile(r"^DAFTAR ISI$", re.IGNORECASE)
    # Only "Bab N" posts are chapters; index and announcement posts are skipped.
    skip_title_re = re.compile(r"^(?!\s*bab\s*\d)", re.IGNORECASE)

    def _index_entry(self, label: str) -> dict[str, Any] | None:
        """The "DAFTAR ISI" index post that carries this label (cached per label)."""
        cache = self._cache()["posts"]
        key = f"{_INDEX}/{label}"
        if key not in cache:
            data = self.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(_INDEX)}/{quote(label)}"
                f"?alt=json&max-results=1"
            )
            entries = (data.get("feed", {}) or {}).get("entry") or []
            cache[key] = entries[0] if entries else None
        return cast(dict[str, Any] | None, cache[key])

    def list_labels(self) -> list[Any]:
        return [t for t in super().list_labels() if not _MT.search(t)]

    def label_title(self, label: str) -> str:
        entry = self._index_entry(label)
        title = (entry or {}).get("title", {}).get("$t", "").strip()
        return title or super().label_title(label)

    def read_novel_info(self) -> None:
        self.has_mtl = bool(_MT.search(self.novel_label()))
        super().read_novel_info()

    def parse_novel_extras(self, label: str) -> None:
        for c in self.chapters:
            c.title = re.sub(r"\s+[A-Z]{2,3}$", "", c.title).strip()
        entry = self._index_entry(label)
        if not entry:
            return
        html = entry.get("content", {}).get("$t", "")
        soup = BeautifulSoup(html, "lxml")
        flat = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

        def field(pattern: str) -> str:
            m = re.search(pattern, flat)
            return m.group(1).strip() if m else ""

        self.novel_author = field(r"Penulis\s*:\s*(.+?)\s+Genre\s*:")
        genres = [
            g.strip()
            for g in field(r"Genre\s*:\s*(.+?)\s+Status\s*:").split(",")
            if g.strip()
        ]
        if any("18+" in g for g in genres):
            self.is_adult = True
        self.novel_tags = [g for g in genres if "18+" not in g]
        status = _DASH.sub("", field(r"Status\s*:\s*([\w-]+)").lower())
        if status in _STATUS:
            self.status = _STATUS[status]
        self.novel_synopsis = field(
            r"Sinopsis\s*:\s*(.+?)(?=\s*Bab 1 Bab 2|\s*Kata kunci|\s*DAFTAR ISI LENGKAP|$)"
        )
        img = soup.find("img")
        if img and img.get("src"):
            self.novel_cover = str(img["src"] or "")
