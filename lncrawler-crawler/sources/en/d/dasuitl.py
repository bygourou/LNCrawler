"""dasuitl.com (DasuITL) - English translations of Japanese web novels.

WordPress (GeneratePress) with the REST API. Each novel is a post category under
the parent category ``wn``, and its chapters are the posts in that category
(``WPCategoryTemplate``). The shared ``wn`` category holds every chapter, so it
is excluded from the catalog.

The novel page is a flat ``/<slug>/`` WordPress page. Its ``div.entry-content``
holds labelled plain text: the Japanese title, ``Author:``, ``Synopsis``, a
``Source:`` link to kakuyomu.jp, and ``Chapter N: <arc>`` headings that group
the episode links. Those headings become volumes. The episode links match the
REST category one to one (checked on a 45-chapter novel).

Not on the site: a cover, tags, a translator credit, a rating, and a status.
Status is implied only by which section page a novel sits on (Current Projects,
On Hold/Caught Up, Completed), so ``status`` stays unknown.

Body: the REST ``content.rendered``. Removed: the kakuyomu source pullquote, the
Ko-fi / Saweria donation lines, and the "Toc Next" button row. Protected or
"Private:" posts are skipped and counted by the template.
"""

import logging
import re
from typing import Any, ClassVar

from bs4 import Tag

from lncrawl.models import Chapter, NovelStatus, Volume
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_LABEL_RE = re.compile(
    r"^(Chapter \d+\s*:|Volume \d+\s*$|Table of contents|Episode \d+|Synopsis$|Author\s*:)",
    re.IGNORECASE,
)
_CONTENT_START_RE = re.compile(
    r"^(Chapter \d+\s*:|Volume \d+|Table of contents|Episode \d+)", re.IGNORECASE
)
_VOL_RE = re.compile(r"^((?:Chapter|Volume)\s+\d+)\s*(.*)$", re.IGNORECASE)


def _vol_label(text: str) -> str | None:
    """Label for a volume heading, or None. 'Chapter N: arc' keeps its arc. Every
    'Volume N' line (heading, side story, extra or episode) files under 'Volume N',
    so side stories stay inside their parent volume."""
    m = _VOL_RE.match(text)
    if not m or len(text) > 200:
        return None
    if m.group(1).lower().startswith("volume"):
        return m.group(1)
    rest = m.group(2).lstrip(": ").strip()
    if not rest or re.match(
        r"^(Episode|Prologue|Epilogue|Interlude)\b", rest, re.IGNORECASE
    ):
        return m.group(1)
    return text


_SOURCE_RE = re.compile(r"^Source\s*:?\s*https?://", re.IGNORECASE)
_DONATE_RE = re.compile(r"ko-fi\.com|saweria\.co|patreon\.com|donate", re.IGNORECASE)
_NAV_ONLY_RE = re.compile(
    r"^(prev|previous|toc|next)(\s+(prev|previous|toc|next))*$", re.IGNORECASE
)
# Text made only of separators and nav words, used to trim the chapter ends.
_EDGE_JUNK_RE = re.compile(
    r"^(?:[\s\-–—_*•·~|]|prev|previous|toc|next)*$", re.IGNORECASE
)


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


