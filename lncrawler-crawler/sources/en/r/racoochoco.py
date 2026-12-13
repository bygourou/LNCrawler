"""racoochoco.com (RacooChoco) — English translations on the Fictioneer
WordPress theme.

Default Fictioneer layout ("``/story/<slug>/``", listing at ``/stories/``);
the WP REST API answers 401 to anonymous readers, so the template's HTML
route is used. The summary block carries labelled fields (Title, Translator,
Date Posted, Genres, Tags, Status, Description): the byline account is the
translator, not the original author, and genres/tags are kept separate as
the site distinguishes them. Tags such as "18+", "smut" or an
"explicit..." label (matched against the whole tag) mark a story adult.
Chapter groups on the story page become
volumes (the template's behaviour).
"""

import re
from html import escape
from typing import ClassVar

from lncrawl.templates.fictioneer import FictioneerTemplate

_LABELS = {
    "translator",
    "author",
    "date posted",
    "genres",
    "tags",
    "status",
    "description",
}
# A label alone on a line ("Translator:") starts a section; an inline
# "Translator: X" carries its first value on the same line.
_LABEL_LINE_RE = re.compile(
    r"^(translator|author|date posted|genres|tags|status|description)"
    r"\s*:\s*(.*)$",
    re.IGNORECASE,
)
_ADULT_TAG_RE = re.compile(r"18\+|smut|explicit(?:\s.*)?", re.IGNORECASE)


class RacooChocoCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://racoochoco.com/"]
    language = "en"

    def read_novel_info(self) -> None:
        super().read_novel_info()
        lines = [
            x.strip()
            for x in self.make_soup(self.summary_html)
            .get_text("\n", strip=True)
            .split("\n")
            if x.strip()
        ]
        sections: dict[str, list[str]] = {}
        current: str | None = None
        for line in lines:
            m = _LABEL_LINE_RE.match(line)
            key = line.rstrip(":").strip().lower()
            if m and m.group(1).lower() in _LABELS:
                current = m.group(1).lower()
                sections.setdefault(current, [])
                if m.group(2).strip():
                    sections[current].append(m.group(2).strip())
            elif key in _LABELS:
                current = key
                sections.setdefault(current, [])
            elif current is not None:
                sections[current].append(line)

        # The byline account is the translator. Read it from the site's own
        # selector on the story page the template just fetched, never from
        # self.novel_author (the template may have overwritten that with an
        # "Author: X" line from the blurb).
        soup = self.last_soup
        if soup is None or (self.last_soup_url or "").rstrip("/") != (
            self.novel_url or ""
        ).rstrip("/"):
            soup = self.get_soup(self.novel_url)
        byline = [
            a.get_text(" ", strip=True)
            for a in soup.select(".story__identity-meta a.author")
            if a.get_text(" ", strip=True)
        ]
        template_author = self.novel_author or ""
        translators: list[str] = []
        for name in byline + sections.get("translator", []):
            if name and name not in translators:
                translators.append(name)
        self.translators = translators
        author = sections.get("author", [])
        if author:
            self.novel_author = author[0]
        elif template_author and template_author not in byline:
            # An author the template found (e.g. a blurb "Author:" line)
            # stays; the byline account alone is the translator, not author.
            self.novel_author = template_author
        else:
            self.novel_author = ""

        genres = sections.get("genres", [])
        tags = sections.get("tags", [])
        all_tags = tags + genres + list(self.novel_tags)
        if genres or tags:
            self.genres = genres
            self.tags = tags
            self.novel_tags = []
        if any(_ADULT_TAG_RE.fullmatch(t.strip()) for t in all_tags):
            self.is_adult = True

        blurb = sections.get("description", [])
        if blurb:
            self.novel_synopsis = "".join(f"<p>{escape(p)}</p>" for p in blurb)
