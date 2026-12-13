"""Japtem (japtem.com) - WordPress, one post category = one novel.

Built on ``WPCategoryTemplate`` (REST API ``/wp-json/wp/v2``): the catalog is
the non-empty categories, a novel's chapters are its posts (oldest first), and
the body is the post's ``content.rendered``.

Titles follow ``<ABBR>: Volume N Chapter M``. The prefix is dropped, the
chapter is titled ``Chapter M`` and ``Volume N`` becomes the chapter's volume.
Password-protected posts are skipped and counted by the template.

Off-site hosted chapters are not read. Staff and translator notes are kept.
Credit lines ("brought to you by X from Y") are removed and recorded as the
novel's translators; site sign-offs and links are removed from bodies. The
cover is the category page's ``og:image``. Image-only posts (manga or
webtoon pages, not text chapters) are not read. A novel whose ToC page carries a
takedown notice is not listed or searched, and its chapters are not read.
"""

import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

# "MG: Volume 1 Chapter 2" -> volume 1, "Chapter 2"; any text after the chapter
# number is kept.
_VOL_TITLE_RE = re.compile(
    r"^(?:.{1,40}?:\s*)?volume\s*(?P<vol>\d+(?:\.\d+)?)\s*[,:\-–—]?\s*(?P<rest>chapter\s*\d+.*)$",
    re.IGNORECASE,
)
_CHAPTER_TITLE_RE = re.compile(
    r"^(?:.{1,40}?:\s*)?(?P<rest>chapter\s*\d+(?:\.\d+)?.*)$", re.IGNORECASE
)

# "Brought to you by X from Y", "This chapter is translated by X" ...
_CREDIT_RE = re.compile(
    r"^\s*(?:this chapter (?:was|is) )?(?P<role>brought to you by|translated by|edited by|"
    r"proof-?read by|made possible by)\s+(?P<name>.+)$"
    r"|^\s*(?P<role2>translators?|editors?)\s*:\s*(?P<name2>.+)$",
    re.IGNORECASE,
)
_EDITOR_ROLE_RE = re.compile(r"edit|proof", re.IGNORECASE)
# Chapter heading repeated as the first line of the body.
_HEAD_RE = re.compile(r"^(?:chapter|volume)\s*\d+(?:\.\d+)?\b.{0,150}$", re.IGNORECASE)
_LINK_RE = re.compile(
    r"https?://|www\.|\b(?:patreon|ko-?fi|discord|paypal)\b", re.IGNORECASE
)
_SIGNOFF_RE = re.compile(
    r"^\s*(?:sincerely|yours truly|your host|until next time|bringing you the latest|"
    r"thanks for reading|read (?:at|on)\b|find (?:us|the original)\b|follow us\b|"
    r"support (?:us|the translators?)\b)",
    re.IGNORECASE,
)
_SITE_CREDIT_RE = re.compile(r"translat|group|team|staff|host|sincerely", re.IGNORECASE)
_SITE_VOICE_RE = re.compile(r"\b(?:our|we)\b", re.IGNORECASE)
# Previous/next links that the theme prints as text.
_NAV_RE = re.compile(
    r"^\s*(?:<<|«)?\s*(?:previous|prev|next)\b.*\b(?:chapter|>>|»)", re.IGNORECASE
)
# Language tags in the category name: "[CN] X", "[X / KR] Y".
_LANG_TAG_RE = re.compile(r"^\s*\[(?:[A-Z]{1,3}(?:\s*/\s*[A-Z]{1,3})*)\]\s*")
_MAX_WATERMARK_LEN = 300
_MAX_HEAD_LEN = 160
_MAX_CREDIT_NAME = 80
# WordPress's default archive text: "Posts about X written by Y" is not a synopsis.
_POSTS_ABOUT_RE = re.compile(r"^\s*posts about\b", re.IGNORECASE)
# A post whose body is only a takedown notice, e.g. "... removed as requested by X".
_REMOVAL_RE = re.compile(r"\bremoved as requested by\b", re.IGNORECASE)
_MAX_REMOVAL_LEN = 300
# The novel's ToC page: "Written by: Name" (the name is the rest of that text node).
_WRITTEN_BY_RE = re.compile(r"^\s*written by:\s*(?P<name>.+?)\s*$", re.IGNORECASE)
_WRITTEN_BY_TEXT_RE = re.compile(r"^\s*written by:", re.IGNORECASE)
_MAX_AUTHOR_LEN = 80


