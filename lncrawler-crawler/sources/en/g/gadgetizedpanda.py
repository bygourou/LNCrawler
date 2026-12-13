"""gadgetizedpanda.net (.com redirects here) - human translations, WordPress REST API.

One WordPress category = one novel, posts = chapters (WPCategoryTemplate).

Quirks handled here:
- Some categories are buckets that only group novels ("translation",
  "uncontinued", "personal-project", "spacemob"). A category that has child
  categories is a bucket, so it is dropped from the catalog.
- A category with no readable chapter (only intro, index or illustration
  posts) is dropped from the catalog as well.
- Each novel has an intro post (tagged in the same category) with the
  English title, edition, synopsis and cover. It is parsed for metadata, and
  it is never a chapter. An intro for another edition (a web-novel intro
  tagged under a light-novel category) is not used for this novel.
- The synopsis is the first "Synopsis" block only: translator notes and any
  later volume's block are left out.
- Chapter titles carry "Volume N", which becomes the chapter volume.
- Chapter bodies end with Ko-fi / donation / request blocks, which are removed.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, cast

from bs4 import Tag

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_INTRO = re.compile(
    r"This page tracks our English translation on the (Light|Web) Novel edition of (.+?)\s*/\s*(.+?)\s+NovelUpdates",
    re.IGNORECASE | re.DOTALL,
)
_EDITION = re.compile(r"\b(light|web)\s+novel\b", re.IGNORECASE)
_SYN_LABEL = re.compile(r"^synopsis\s*:?\s*(.*)$", re.IGNORECASE | re.DOTALL)
_SYNOPSIS_STOP = re.compile(
    r"^(Index|Illustrations?|Chapters?|Volume\s*\d|Amazon|Ko-fi|Please|Previous|Next|Raw\s*:)",
    re.IGNORECASE,
)
# Translator notes after a volume's synopsis (not part of the synopsis).
_SYNOPSIS_NOTE = re.compile(
    r"^(?:I[’']m not\b|TLNOTE|Translator|Note\s*:)", re.IGNORECASE
)
_NOT_CHAPTER = re.compile(r"\bIllustrations?\b|\(LN\)|\(WN\)|^Index$", re.IGNORECASE)
_VOLUME = re.compile(r"^(?:.*?\s)?Volume\s+(\d+)\s*", re.IGNORECASE)
_BODY_JUNK = re.compile(
    r"ko-?fi|donat|BUY THE SOURCE|READ THE ORIGINAL|Kindly click|Previous Chapters?|Next Chapter"
    r"|Please consider|Please send more|accepting translation requests|support the author|requesting this",
    re.IGNORECASE,
)
_SITE_CREDIT = re.compile(r"Also check out my friend \w+ for more LN translations!?")
_SITE_PROMO = re.compile(r"^TLNOTE\s*:\s*My friend", re.IGNORECASE)


class GadgetizedPandaCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = [
        "https://gadgetizedpanda.net/",
        "https://gadgetizedpanda.com/",
    ]
    language = "en"
    has_mtl = False
    is_adult = False

    _parent_ids = None
    _intro_urls: frozenset[Any] = frozenset()

    def _categories(self, query: str, pages: int) -> list[Any]:
        if self._parent_ids is None:
            parents = set()
            for page in range(1, 11):
                data = self.get_json(
                    f"{self.api}categories?per_page=100&page={page}&hide_empty=true&_fields=id,parent"
                )
                if not isinstance(data, list) or not data:
                    break
                parents |= {c["parent"] for c in data if c.get("parent")}
                if len(data) < 100:
                    break
            self._parent_ids = parents
        cats = [
            c
            for c in super()._categories(query, pages)
            if c["id"] not in self._parent_ids
        ]
        return [c for c in cats if self._has_chapter(c)]

    def _has_chapter(self, cat: dict[str, Any]) -> bool:
        """True when the category has at least one post that is not an intro,
        index or illustration post."""
        data = self.get_json(
            f"{self.api}posts?categories={cat['id']}&per_page=100&_fields=title"
        )
        for post in data if isinstance(data, list) else []:
            title = unescape((post.get("title") or {}).get("rendered", "")).strip()
            if not _NOT_CHAPTER.search(title):
                return True
        return False

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        self.status = NovelStatus.unknown
        data = self.get_json(
            f"{self.api}posts?categories={cat['id']}&search=This+page+tracks&per_page=10"
            "&_fields=id,link,content.rendered"
        )
        want = _EDITION.search(unescape(cat.get("name", "")))
        # Every intro post tagged here is not a chapter, whichever edition it is.
        self._intro_urls = frozenset(
            post.get("link")
            for post in (data if isinstance(data, list) else [])
            if "This page tracks our English translation"
            in (post.get("content") or {}).get("rendered", "")
        )
        intro = None
        for post in data if isinstance(data, list) else []:
            html = (post.get("content") or {}).get("rendered", "")
            if post.get("link") not in self._intro_urls:
                continue
            m = _INTRO.search(
                " ".join(
                    cast(Tag, self.make_soup(html).body)
                    .get_text(" ", strip=True)
                    .split()
                )
            )
            if not m:
                continue
            # A category's own edition only: a web-novel intro under a light-novel category is not used.
            if want and m.group(1).lower() != want.group(1).lower():
                continue
            intro = (html, m)
            break
        if not intro:
            logger.info(
                "No intro post for %s: metadata left from the category.",
                cat.get("slug"),
            )
            return
        html, m = intro
        soup = self.make_soup(html).body
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        paras = [
            " ".join(p.get_text(" ", strip=True).split()) for p in soup.find_all("p")
        ]
        paras = [p for p in paras if p]

        self.novel_edition = f"{m.group(1).capitalize()} Novel"
        self.novel_title = m.group(3).strip()
        jp = m.group(2).strip()
        if jp and not jp.isascii():
            self.alternative_titles = [jp]
        self.novel_title = re.sub(r"\s*\((LN|WN)\)\s*$", "", self.novel_title)

        # The first "Synopsis" block only: stop at the next block, a translator note or a stop line.
        synopsis: list[Any] = []
        started = False
        for p in paras:
            if not started:
                label = _SYN_LABEL.match(p)
                if label:
                    started = True
                    if label.group(1).strip():
                        synopsis.append(label.group(1).strip())
                continue
            if (
                _SYN_LABEL.match(p)
                or _SYNOPSIS_STOP.match(p)
                or _SYNOPSIS_NOTE.match(p)
            ):
                break
            synopsis.append(p)
        if synopsis:
            self.novel_synopsis = "\n".join(synopsis)

        img = soup.find("img")
        if img:
            self.novel_cover = self.image_url(img) or None

    def read_novel_info(self) -> None:
        super().read_novel_info()
        kept: list[Any] = []
        current = 1
        has_volumes = False
        for ch in self.chapters:
            if ch.url in self._intro_urls:
                continue
            title = " ".join((ch.title or "").split())
            if _NOT_CHAPTER.search(title):
                continue
            m = _VOLUME.match(title)
            if m:
                current = int(m.group(1))
                has_volumes = True
                title = title[m.end() :].strip()
            ch.title = title
            ch.volume = current
            kept.append(ch)
        if not kept:
            raise LNException(
                "No readable chapters: only the intro / illustration posts exist"
            )
        for idx, ch in enumerate(kept, 1):
            ch.id = idx
        self.chapters = kept
        if has_volumes:
            self.volumes = [
                Volume(id=v, title=f"Volume {v}")
                for v in sorted({ch.volume for ch in kept})
            ]
        else:
            self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html).body
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        for p in soup.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) < 500 and (_BODY_JUNK.search(text) or _SITE_PROMO.match(text)):
                p.decompose()
        return _SITE_CREDIT.sub("", soup.decode_contents())
