"""Dark Translations (darktranslations.wordpress.com) - static WordPress.com pages.

No REST API. Each novel is a page at ``/<slug>/``. Its entry content links the
chapters, but not all of them: the site sitemap also lists chapter pages the
novel page leaves out. Chapters are the union of both, ordered by volume
(``/volume-N/`` in the URL), then chapter number and suffix (``-i``, ``a``...).
Novels are the top-level pages linked from the home page; there is no search,
so ``search_novel`` filters that list.
"""

import logging
import re
from typing import Any, ClassVar
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)
_SITE = "https://darktranslations.wordpress.com"

# Top-level home-page links that are not serialised novels.
_NOT_NOVELS = {
    "about",
    "author",
    "donations",
    "more-novels",
    "recruitment",
    "staff",
    "page",
}
# A trailing language tag in a page title, e.g. "Title (EN)": editions of one novel.
_EDITION_RE = re.compile(r"\s*\([A-Za-z]{2,3}\)$")
# Chapter pages: "prologue" or "chapter-<n>" with an optional "-i"/"-ii" or
# letter suffix. Range pages such as "chapter-1-100" do not match.
_LEAF_RE = re.compile(r"^(?:(prologue)|chapter-(\d+)(?:-(i{1,2})|([a-z]))?)$")
# Credit, greeting and navigation blocks, removed from chapter bodies. A block is
# matched whole (under 400 chars) and anchored to its start, so prose that merely
# mentions "next chapter" or "Dark Translations" stays.
_CREDIT_RE = re.compile(
    r"translat(?:ed|ions?|ors?)(?:\s+by)?\s*(?:\([^)]*\)\s*)?[:,]"  # Translated By: / Translators:
    r"|tlc(?:['’]?ed)?(?:\s+by)?\s*[:,]"  # TLC: / TLCed by:
    r"|tl['’]?ed(?:\s+by)?\s*[:,]"  # TL'ed by:
    r"|tl\s+checked\b|translation\s+checked\b"
    r"|edit(?:ed|ors?)(?:\s+by)?\s*(?:\([^)]*\)\s*)?[:,]"  # Edited by: / Editors,
    r"|(?:proofread|typeset)\w*(?:\s+by)?\s*[:,]"
    r"|imported\s+from\b|big thanks\b"
    r"|\[(?:en|ed|tl|tlc)\s*:[^\]]*\bplease thank\b"  # [EN: M2t5: Please thank ...]
    r"|\S{1,30}:\s*this is (?:translated|tl)\b"  # "Name: this is translated by ..."
    r"|translat(?:ed|ions?|ors?)\s+by\s+(?-i:[A-Z][\w'’.\-]*)"
    r"(?:(?:\s*,\s*|\s+and\s+|\s*&\s*)(?-i:[A-Z][\w'’.\-]*)){0,3}[\s.!~\-—–=*_·•|]*$"  # "Translated by <Name>" (no colon)
    r"|(?:\S+\s+){0,3}tl['’]?er\s*:"  # "<Name>'s <Title> TL'er: ..."
    r"|tlc\b[^:]{0,20}\bby\s*:",  # "Some (unwilling) TLC action by: ..."
    re.IGNORECASE,
)
# "TL: Ruze, GX" / "ED: Miki": a label whose value is a short name list (not a translator note).
_LABEL_RE = re.compile(
    r"(?:tl|tlc|ed)\s*(?:['’]?er|['’]?ed)?\s*:\s*(.+)$", re.IGNORECASE
)
_FUNC_WORDS = {
    "is",
    "are",
    "was",
    "were",
    "be",
    "an",
    "a",
    "the",
    "this",
    "that",
    "these",
    "so",
    "uses",
    "here",
    "of",
    "to",
    "it",
    "in",
    "on",
    "at",
    "for",
    "from",
    "with",
    "like",
    "i",
    "we",
    "you",
    "his",
    "her",
    "their",
    "its",
    "my",
    "our",
    "your",
    "also",
    "means",
    "has",
    "have",
    "had",
    "not",
    "will",
    "can",
    "if",
    "but",
    "or",
    "some",
    "all",
    "more",
    "just",
    "only",
}
_THANKS_RE = re.compile(
    r"^(?:(?:oh and|and|please|remember to(?: say)?|say|don'?t forget to)\s+)?thanks?\s+(?:to\s+|the\s+|our\s+)+"
    r"(?:two\s+)?editors?\b.{0,40}$",
    re.IGNORECASE,
)
# Greetings: a speaker label, then "Hi"/"Hai"/"Hey" with a welcome or chapter word.
_GREET_RE = re.compile(
    r"(?:[\w.]{1,20}:\s*)?(?:(?:hi+|hai+|hey+|hihi+|heho)\b[\s~!,.]*)+", re.IGNORECASE
)
_GREET_WORD_RE = re.compile(
    r"welcome|enjoy|\bchapter|dark ?tl|translations\b|\bhere\b", re.IGNORECASE
)
_GREET_HELLO_RE = re.compile(
    r"(?:[\w.]{1,20}:\s*)?(?:(?:hello|hi|hey) (?:all|everyone|everybody|guys)|hello,? this is"
    r"|welcome to (?:dark ?translations|itranslateln)|merry christmas"
    r"|happy (?:new year|holidays))\b[\s~!,.:\-]*"
    r"(?:enjoy (?:the|your|this) (?:next |bonus )?(?:chapter|read)\b[\s~!,.]*)?$",
    re.IGNORECASE,
)
_SIGNOFF_RE = re.compile(
    r"enjoy (?:the|your|this) (?:next |bonus )?(?:chapter|read)\b", re.IGNORECASE
)
_WIDGET_RE = re.compile(
    r"share (?:this:?|on (?:facebook|twitter|pinterest|tumblr|reddit|whatsapp|email|linkedin))$"
    r"|(?:like|related|loading\.*)$",
    re.IGNORECASE,
)
_NAV_WORDS = {
    "previous",
    "next",
    "prev",
    "chapter",
    "prologue",
    "toc",
    "table",
    "of",
    "contents",
    "main",
    "page",
    "post",
    "back",
    "index",
    "home",
}
_NAV_ANCHOR = {"previous", "next", "prev", "toc", "table"}
_SYN_STOP_RE = re.compile(
    r"(?i)^(volume \d+|chapter|\[chapter|prologue|share this|english names|chinese names|original name)"
)
_VOL_RE = re.compile(r"/volume-\d+")
_CREDIT_SCAN = 5  # chapters scanned for translator and editor credits
_TRANSLATOR_RE = re.compile(
    r"^(?:translat(?:ed|ors?)(?:\s+by)?|tl(?:c)?['’]?ed(?:\s+by)?)\s*[:,]\s*(.+)$",
    re.IGNORECASE,
)
_EDITOR_RE = re.compile(
    r"(?:^|\s)edit(?:ed|ors?)(?:\s+by)?\s*[:,]\s*(.+)$", re.IGNORECASE
)
_TEASER_RE = re.compile(
    r"void translations|teaser project|credit goes to", re.IGNORECASE
)
_NAME_RE = re.compile(r"^[A-Z][\w.'’\-]*(?:\s+[A-Z][\w.'’\-]*)*$")
_NOT_NAME_RE = re.compile(
    r"\b(?:no ?one|nobody|someone|anyone|more|probably|none)\b", re.IGNORECASE
)
_MAX_SITEMAPS = 10


