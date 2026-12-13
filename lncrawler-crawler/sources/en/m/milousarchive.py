"""milousarchive.com (Milou Archive) - English translations of Chinese web novels.

WordPress, read through the public REST API only (``WPCategoryTemplate``): the
HTML is behind a proof-of-work wall, the REST API is open. Each novel is a post
category; its chapters are the posts in that category, oldest first.

The category description is a plain-text metadata block, one ``Key: value`` per
line, for example::

    Tag: MATFS
    Raw Title: 四时赶山记
    English Title: ...
    Author: Gu Gu Fu Si, 菇菇弗斯
    No. Of Chapters: Completed (113 Main + 17 Extras)
    Raw Link: https://www.jjwxc.net/onebook.php?novelid=9230418

Used here: the English title (the category name is the same), the raw title as
an alternative title, the author, and the status (``Completed`` / ``Ongoing``
at the start of "No. Of Chapters"). The description has no synopsis, so the
template's copy of it is cleared. No cover, genres, or translator credit is
published in the REST data, so those stay empty.

Not on the site: adult flag and tags. Locked posts, if any, are skipped by the
template (no lock marker was seen in the sampled chapters).
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_ABBR_RE = re.compile(r"^[A-Za-z0-9]{2,8}[\s\-]+(?=Chapter\b)", re.IGNORECASE)
_DONATE_RE = re.compile(r"ko-?fi|patreon", re.IGNORECASE)
_FIELD_RE = re.compile(r"^\s*([A-Za-z .]+?)\s*:\s*(.*?)\s*$")
_STATUS_RE = re.compile(r"^\s*(completed|ongoing|hiatus)\b", re.IGNORECASE)


def _fields(description: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for line in (description or "").replace("\r", "\n").split("\n"):
        m = _FIELD_RE.match(line)
        if m and m.group(2):
            out.setdefault(m.group(1).strip().lower(), m.group(2).strip())
    return out


class MilouarchiveCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://milousarchive.com/"]
    language = "en"

    def read_novel_info(self) -> None:
        super().read_novel_info()
        # Titles start with the abbreviation: "TSWT Chapter 1".
        for ch in self.chapters:
            ch.title = _ABBR_RE.sub("", ch.title)

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html)
        if soup.body is None:
            return html
        # Short Ko-fi / Patreon shout-outs added by the aggregator.
        for el in soup.body.find_all(["p", "div"]):
            t = " ".join(el.get_text(" ", strip=True).split())
            if t and len(t) < 250 and _DONATE_RE.search(t):
                el.extract()
        return self.cleaner.extract_contents(soup.body)

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        # The template copied the description as the synopsis; it is metadata.
        self.novel_synopsis = ""
        f = _fields(cat.get("description", ""))

        if f.get("author"):
            self.novel_author = f["author"]
        raw = f.get("raw title")
        if raw:
            self.alternative_titles = [raw]
        english = f.get("english title")
        if english and english != self.novel_title:
            self.alternative_titles.append(english)

        chapters_line = f.get("no. of chapters", "")
        m = _STATUS_RE.match(chapters_line)
        if m:
            self.status = {
                "completed": NovelStatus.completed,
                "ongoing": NovelStatus.ongoing,
                "hiatus": NovelStatus.hiatus,
            }[m.group(1).lower()]
        else:
            self.status = NovelStatus.unknown