class DasuitlCrawler(PassiveChallengeMixin, WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://dasuitl.com/"]
    language = "en"
    excluded_categories = WPCategoryTemplate.excluded_categories | {"wn"}

    # -- novel page metadata ------------------------------------------- #

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        page_url = f"{self.home_url}{cat['slug']}/"
        soup = self.get_soup(page_url)
        ec = soup.select_one("div.entry-content")
        if ec is None:
            logger.warning("No novel text on %s", page_url)
            return
        lines = [" ".join(x.split()) for x in ec.get_text("\n").split("\n")]
        lines = [x for x in lines if x]
        self.status = NovelStatus.unknown  # the site shows no status
        self._parse_labels(lines)
        self._volumes_from_headings(ec)

    def _parse_labels(self, lines: list[str]) -> None:
        author = ""
        for i, line in enumerate(lines):
            m = re.match(r"^Author\s*:\s*(.*)$", line, re.IGNORECASE)
            if m:
                value = m.group(1).strip()
                if not value and i + 1 < len(lines):
                    value = lines[i + 1]
                if value and not _LABEL_RE.match(value):
                    author = value
                break
        if author:
            self.novel_author = author

        synopsis: list[str] = []
        start = next(
            (
                i + 1
                for i, x in enumerate(lines)
                if re.match(r"^Synopsis$", x, re.IGNORECASE)
            ),
            None,
        )
        for line in lines[start or len(lines) :]:
            if _LABEL_RE.match(line) or _CJK_RE.search(line) or _SOURCE_RE.match(line):
                break
            synopsis.append(line)
        if synopsis:
            self.novel_synopsis = "\n".join(synopsis)

        for line in lines:
            if _CONTENT_START_RE.match(line):
                break
            if _CJK_RE.search(line) and line != author:
                self.alternative_titles = [line]
                break

        # The credit is "Source:" with the URL on the next line, or inline.
        url = ""
        for i, line in enumerate(lines):
            if re.match(r"^Source\s*:?$", line, re.IGNORECASE) and i + 1 < len(lines):
                url = lines[i + 1]
                break
            m = re.match(r"^Source\s*:?\s*(https?://\S+)", line, re.IGNORECASE)
            if m:
                url = m.group(1)
                break
        if url.startswith("http"):
            host = url.split("/")[2].lower()
            host = host.removeprefix("www.")
            self.original_publisher = host.split(".")[0].capitalize()

    def _volumes_from_headings(self, ec: Tag) -> None:
        """Map each episode link to the nearest preceding 'Chapter N: arc' heading."""
        url_to_vol: dict[str, str] = {}
        current: str | None = None
        for a in ec.select("a[href]"):
            href = self.absolute_url(a["href"]).rstrip("/")
            if "/wn/" not in href:
                continue
            heading = None
            for prev in a.find_all_previous(["p", "h1", "h2", "h3", "h4", "h5", "h6"]):
                label = _vol_label(_text(prev))
                if label:
                    heading = label
                    break
            current = heading or current
            if current:
                url_to_vol.setdefault(href, current)
        if not url_to_vol:
            return

        # Volumes follow reading order: a new volume starts whenever the heading
        # changes, so a label that recurs after a side story gets a new, contiguous
        # volume number instead of reusing an earlier one.
        self.volumes = []
        unmapped = 0
        current = None
        for ch in self.chapters:
            t = url_to_vol.get(ch.url.rstrip("/"))
            if t is None:
                unmapped += 1
                t = current if current is not None else ""
            if not self.volumes or t != current:
                self.volumes.append(Volume(id=len(self.volumes) + 1, title=t))
                current = t
            ch.volume = len(self.volumes)
        if unmapped:
            logger.info(
                "%d chapter(s) of %s had no volume heading", unmapped, self.novel_url
            )

    # -- chapter body -------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html)
        if soup.body is None:
            return html
        title = " ".join((getattr(self, "novel_title", "") or "").split()).lower()

        drop: list[Any] = []
        # The kakuyomu credit is a pullquote: "Source" and the URL sit in
        # separate paragraphs, so drop the top-level block that holds it.
        for fig in soup.body.find_all("figure"):
            t = _text(fig)
            if re.match(r"^Source\b", t) or re.match(r"^https?://\S+$", t):
                top = self._top_block(fig, soup.body)
                if len(_text(top)) < 300:
                    drop.append(top)
        for el in soup.body.find_all(["p", "div", "h2", "h3", "h4"]):
            t = _text(el)
            if not t:
                continue
            if (
                len(t) < 250
                and _DONATE_RE.search(t)
                or len(t) < 40
                and _NAV_ONLY_RE.match(t)
            ):
                drop.append(el)
        seen = set()
        for el in drop:
            if id(el) in seen or el.parent is None:
                continue
            seen.add(id(el))
            el.extract()

        head = title[:30]
        for el in soup.body.find_all(["p", "h1", "h2", "h3", "h4"])[:5]:
            if head and _text(el).lower().startswith(head) and len(_text(el)) < 300:
                el.extract()
                break

        self._trim_edges(soup.body)
        return self.cleaner.extract_contents(soup.body)

    @staticmethod
    def _top_block(el: Tag, body: Tag) -> Tag:
        top = el
        for anc in el.parents:
            if anc is body or anc.name in ("body", "html", "[document]"):
                break
            top = anc
        return top

    @staticmethod
    def _trim_edges(body: Tag) -> None:
        for side in ("first", "last"):
            while True:
                kids = [
                    k
                    for k in body.contents
                    if getattr(k, "name", None) or str(k).strip()
                ]
                if not kids:
                    break
                edge = kids[0] if side == "first" else kids[-1]
                is_tag = bool(getattr(edge, "name", None))
                text = (
                    " ".join(edge.get_text(" ", strip=True).split())
                    if is_tag
                    else str(edge).strip()
                )
                if (isinstance(edge, Tag) and edge.name == "hr") or _EDGE_JUNK_RE.match(
                    text
                ):
                    edge.extract()
                else:
                    break
