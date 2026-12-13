"""novelsetromans.eklablog.com — English-language novel translations (CUSTOM, Overblog/eklablog HTML).

The blog is trilingual: French, English and Spanish translations are posted side
by side. This source lists the **English** posts only. A post is English when its
title carries no French or Spanish marker (the site appends " - Français" /
" - Español" or writes "Chapitre" / "Capítulo"). Titles spell the same series a
little differently between posts ("Go to jail!" / "Go to Jail"), so a novel is
the group of English posts whose normalised series title matches.

- Discovery: the blog listing (``/``, ``/page/N`` until 404). Each listing entry is
  an ``h2.Post-title a``. The site lists no novel index with reliable language
  headings, so groups are built from the posts themselves.
- Chapters: posts titled "<series> Chapter N" (plus Prologue and Extras), ordered
  by N and then by post id (ids grow with publish date).
- Bodies: ``div.ob-section.ob-section-html`` on each post page. Translator and
  Patreon footer lines are removed.
- No paywall was found: the sampled post pages show full bodies and no lock icon.
- The site shows no author, cover, synopsis or status for a series, so those stay empty.
"""

import logging
import re
import unicodedata
from typing import Any, ClassVar
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://novelsetromans.eklablog.com"
_MAX_LIST_PAGES = 60  # the blog had 25 listing pages when this was written
_POST_ID = re.compile(r"-a(\d{9})/?$")
_NON_ENGLISH = re.compile(
    r"Fran[cç]ais|Espa[nñ]ol|Spanish|French|Chapitre|Cap[ií]tulo", re.IGNORECASE
)
_PART = re.compile(r"\s+(?:chapter|prologue|extras?|epilogue)\b.*$", re.IGNORECASE)
_NUMBER = re.compile(r"\bchapter\s*(\d+)\b", re.IGNORECASE)
# Plain strings only: the cleaner joins them into one alternation. The footer has a
# non-breaking space after "BY", hence \s.
_NAV = re.compile(
    r"\b(?:Next|Previous)\s+Chapter\b|\bList\s+of\s+Chapters\b", re.IGNORECASE
)
_BAD_TEXT = [
    r"(?i:^(?:<[^>]+>|[\s ])*$)",
    r"(?i:TRANSLATED\s+BY\s+http)",
    r"(?i:FIND\s+MORE\s+CHAPTERS\s+(?:ON|IN)\s+PATREON)",
    r"(?i:I\s+ONLY\s+UPLOAD\s+THE\s+TRANSLATIONS)",
    r"(?i:Sorry\s+for\s+the\s+trouble\s+to\s+everyone)",
    r"(?i:THERE\s+ARE\s+SOME\s+WEBSITES\s+THAT\s+HAVE\s+BEEN\s+USING\s+BOTS)",
    r"(?i:^(?:<[^>]+>|[\s ])*(?:previous|next)\s+chapter(?:<[^>]+>|[\s ])*$)",
    r"(?i:^(?:<[^>]+>|[\s ])*list\s+of\s+chapters(?:<[^>]+>|[\s ])*$)",
]


def _post_id(url: str) -> int:
    m = _POST_ID.search(url.rstrip("/"))
    return int(m.group(1)) if m else 0


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _order(title: str) -> int:
    if re.search(r"\bprologue\b", title, re.IGNORECASE):
        return 0
    m = _NUMBER.search(title)
    if m:
        return int(m.group(1))
    return 100000  # extras, epilogues and the like go after the numbered chapters


