"""Zia Reads (ziareads.com).

WordPress on the WP REST API: one category per novel, one post per chapter,
body from ``content.rendered``. The "Completed" and "Ongoing" categories are
status buckets, not novels, so they are excluded.

Some categories are named by an abbreviation after the title, e.g. "The Meow
Meow Inn (MEOW)". The suffix is stripped; the stripped name is the title. The novel pages are dated posts listed on /projects/, which is
how they are found (title match). The page shows original title, author,
chapter count, status (the Status line, not the chapter count), tags and a
synopsis. The synopsis is cut before the site's chapter list.

Adult content: the site marks no R18 / adult flag; its BL tag is a genre
label, so ``is_adult`` is not set. Human translation: credits in the bodies;
no MTL marker was found.
"""

import logging
import re
from difflib import SequenceMatcher
from html import unescape
from typing import Any, ClassVar

from lncrawl.models import NovelStatus, SearchResult
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_ABBR_RE = re.compile(r"\s*\([A-Z0-9][A-Z0-9 ]{0,7}\)\s*$")
_LABEL_RE = re.compile(
    r"^(Original title|Original author|Original publisher|Author|Title|Total chapters|"
    r"Chapters|Translation|Status|Tags|Summary|Novel synopsis|Synopsis|Share this|Like this)"
    r"\s*(?::|$)\s*(.*)$",
    re.IGNORECASE,
)
_MULTI = {"tags", "summary", "novel synopsis", "synopsis"}
_JUNK_LINE = re.compile(
    r"(?i)ko-?fi|buy me a coffee|^\s*(table of contents|toc|(previous|next) chapter)\s*$"
)


def _strip_abbr(title: str) -> str:
    return _ABBR_RE.sub("", unescape(title)).strip()


def _sections(lines: list[str]) -> dict[str, str]:
    """Label -> value. Single-line fields take one line; tags and synopsis run on."""
    out: dict[str, list[str]] = {}
    cur: str | None = None
    pending = False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if cur in _MULTI and _JUNK_LINE.search(line):
            continue
        m = _LABEL_RE.match(line)
        if m:
            cur = m.group(1).lower()
            out.setdefault(cur, [])
            pending = False
            if m.group(2).strip():
                out[cur].append(m.group(2).strip())
            elif cur not in _MULTI:
                pending = True
            continue
        if cur is None:
            continue
        if cur in _MULTI:
            if cur in ("summary", "synopsis", "novel synopsis") and (
                re.search(r"\(\d+\)$", line) or re.match(r"^(Extra|Chapter)\s", line)
            ):
                cur = None  # chapter list after the blurb
                continue
            out[cur].append(line)
        elif pending:
            out[cur].append(line)
            pending = False
    return {k: " ".join(v) if k == "tags" else "\n".join(v) for k, v in out.items()}


def _key(s: str) -> str:
    s = unescape(s).replace("’", "'").replace("‘", "'").lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _same_title(a: str, b: str) -> bool:
    a, b = _key(a), _key(b)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 12 and long_.startswith(short):
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.85


class ZiaReads(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://ziareads.com/"]
    excluded_categories: ClassVar[set[str]] = {"completed", "ongoing"}

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update({"img[src*='ko-fi-button']"})
        self.cleaner.bad_text_regex.update(
            {
                r"(?i:ko-?fi)",
                r"^\s*TOC\s*$",
                r"^\s*Note\s*$",
                r"^\s*(Previous|Next) Chapter\s*$",
                r"^\s*Table of Contents\s*$",
            }
        )

    def _cat_result(self, c: dict[str, Any]) -> SearchResult:
        res = super()._cat_result(c)
        res.title = _strip_abbr(res.title)
        return res

    def _novel_page(self, name: str) -> tuple[Any, ...] | None:
        """(url, title) of the dated novel post listed on /projects/."""
        soup = self.get_soup(f"{self.home_url}projects/")
        for a in soup.select("a[href]"):
            href = a["href"]
            title = a.get_text(strip=True)
            if (
                not re.search(r"ziareads\.com/\d{4}/\d{2}/\d{2}/", str(href))
                or not title
                or title == "More…"
            ):
                continue
            if _same_title(name, title):
                return href, title
        return None

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        self.novel_title = _strip_abbr(self.novel_title)
        found = self._novel_page(self.novel_title)
        if not found:
            logger.warning("No novel page found for %s", cat["name"])
            return
        url, _ = found
        soup = self.get_soup(url)
        el = soup.select_one("div.entry-content")
        if el is None:
            logger.warning("No metadata block on %s", url)
            return
        sec = _sections(el.get_text("\n", strip=True).split("\n"))

        cover = next(
            (
                i.get("src", "")
                for i in el.select("img")
                if "cover" in str(i.get("src", "") or "").lower()
            ),
            "",
        )
        if cover:
            self.novel_cover = str(cover or "")

        author = sec.get("author", "")
        if author:
            self.novel_author = author
        self.original_publisher = sec.get("original publisher", "") or None
        tags = sec.get("tags", "")
        self.novel_tags = [t.strip() for t in tags.split(",") if t.strip()]
        synopsis = sec.get("synopsis", "").strip()
        if synopsis:
            self.novel_synopsis = synopsis

        status = sec.get("status", "").lower()
        if status.startswith("ongoing"):
            self.status = NovelStatus.ongoing
        elif status.startswith("completed"):
            self.status = NovelStatus.completed
        elif status.startswith("hiatus"):
            self.status = NovelStatus.hiatus