def _is_name_list(value: Any) -> bool:
    """True when a credit value is a short list of names (no sentence words)."""
    tokens = re.findall(r"[^\s,&()]+", value)
    if not tokens or len(tokens) > 8 or not all(t[0].isalpha() for t in tokens):
        return False
    if len(tokens) > 1 and value.rstrip().endswith("."):
        return False
    return not any(t.lower().rstrip(".") in _FUNC_WORDS for t in tokens)


def _is_noise(text: str) -> bool:
    """True when one line is a credit, greeting, sign-off, share widget or chapter-nav line."""
    text = re.sub(r"^[\s\-—–=~*_·•|]+", "", " ".join(text.split()))
    if not text:
        return False
    if len(text) < 400 and (_CREDIT_RE.match(text) or _WIDGET_RE.match(text)):
        return True
    m = _LABEL_RE.match(text)
    if m and len(text) < 160 and _is_name_list(m.group(1)):
        return True
    if len(text) < 200 and _THANKS_RE.search(text):
        return True
    if _GREET_HELLO_RE.match(text) and len(text) < 900:
        return True
    if _GREET_RE.match(text) and len(text) < 200 and _GREET_WORD_RE.search(text):
        return True
    if len(text) < 150 and _SIGNOFF_RE.search(text):
        return True
    words = set(re.findall(r"[^\W_]+", text.lower()))
    return len(text) < 400 and bool(words & _NAV_ANCHOR) and words <= _NAV_WORDS


