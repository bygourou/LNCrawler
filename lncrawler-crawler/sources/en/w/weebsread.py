"""weebsread.com — Blogger (custom theme), English, group translations.

- Catalog: the "novel" label feed. Each novel has an info post (labelled
  "novel" plus its slug label, e.g. ``Butchers_Apocalypse``); the slug label
  is the novel's chapter label. Generic labels (chapter, completed, dropped,
  featured, ...) are not novels.
- Novel index: the info post (author, genres, status, synopsis, cover).
- Chapters: the slug label feed, minus the info post itself. Titles read
  "<Novel> - Chapter N"; the novel prefix is removed.
- Body: ``.prose``. The "Translation by: Weebsread" credit line is removed.
"""

import logging
import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.models import NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_GENERIC = {
    "novel",
    "novels",
    "chapter",
    "chapters",
    "completed",
    "dropped",
    "featured",
    "ongoing",
    "web novel",
    "light novel",
}
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.unknown,
}
_INFO_HEADERS = {
    "Genres:",
    "Tags:",
    "Status:",
    "Released:",
    "Language:",
    "Type:",
    "Quick Info",
    "Start Reading",
    "Synopsis",
    "Chapters",
    "Reviews",
}


class WeebsReadCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://www.weebsread.com/"]
    language = "en"
    has_mtl = False
    body_selector = ".prose"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(r"^\W*Translation by\s*:\s*Weebsread")
        self._info_cache: dict[str, Any] | None = None

    # -- catalog ------------------------------------------------------- #

    def _info_map(self) -> dict[str, Any]:
        """label -> info post (title, url, html), from the "novel" label feed."""
        if self._info_cache is None:
            data = self.get_json(
                f"{self.home_url}feeds/posts/default/-/novel?alt=json&max-results=150"
            )
            mapping: dict[str, Any] = {}
            for e in data.get("feed", {}).get("entry", []) or []:
                labels = [c.get("term", "") for c in e.get("category", [])]
                slugs = [t for t in labels if t and t.lower() not in _GENERIC]
                if not slugs:
                    continue
                info = {
                    "title": e.get("title", {}).get("$t", "").strip(),
                    "html": e.get("content", {}).get("$t", ""),
                    "url": next(
                        (
                            x["href"]
                            for x in e.get("link", [])
                            if x.get("rel") == "alternate"
                        ),
                        "",
                    ),
                }
                mapping[slugs[0]] = info
            self._info_cache = mapping
        return self._info_cache

    def list_labels(self) -> list[str]:
        return list(self._info_map())

    def label_title(self, label: str) -> str:
        info = self._info_map().get(label)
        return info["title"] if info else label

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        label = self.novel_label()
        info = self._info_map().get(label, {})
        info_url = info.get("url", "")
        super().read_novel_info()
        # Drop the info post itself and the novel title prefix from titles.
        title = self.novel_title
        prefix = (
            re.compile(rf"^{re.escape(title)}\s*[-–:]\s*", re.IGNORECASE)
            if title
            else None
        )
        kept: list[Any] = []
        for chapter in self.chapters:
            if info_url and chapter.url == info_url:
                continue
            if prefix:
                chapter.title = prefix.sub("", chapter.title, count=1).strip()
            kept.append(chapter)
        for i, chapter in enumerate(kept, 1):
            chapter.id = i
        self.chapters = kept

    def parse_novel_extras(self, label: str) -> None:
        info = self._info_map().get(label)
        if not info:
            return
        soup = BeautifulSoup(info["html"], "lxml")
        img = soup.select_one("img[src]")
        if img and "googleusercontent.com" in img["src"]:
            self.novel_cover = re.sub(r"/s\d+/", "/s0/", str(img["src"]), count=1)

        lines = [
            x.strip() for x in soup.get_text("\n", strip=True).split("\n") if x.strip()
        ]

        def after(header: str) -> str | None:
            if header in lines:
                i = lines.index(header)
                if i + 1 < len(lines):
                    return lines[i + 1]
            return None

        if "By" in lines:
            i = lines.index("By")
            if i + 1 < len(lines) and lines[i + 1] != "Loading...":
                self.novel_author = lines[i + 1]

        genres: list[Any] = []
        if "Genres:" in lines:
            for line in lines[lines.index("Genres:") + 1 :]:
                if line in _INFO_HEADERS or line == "Start Reading":
                    break
                genres.append(line)
        self.novel_tags = genres

        status = after("Status:")
        if status:
            self.status = _STATUS.get(status.lower(), NovelStatus.unknown)

        # Synopsis: the second "Synopsis" heading, up to the chapter list.
        if "Chapter List" in lines:
            end = lines.index("Chapter List")
            starts = [i for i, x in enumerate(lines[:end]) if x == "Synopsis"]
            if starts:
                body = lines[starts[-1] + 1 : end]
                self.novel_synopsis = "".join(f"<p>{p}</p>" for p in body)