class NovelSetRomansCrawler(Crawler):
    base_url: ClassVar[list[Any]] = [_SITE + "/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self.cleaner.bad_text_regex.update(_BAD_TEXT)
        self._catalog_cache: dict[str, dict[str, Any]] | None = None
        self._key_by_post: dict[int, str] = {}

    # -- catalog ------------------------------------------------------- #

    def _listing_page(self, page: int) -> list[tuple[str, str]]:
        url = f"{_SITE}/" if page == 1 else f"{_SITE}/page/{page}"
        soup = self.make_soup(self.get_response(url).text)
        out: list[SearchResult] = []
        for h in soup.select("h2.Post-title a[href]"):
            out.append(SearchResult(**(h["href"], h.get_text(" ", strip=True))))
        return out

    def _catalog(self) -> dict[str, dict[str, Any]]:
        if self._catalog_cache is not None:
            return self._catalog_cache

        seen: dict[str, tuple[str, str]] = {}
        for page in range(1, _MAX_LIST_PAGES + 1):
            try:
                entries = self._listing_page(page)
            except Exception as e:
                # the blog answers 404 past its last listing page
                if "404" in str(e):
                    break
                raise
            new = [(u, t) for u, t in entries if _post_id(u) and u not in seen]
            for u, t in new:
                seen[u] = (u, t)
            if not new:
                break

        groups: dict[str, dict[str, Any]] = {}
        for url, title in seen.values():
            if _NON_ENGLISH.search(title):
                continue
            m = _PART.search(title)
            if not m and not re.search(
                r"\bprologue\b|\bchapter\b", title, re.IGNORECASE
            ):
                continue
            series = title[: m.start()] if m else title
            series = series.strip(" -~:")
            # "Fiancée" and "Fiance" are the same series; fold double e for grouping only
            key = _norm(series).replace("ee", "e")
            if not key:
                continue
            group = groups.setdefault(key, {"title": series, "posts": []})
            group["posts"].append(
                {
                    "url": url,
                    "title": title,
                    "id": _post_id(url),
                    "order": _order(title),
                }
            )

        # A stub group (a title cut short, e.g. "Since I wasn't a Saint" for a post of
        # "Since I wasn't a Saint, I decided to become a cook") joins the longest series whose
        # key extends it by whole words, but only when that series holds more posts.
        for key in sorted(groups, key=len):
            stub = groups.get(key)
            if stub is None or len(stub["posts"]) > 2:
                continue
            targets = [
                k
                for k, g in groups.items()
                if k.startswith(key + " ") and len(g["posts"]) > len(stub["posts"])
            ]
            if not targets:
                continue
            target = max(targets, key=lambda k: len(groups[k]["posts"]))
            groups[target]["posts"].extend(stub["posts"])
            del groups[key]

        self._key_by_post = {}
        for key, group in groups.items():
            group["posts"].sort(key=lambda p: (p["order"], p["id"]))
            for p in group["posts"]:
                self._key_by_post[p["id"]] = key
        self._catalog_cache = groups
        return groups

    # -- listings ------------------------------------------------------ #

    def search_novel(self, query: str) -> list[SearchResult]:
        q = _norm(query)
        if not q:
            return []
        return [r for r in self.browse_novels(0, 10_000) if q in _norm(r.title)][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        groups = self._catalog()
        items = sorted(groups.values(), key=lambda g: g["title"].lower())
        out: list[SearchResult] = []
        for g in items[offset : offset + limit]:
            first = g["posts"][0]
            out.append(
                SearchResult(
                    title=g["title"],
                    url=first["url"],
                    info=f"{len(g['posts'])} posts",
                )
            )
        return out

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        groups = self._catalog()
        post_id = _post_id(urlparse(self.novel_url).path)
        key = self._key_by_post.get(post_id)
        if key is None:
            raise LNException(f"Novel not found: {self.novel_url}")
        group = groups[key]

        self.novel_title = group["title"]
        self.novel_author = None
        self.novel_synopsis = ""
        self.status = NovelStatus.unknown

        for i, p in enumerate(group["posts"], start=1):
            self.chapters.append(Chapter(id=i, url=p["url"], title=p["title"]))

    # -- body ---------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.make_soup(self.get_response(chapter.url).text)
        body = soup.select_one("div.ob-section.ob-section-html")
        if body is None:
            raise LNException(f"Chapter body not found: {chapter.url}")
        # the Previous/Next/List-of-Chapters bar is a table inside the body container
        for table in body.select("table"):
            if _NAV.search(table.get_text(" ", strip=True)):
                table.decompose()
        return self.cleaner.extract_contents(body)