def _line_groups(el: Any) -> list[Any]:
    """Nodes of a leaf block, split into lines at <br> (a line keeps its <br>).

    Inline wrappers that hold a <br> (a <span> around the whole chapter head, as on
    some pages) are walked into, so their lines split too.
    """
    groups: list[list[Any]] = [[]]

    def walk(node: Any) -> None:
        for child in list(node.children):
            if getattr(child, "name", None) == "br":
                groups[-1].append(child)
                groups.append([])
            elif getattr(child, "name", None) and child.find("br") is not None:
                walk(child)
            else:
                groups[-1].append(child)

    walk(el)
    return [g for g in groups if g]


def _group_text(group: Any) -> str:
    parts = [
        n.get_text(" ", strip=True) if hasattr(n, "get_text") else str(n) for n in group
    ]
    return " ".join(" ".join(parts).split())


def _is_leading_heading(text: str) -> bool:
    """A chapter heading such as "Chapter 32: ...", after an optional 《Novel》 prefix."""
    core = re.sub(r"^《[^》]*》\s*", "", text)
    return len(text) < 100 and bool(re.match(r"(?i)^(chapter|prologue|volume)\b", core))


def _names(raw: Any) -> Any:
    """Names from a credit value: drops "(notes)", the TLC/editor tail and non-names."""
    raw = re.sub(r"\([^)]*\)?", "", raw)
    raw = re.split(
        r"\s+(?:TLC|TL|Editors?|Proof\w*|Typeset\w*)\b",
        raw,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    names: list[Any] = []
    for part in re.split(r",|&|\band\b|\bby\b", raw, flags=re.IGNORECASE):
        name = " ".join(part.split()).strip(" .-—–")
        if (
            name
            and _NAME_RE.match(name)
            and not _NOT_NAME_RE.search(name)
            and name not in names
        ):
            names.append(name)
    return names


def _blurb(lines: Any) -> str:
    """Lead lines of a page before its first volume or chapter heading: the synopsis of a
    page that has no "Synopsis:" label. Bylines, notes and widgets are left out."""
    out: list[Any] = []
    for line in lines:
        if _SYN_STOP_RE.match(line) or re.match(r"(?i)share\b", line):
            break
        if (
            not line
            or re.match(r"(?i)(by\s*:?\s+[A-Z]|original name)", line)
            or _is_noise(line)
        ):
            continue
        out.append(line)
    return "\n".join(out)


def _page_info(lines: Any) -> tuple[Any, ...]:
    """Author, alternative titles and synopsis from a page's text lines."""
    author, alt_titles, synopsis = "", [], []
    syn_started = syn_done = False
    for line in lines:
        if not author:
            # "by" then a capitalised name ("Tang Jia San Shao 唐家三少, the author of ...").
            m = re.match(r"(?i:by)\s*:?\s+([A-ZÀ-ɏ一-鿿].*)$", line)
            if m:
                author = m.group(1).split(", ")[0].strip()
        m = re.match(r"(?i)^original name\s*:\s*(.+)$", line)
        if m:
            alt_titles = [m.group(1).strip()]
        if not syn_started:
            syn_started = bool(re.match(r"(?i)^(synopsis|sypnosis)\s*:?$", line))
            continue
        if not syn_done and _SYN_STOP_RE.match(line):
            syn_done = True
        if not syn_done and not _is_noise(line):
            synopsis.append(line)
    return author, alt_titles, "\n".join(s for s in synopsis if s)


def _clean_segment(seg: Any) -> str:
    """A URL path segment with %20 and whitespace removed (for matching only)."""
    return re.sub(r"%20|\s", "", unquote(seg))


def _leaf_key(url: str) -> Any:
    """(volume, number, suffix) for a chapter URL, or None for other pages."""
    parts = [_clean_segment(p) for p in urlparse(url).path.strip("/").split("/")]
    m = _LEAF_RE.match(parts[-1]) if len(parts) >= 2 else None
    if not m:
        return None
    vols = re.findall(r"/volume-(\d+)", "/" + "/".join(parts))
    vol = int(vols[-1]) if vols else 1
    if m.group(1):
        return vol, 0, "", "Prologue"
    num = int(m.group(2))
    suffix = m.group(3) or m.group(4) or ""
    title = f"Chapter {num}" + (f" {suffix.upper()}" if suffix else "")
    return vol, num, suffix, title


class DarkTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://darktranslations.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._top_cache: list[tuple[str, str, BeautifulSoup]] | None = None

    def _top_pages(self) -> Any:
        """Top-level pages linked from the home page: (url, link text, soup). Read once."""
        if self._top_cache is None:
            soup = self.get_soup(self.base_url[0])
            links, seen = [], set()
            for a in soup.select("a[href]"):
                parsed = urlparse(self.absolute_url(a["href"]))
                if not parsed.netloc.endswith("darktranslations.wordpress.com"):
                    continue
                path = parsed.path.strip("/")
                title = a.get_text(" ", strip=True)
                if not title or not path or "/" in path or path in seen:
                    continue
                if path in _NOT_NOVELS or re.match(r"chapters?(?:-|$)", path):
                    continue
                seen.add(path)
                links.append((f"{_SITE}/{path}/", title))
            self._top_cache = [(url, title, self.get_soup(url)) for url, title in links]
        return self._top_cache

    def _home_novels(self) -> list[Any]:
        """Top-level pages that carry chapter links of their own: a page with none (a hub,
        a placeholder) is not a novel to read. Editions of one novel (titles equal but for
        a trailing language tag) make one entry: the edition with the most chapter links."""
        best: dict[
            str, Any
        ] = {}  # title stem -> (chapter count, result); a stem keeps its first position
        for url, title, soup in self._top_pages():
            slug = urlparse(url).path.strip("/")
            keys = {
                k[:3] for k in map(_leaf_key, self._page_chapter_urls(soup, slug)) if k
            }
            if not keys:
                continue
            stem = _EDITION_RE.sub("", title).strip().casefold()
            if stem not in best or len(keys) > best[stem][0]:
                best[stem] = (len(keys), SearchResult(title=title, url=url))
        return [result for _, result in best.values()]

    def search_novel(self, query: str) -> list[SearchResult]:
        query = query.lower()
        return [
            r
            for r in self._home_novels()
            if query in r.title.lower() or query in r.url.lower()
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._home_novels()[offset : offset + limit]

    def _hub_info(self) -> tuple[Any, ...]:
        """Author and synopsis from a top-level page that links to this novel's page (a hub
        or series index). Empty strings when no such page carries them."""
        target = self.novel_url.rstrip("/")
        for url, _, soup in self._top_pages():
            entry = soup.select_one("div.entry-content")
            if entry is None or url.rstrip("/") == target:
                continue
            links = {
                self.absolute_url(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                for a in entry.select("a[href]")
            }
            if target not in links:
                continue
            lines = [ln.strip() for ln in entry.get_text("\n", strip=True).split("\n")]
            author, _, synopsis = _page_info(lines)
            if author or synopsis:
                return author, synopsis
        return "", ""

    def _page_chapter_urls(self, soup: BeautifulSoup, slug: str) -> Any:
        entry = soup.select_one("div.entry-content") or soup
        urls: list[Any] = []
        for a in entry.select("a[href]"):
            url = (
                self.absolute_url(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                + "/"
            )
            if _clean_segment(urlparse(url).path.strip("/").split("/")[0]) == slug:
                urls.append(url)
        return urls

    def _sitemap_chapter_urls(self, slug: str) -> list[Any]:
        soup = self.get_soup(f"{_SITE}/sitemap.xml")
        sitemaps = [soup]
        if soup.find("sitemapindex"):
            children = [loc.get_text(strip=True) for loc in soup.find_all("loc")]
            if len(children) > _MAX_SITEMAPS:
                logger.warning(
                    "sitemapindex lists %d sitemaps; reading the first %d",
                    len(children),
                    _MAX_SITEMAPS,
                )
                children = children[:_MAX_SITEMAPS]
            sitemaps = [self.get_soup(u) for u in children]
        locs = [loc.get_text(strip=True) for s in sitemaps for loc in s.find_all("loc")]
        prefix = f"{_SITE}/{slug}/"
        return [u.rstrip("/") + "/" for u in locs if u.startswith(prefix)]

    def _volume_names(self, lines: Any) -> Any:
        """Map volume number -> name. Accepts "Volume N <<Name>>" on one line, or
        "Volume N" followed by a name line; anything else keeps "Volume N"."""
        names: dict[int, str] = {}
        for i, line in enumerate(lines):
            m = re.fullmatch(
                r"Volume\s+(\d+)(?:\s*<<\s*(.+?)\s*>>)?",
                " ".join(line.split()),
                re.IGNORECASE,
            )
            if not m:
                continue
            if m.group(2):
                name = m.group(2)
            elif i + 1 < len(lines):
                name = " ".join(lines[i + 1].split())
            else:
                continue
            if (
                re.search(r"[A-Za-z]", name)
                and "|" not in name
                and len(name) <= 80
                and not re.match(r"(Volume|Chapter|Prologue)\b", name, re.IGNORECASE)
            ):
                names.setdefault(int(m.group(1)), name)
        return names

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        slug = urlparse(self.novel_url).path.strip("/").split("/")[0]

        h1 = soup.select_one("h1.entry-title") or soup.select_one("h1")
        self.novel_title = h1.get_text(" ", strip=True) if h1 else ""

        og_image = soup.select_one("meta[property='og:image']")
        if og_image and og_image.get("content"):
            self.novel_cover = str(og_image["content"]).split("?")[0]

        entry = soup.select_one("div.entry-content")
        lines = (
            [ln.strip() for ln in entry.get_text("\n", strip=True).split("\n")]
            if entry
            else []
        )

        author, alt_titles, synopsis = _page_info(lines)
        if not author or not synopsis:
            # A novel page may lack its author or synopsis: a hub page that links to it may carry them.
            hub_author, hub_synopsis = self._hub_info()
            author = author or hub_author
            synopsis = synopsis or hub_synopsis
        if not synopsis:
            synopsis = _blurb(lines)
        self.novel_author = author
        self.alternative_titles = alt_titles
        self.novel_synopsis = synopsis

        # Union of the sitemap's and the page's chapter links, one URL per chapter
        # key. Sitemap first, so its URL wins a key both lists share: a page may link one
        # volume's chapters under another volume's path, and that link must not take the key.
        by_key: dict[str, Any] = {}
        no_volume: list[Any] = []
        for url in self._sitemap_chapter_urls(slug) + self._page_chapter_urls(
            soup, slug
        ):
            key = _leaf_key(url)
            if not key:
                continue
            if not _VOL_RE.search(url):
                no_volume.append(url)
            by_key.setdefault(key[:3], (key, url))
        if no_volume:
            logger.info(
                "%d chapter URLs of %s have no /volume-N/; volume taken from the chapter key",
                len(no_volume),
                self.novel_url,
            )
        if not by_key:
            raise LNException(f"No chapter links found on {self.novel_url}")

        keyed = sorted(by_key.values(), key=lambda x: x[0][:3])
        names = self._volume_names(lines)
        vol_ids: dict[str, Any] = {}
        for (vnum, *_), _ in keyed:
            vol_ids.setdefault(vnum, len(vol_ids) + 1)
        self.volumes = [
            Volume(id=vid, title=names.get(vnum, f"Volume {vnum}"))
            for vnum, vid in vol_ids.items()
        ]
        self.chapters = [
            Chapter(id=i, url=url, title=key[3], volume=vol_ids[key[0]])
            for i, (key, url) in enumerate(keyed, 1)
        ]

        # Translator and editor credits: from the first chapters that name them.
        self.translators, self.editors = self._credits(self.chapters[:_CREDIT_SCAN])
        if not self.novel_synopsis:
            # The credits scan leaves a chapter page as last_soup; core's fallback would
            # copy that page's meta description (the chapter-1 opening) as the synopsis.
            self.last_soup = None

    def _credits(self, chapters: Any) -> tuple[Any, ...]:
        """Translators and editors, from the first chapters that print them.

        A chapter that names a teaser project gives no translators: its "Translated By"
        line credits another group's work, not this site's translators.
        """
        translators: list[str] = []
        editors: list[str] = []
        for chapter in chapters:
            if translators and editors:
                break
            entry = self.get_soup(chapter.url).select_one("div.entry-content")
            if entry is None:
                continue
            lines = [
                " ".join(ln.split())
                for ln in entry.get_text("\n", strip=True).split("\n")
            ]
            teaser = any(_TEASER_RE.search(ln) for ln in lines)
            for ln in lines:
                m = _TRANSLATOR_RE.match(ln)
                if m and not translators and not teaser:
                    translators = _names(m.group(1))
                m = _EDITOR_RE.search(ln)
                if m and not editors:
                    editors = _names(m.group(1))
        return translators, editors

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.entry-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in body.select(
            "div.sharedaddy, div.jp-relatedposts, script, style, form, iframe"
        ):
            el.decompose()
        # Credits, greetings and nav are removed line by line: a <p>/<div> leaf is split
        # at <br>, so prose sharing a block with a greeting stays. A wrapper is skipped;
        # its leaf blocks are checked instead. The first heading line ("Chapter 32: ...")
        # repeats the title the downloader adds, so it goes too.
        seen_text = False
        for el in body.find_all(["p", "div"]):
            if el.find(["p", "div"]) is not None:
                continue
            touched = False
            for group in _line_groups(el):
                text = _group_text(group)
                if not text:
                    continue
                if (not seen_text and _is_leading_heading(text)) or _is_noise(text):
                    for node in group:
                        node.extract()
                    touched = True
                else:
                    seen_text = True
            if touched and not el.get_text(strip=True):
                el.decompose()
        return self.cleaner.extract_contents(body)
