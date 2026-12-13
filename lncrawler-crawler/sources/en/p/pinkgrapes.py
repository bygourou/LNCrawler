"""pink-grapes.blogspot.com (Pink Grapes) — English translations of short
Korean romance novels, Blogger, one label per novel.

The site is adult (its subtitle says "Smutty" and the feed flags adult
content), so every novel is marked adult. Novel pages give the author (the
Latin-script half of the "Korean; English" pair), the original publisher,
the "#" tags, the introduction blurb and the cover. A novel whose last post
is an epilogue is completed. Chapter bodies repeat the cover image and a
title heading at the top and end with "[ Previous Chapter ] [ TOC ]" plus a
"Thank you for reading" line; all three are removed.
"""

import logging
import re
import unicodedata
from typing import ClassVar

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_CHAPTER_MARKER = re.compile(r"\b(?:chapter|epilogue|prologue)\b.*$", re.IGNORECASE)
_THANKS_RE = re.compile(r"^Thank you for reading\b", re.IGNORECASE)
_NAV_LINK_RE = re.compile(
    r"^\[?\s*(?:Previous Chapter|Next Chapter|TOC)\s*\]?$", re.IGNORECASE
)
_BRACKET_ONLY_RE = re.compile(r"^[\s\[\]()]+$")
_READ_ON_RE = re.compile(r"\(\s*read on\s*$", re.IGNORECASE)
_READ_ON_LINK_RE = re.compile(
    r"read\s+on\b[^)]*pink\s+grapes|pink\s+grapes", re.IGNORECASE
)
#: character / selling-point bullets on a novel page, not synopsis prose
_BULLET_RE = re.compile(
    r"^[*•]?\s*(?:M(?:ale|ain)\s+(?:Lead|Protagonist)"
    r"|Female\s+(?:Lead|Protagonist)"
    r"|(?:Read|Watch)\s+(?:this\s+)?(?:if|when)"
    r"|(?:Sympathetic\s+)?Quote"
    r"|Content\s+(?:notes?|warnings?))\b",
    re.IGNORECASE,
)


def _latin_part(value: str) -> str:
    """The Latin-script half of a "Korean; English" (or reversed) pair."""
    parts = [p.strip() for p in value.split(";") if p.strip()]
    for part in parts:
        if re.search(r"[A-Za-z]", part):
            return part
    return parts[0] if parts else ""


class PinkGrapesCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://pink-grapes.blogspot.com/"]
    language = "en"
    excluded_label_re = re.compile(r"^miscellaneous$", re.IGNORECASE)

    def parse_novel_extras(self, label: str) -> None:
        self.is_adult = True
        for c in self.chapters:  # "Title - Chapter 3" -> "Chapter 3"
            m = _CHAPTER_MARKER.search(c.title or "")
            if m:
                c.title = unicodedata.normalize("NFC", m.group(0)).strip()
        if self.chapters and re.search(
            r"\bepilogue\b", self.chapters[-1].title or "", re.IGNORECASE
        ):
            self.status = NovelStatus.completed
        slug = self.label_page_slug(label)
        if not slug:
            return
        soup = self.get_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body.entry-content, div.post-body")
        if body is None:
            logger.warning("No novel page text for %s", label)
            return
        img = body.select_one("img")
        if img:
            self.novel_cover = self.image_url(img)
        # get_text splits inline tags: "<u>Author</u>: X" arrives as the two
        # lines "Author" and ": X"; merge a leading-colon line upwards.
        lines: list[str] = []
        for x in body.get_text("\n").split("\n"):
            x = unicodedata.normalize("NFC", x.strip())
            if not x:
                continue
            if x.startswith(":") and lines:
                lines[-1] += x
            else:
                lines.append(x)
        # A label may carry its colon inside the underline ("Author:" with the
        # value on the next line); then the value is the following line.
        for i, line in enumerate(lines):
            value = line.split(":", 1)[-1].strip()
            if not value and i + 1 < len(lines):
                value = lines[i + 1]
            if line.startswith("Author"):
                name = _latin_part(value)
                if name:
                    self.novel_author = name
            elif line.startswith("Publisher"):
                publisher = _latin_part(value)
                if publisher:
                    self.original_publisher = publisher
            elif line.startswith("Tags"):
                tags = [t.strip() for t in re.findall(r"#([^#,]+)", value) if t.strip()]
                if tags:
                    self.novel_tags = tags
        start = next(
            (
                i + 1
                for i, x in enumerate(lines)
                if x.lower().startswith("introduction")
            ),
            None,
        )
        if start is None:
            return
        blurb: list[str] = []
        drop_continuation = False
        for line in lines[start:]:
            low = line.lower()
            if low.startswith(("novel link", "chapters")):
                break
            if low.startswith(("* background/field:", "* work keywords:")):
                continue
            if _BULLET_RE.match(line):
                # A bullet with its content on the same line ("* Watch this
                # when: When you're curious ... who wants to possess the ot")
                # wraps onto the next line, which is kept only when it is not
                # a lowercase continuation fragment of the dropped bullet.
                drop_continuation = not line.rstrip().endswith(":")
                continue
            if drop_continuation and line[:1].islower():
                drop_continuation = False
                continue
            drop_continuation = False
            blurb.append(line)
        if blurb:
            self.novel_synopsis = "\n".join(blurb)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        separator = body.select_one(".separator")
        if separator is not None:
            separator.decompose()
        for el in list(body.find_all(["p", "div"])):
            if getattr(el, "decomposed", False) or el.find(["p", "div"]):
                continue
            text = el.get_text(" ", strip=True)
            if _THANKS_RE.match(text) or (
                self.novel_title
                and text.startswith(self.novel_title)
                and _CHAPTER_MARKER.search(text)
            ):
                el.decompose()
        # Nav links and the "(read on <domain>)" watermark sit in their own
        # <a> elements amid bracket text nodes; remove them and the husks.
        # The read-on text may sit inside the link ("(read on Pink Grapes)")
        # or in the string node just before a "Pink Grapes" link.
        for a in body.find_all("a"):
            text = a.get_text(" ", strip=True)
            prev = a.find_previous(string=True)
            prev_text = str(prev).strip() if prev is not None else ""
            if (
                _NAV_LINK_RE.match(text)
                or "pink-grapes.blogspot.com" in text
                or _READ_ON_LINK_RE.search(text)
                and (
                    "read on" in text.lower()
                    or _READ_ON_RE.search(prev_text)
                    or prev_text.lower().endswith("read on")
                )
            ):
                a.decompose()
        # A bare "Thank you for reading" line left as its own text node.
        for s in list(body.find_all(string=True)):
            if getattr(s, "decomposed", False):
                continue
            t = str(s).strip()
            parent = s.parent
            if (
                t
                and _THANKS_RE.match(t)
                and parent is not None
                and parent.name in {"p", "div", "span", "li"}
                and parent.get_text(" ", strip=True) == t
            ):
                parent.decompose()
        for s in list(body.find_all(string=True)):
            if getattr(s, "decomposed", False):
                continue
            t = str(s)
            if _BRACKET_ONLY_RE.fullmatch(t):
                s.extract()
            elif _READ_ON_RE.search(t):
                s.replace_with(_READ_ON_RE.sub("", t))
        return self.cleaner.extract_contents(body)