def _norm_title(text: str) -> str:
    """Compare titles: no [language] tag, plain apostrophes, lower case."""
    text = re.sub(r"\[[^\]]*\]", " ", text or "")
    text = text.replace("’", "'").replace("‘", "'")
    return " ".join(text.lower().split())


class JapTemCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://japtem.com/"]
    language = "en"
    has_mtl = False

    @property
    def _brand(self) -> str:
        host = urlparse(self.home_url).hostname or ""
        return host.split(".")[0].lower()

    # -- novel --------------------------------------------------------- #

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        # The template sets the synopsis from the category description before this
        # hook runs, so the "Posts about" guard must also clear it here.
        if _POSTS_ABOUT_RE.match(self.novel_synopsis or ""):
            self.novel_synopsis = ""
        soup = self.get_soup(cat.get("link") or self.novel_url)
        og = soup.find("meta", attrs={"property": "og:image"})
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])
        desc = (cat.get("description") or "").strip()
        if desc and not _POSTS_ABOUT_RE.match(desc) and not self.novel_synopsis:
            self.novel_synopsis = desc
        toc = self._toc_soup()
        if toc is not None:
            self.novel_author = self._toc_author(toc) or self.novel_author
            if not self.novel_synopsis:
                self.novel_synopsis = self._toc_blurb(toc)
            # With no synopsis set, the core reads the last page's og:description. Keep
            # that page this novel's own ToC, not a category page or another ToC.
            self.last_soup = toc

    def _toc_soup(self, title: str | None = None) -> BeautifulSoup | None:
        """The ToC page of a novel: the /projects/ entry whose heading is its title."""
        want = _norm_title(self.novel_title if title is None else title)
        if not want:
            return None
        if getattr(self, "_toc_cache", None) is None:
            index = self.get_soup(self.home_url + "projects/")
            urls: list[Any] = []
            for a in index.find_all("a", href=True):
                href = self.absolute_url(a["href"]).rstrip("/")
                if "/projects/" in href and href.endswith("-toc") and href not in urls:
                    urls.append(href)
            self._toc_cache = []
            for url in urls:
                soup = self.get_soup(url)
                heads = {
                    _norm_title(h.get_text(" ", strip=True))
                    for h in soup.find_all(["h1", "h2", "h3"])
                }
                self._toc_cache.append((heads, soup))
        for heads, soup in self._toc_cache:
            if want in heads:
                return soup
        return None

    def _is_removed(self, title: str | None = None) -> bool:
        """True when the novel's ToC carries a takedown notice (rights holder's request)."""
        toc = self._toc_soup(title)
        if toc is None:
            return False
        return any(
            len(" ".join(str(t).split())) <= _MAX_REMOVAL_LEN
            for t in toc.find_all(string=_REMOVAL_RE)
        )

    def _toc_blurb(self, soup: BeautifulSoup) -> str:
        """The ToC page's og:description is the novel's blurb, led by its title line."""
        tag = soup.select_one('meta[property="og:description"]')
        lines = [
            x.strip()
            for x in (str((tag.get("content") if tag else "") or "")).splitlines()
            if x.strip()
        ]
        if lines and _norm_title(lines[0]) == _norm_title(self.novel_title):
            lines = lines[1:]
        return " ".join(lines)

    @staticmethod
    def _toc_author(soup: BeautifulSoup) -> str:
        for text in soup.find_all(string=_WRITTEN_BY_TEXT_RE):
            m = _WRITTEN_BY_RE.match(str(text))
            if m and len(m.group("name")) <= _MAX_AUTHOR_LEN:
                return m.group("name").strip()
        return ""

    def _scan_posts(self, cat_id: int) -> tuple[set[int], int]:
        """Post ids whose body is only a removal notice, and the count of readable posts."""
        removed: set[int] = set()
        readable = 0
        for page in range(1, 51):
            data = self.get_json(
                f"{self.api}posts?categories={cat_id}&per_page=100&page={page}"
                "&_fields=id,content.protected,content.rendered"
            )
            if not isinstance(data, list) or not data:
                break
            for p in data:
                content = p.get("content") or {}
                if content.get("protected"):
                    continue
                text = " ".join(
                    re.sub(r"<[^>]+>", " ", content.get("rendered") or "").split()
                )
                if len(text) <= _MAX_REMOVAL_LEN and _REMOVAL_RE.search(text):
                    removed.add(p["id"])
                else:
                    readable += 1
            if len(data) < 100:
                break
        return removed, readable

    def search_novel(self, query: str) -> list[SearchResult]:
        cats = self._categories(f"&search={quote_plus(query)}", 1)
        return [
            self._cat_result(c) for c in cats if not self._is_removed(c.get("name"))
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # A removed novel is not listed. A category whose posts are all removal
        # notices has no chapters: not listed either.
        listed: list[Any] = []
        for cat in self._categories("&orderby=count&order=desc", 5):
            if self._is_removed(cat.get("name")):
                continue
            _, readable = self._scan_posts(cat["id"])
            if readable > 0:
                listed.append(self._cat_result({**cat, "count": readable}))
        return listed[offset : offset + limit]

    def read_novel_info(self) -> None:
        # One crawler can read several novels: clear what the previous novel set.
        self.novel_synopsis = ""
        self.novel_author = ""
        super().read_novel_info()
        if self._is_removed():
            raise LNException("removed at the rights holder's request")
        self.novel_title = _LANG_TAG_RE.sub("", self.novel_title or "").strip()
        removed, _ = self._scan_posts(self.novel_category()["id"])
        if removed:
            self.chapters = [
                c
                for c in self.chapters
                if (getattr(c, "extra", None) or {}).get("post_id") not in removed
            ]
            for i, chapter in enumerate(self.chapters, 1):
                chapter.id = i
        volumes: list[int] = []
        for chapter in self.chapters:
            title = (chapter.title or "").strip()
            m = _VOL_TITLE_RE.match(title)
            if m:
                chapter.volume = _as_int(m.group("vol"))
                chapter.title = m.group("rest").strip()
            else:
                m = _CHAPTER_TITLE_RE.match(title)
                if m:
                    chapter.title = m.group("rest").strip()
            if chapter.volume is not None and chapter.volume not in volumes:
                volumes.append(chapter.volume)
        self.volumes = [Volume(id=v) for v in volumes] or [Volume(id=1)]

    # -- body ---------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        if not post_id:
            raise LockedChapter(f"No post id: {chapter.url}")
        data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
        html = (data.get("content") or {}).get("rendered") or ""
        if self.locked_body_re and self.locked_body_re.search(html[:3000]):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        root = self.make_soup(html).body
        self._clean_body(root)
        text = self.cleaner.extract_contents(root)
        # The extractor leaves empty paragraphs behind; drop them. Re-running
        # the extractor would recreate some, so the cleaned fragment is returned.
        soup = cast(Tag, self.make_soup(text).body)
        for p in soup.find_all("p"):
            if not p.get_text(strip=True) and p.find("img") is None:
                p.decompose()
        return "".join(str(node) for node in soup.contents)

    def _clean_body(self, root: Any) -> None:
        blocks = [
            el
            for el in root.find_all(
                ["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote"]
            )
            if el.find(["p", "div", "li", "blockquote"]) is None
        ]
        for el in blocks:
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if _HEAD_RE.match(text) and len(text) <= _MAX_HEAD_LEN:
                el.decompose()
            break

        brand = self._brand
        for el in blocks:
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                if el.find("img") is None:
                    el.decompose()
                continue
            if len(text) > _MAX_WATERMARK_LEN:
                continue
            if _NAV_RE.search(text) and len(text) <= 120:
                el.decompose()
                continue
            credit = _CREDIT_RE.match(text)
            if credit and len(text) <= 200:
                role = credit.group("role") or credit.group("role2")
                self._record_credit(role, credit.group("name") or credit.group("name2"))
                el.decompose()
                continue
            if _LINK_RE.search(text) or _SIGNOFF_RE.search(text):
                el.decompose()
                continue
            if (
                brand
                and len(text) <= 200
                and brand in text.lower().replace(" ", "")
                and (_SITE_CREDIT_RE.search(text) or _SITE_VOICE_RE.search(text))
            ):
                el.decompose()

    def _record_credit(self, role: str, name: str) -> None:
        name = name.strip().rstrip(" .;,")
        # "Zen from Zen Translations": the group is what follows "from".
        if " from " in name.lower():
            name = re.split(r"\s+from\s+", name, flags=re.IGNORECASE)[-1].strip()
        if not name or len(name) > _MAX_CREDIT_NAME:
            return
        attr = "editors" if _EDITOR_ROLE_RE.search(role) else "translators"
        names = cast(list[Any] | None, getattr(self, attr, None))
        if names is None:
            names = []
            setattr(self, attr, names)
        if name not in names:
            names.append(name)


def _as_int(value: str) -> int | None:
    try:
        return int(float(value))
    except TypeError, ValueError:
        return None
