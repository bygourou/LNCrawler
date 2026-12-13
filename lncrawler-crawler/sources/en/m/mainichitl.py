"""mainichitl.com (Mainichi TL) - English translations of Japanese web novels.

WordPress with the REST API. Each novel is a post category and its chapters are
the posts in that category (``WPCategoryTemplate``). Chapter bodies come from
the REST ``content.rendered``.

The novel page is a flat ``/<slug>/`` WordPress page. Its ``div.entry-content``
holds labelled plain text: the Japanese title, ``Author :`` (the name on the
next line), ``Synopsis``, and a ``Table of contents`` of ``Episode N - title``
links. The site has no volumes, so every chapter is in one volume.

Not on the site: a cover, tags, a translator credit, a rating, and a status.
Status is implied only by which section page a novel sits on (Current,
Caught Up, Completed), so ``status`` stays unknown.

Body: the REST ``content.rendered``. Removed: the leading repeat of the novel
title, the "PREV TOC Next" button row, and any donation lines. Protected or
"Private:" posts are skipped and counted by the template.
"""

import logging
import re
from typing import Any, ClassVar

from bs4 import Tag

from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_LABEL_RE = re.compile(
    r"^(Chapter \d+\s*:|Table of contents|Episode \d+|Synopsis$|Author\s*:)",
    re.IGNORECASE,
)
_CONTENT_START_RE = re.compile(
    r"^(Chapter \d+\s*:|Table of contents|Episode \d+)", re.IGNORECASE
)
_DONATE_RE = re.compile(r"ko-fi\.com|saweria\.co|patreon\.com|donate", re.IGNORECASE)
_NAV_ONLY_RE = re.compile(
    r"^(prev|previous|toc|next)(\s+(prev|previous|toc|next))*$", re.IGNORECASE
)
# Text made only of separators and nav words, used to trim the chapter ends.
_EDGE_JUNK_RE = re.compile(
    r"^(?:[\s\-–—_*•·~|]|prev|previous|toc|next|maiban)*$", re.IGNORECASE
)  # "Maiban" is the site sign-off, on every chapter


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


class MainichiTLCrawler(PassiveChallengeMixin, WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://mainichitl.com/"]
    language = "en"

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
            if _LABEL_RE.match(line) or _CJK_RE.search(line):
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

    # -- chapter body -------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html)
        if soup.body is None:
            return html
        title = " ".join((getattr(self, "novel_title", "") or "").split()).lower()

        drop: list[Any] = []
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
