"""marooncloud.blogspot.com - English translations of web novels, Blogger.

The blog has no labels and no novel pages, so a novel is found from its post titles: the text
before the chapter marker ("Chapter N", or a trailing " - N") is the novel's name. The whole
post feed is walked once (sequential requests, ``start-index`` advanced by what each page
returns) and cached on disk for a week; search and browse read that cache, and it is built by
``warm_catalog``. A novel needs at least two posts to be listed. Posts without a novel name
(announcements) are not listed.

Chapters are read from the post page. Translator and editor credit lines and navigation are
removed from the chapter text and recorded as translators / editors. Translator notes are kept.
A post with no chapter marker ("The Evil Cub ...", "It Turns out ... [Quick Wear]") is attached to the
known novel whose name its title starts with, when its body is long enough to be a chapter, and is
placed by date among the numbered chapters. Off-site chapters are not read.
"""

import logging
import random
import re
import time
from collections import OrderedDict
from datetime import timedelta
from html import unescape
from typing import Any, ClassVar
from urllib.parse import unquote, urlparse

from slugify import slugify

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

_MAX_PAGES = 60  # 150 posts per request: the cap is far above the post count
_MIN_CHAPTERS = 2  # a novel has at least this many posts
_BLOCKS = ["p", "div", "span", "center", "h2", "h3", "h4"]
_BODY = "div.post-body.entry-content, div.post-body, .entry-content, .prose"
# A post with no chapter marker is a chapter of a novel only with a body this long (announcements are shorter).
_LOOSE_MIN = 300

# The novel name is the text before a chapter marker, or before a trailing " - <number>".
_MARKER = re.compile(
    r"^(?P<name>.+?)\s*[—–:|-]?\s*(?:Chapter|Ch\.|Episode|Volume|Vol\.|Part|Prologue|Epilogue)\b",
    re.IGNORECASE,
)
_NUMBERED = re.compile(r"^(?P<name>.+?)\s*[-–—]\s*(?P<num>\d+(?:\.\d+)?)\s*$")
_NUMBER = re.compile(r"(\d+(?:\.\d+)?)")
_ROLES = r"TLC?|PR|Translators?|Editors?|Proofreaders?|Cleaners?"
_CREDIT = re.compile(rf"^\s*(?:{_ROLES})\s*:\s*[^.!?]{{1,60}}$", re.IGNORECASE)
_CREDIT_PAIR = re.compile(
    rf"\b({_ROLES})\s*:\s*([^.!?]{{1,60}}?)(?=\s+(?:{_ROLES})\s*:|$)", re.IGNORECASE
)
_NAV_WORDS = {
    "previous",
    "prev",
    "next",
    "toc",
    "index",
    "chapter",
    "post",
    "back",
    "home",
}
_NAV_JUNK = re.compile(r"[\[\]|•·/→←»«<>]+")


def _is_nav(t: str) -> bool:
    words = _NAV_JUNK.sub(" ", t or "").lower().split()
    return bool(words) and len(words) <= 6 and all(w in _NAV_WORDS for w in words)


_NAME = re.compile(r"^[A-Z][\w'’.\-]*(?:\s+[A-Z][\w'’.\-]*){0,2}$")


def _credits(t: str) -> list[tuple[Any, ...]]:
    """(role, [names]) pairs of a credit line; a translator's note is not a credit."""
    if not _CREDIT.match(t):
        return []
    out: list[Any] = []
    for label, value in _CREDIT_PAIR.findall(t):
        names = [x.strip(" .") for x in re.split(r"\s*(?:&|/|,|\band\b)\s*", value)]
        names = [x for x in names if x and _NAME.match(x) and not re.search(r"\d", x)]
        if names:
            out.append((label, names))
    return out


def _name_and_number(title: str) -> tuple[Any, ...]:
    """(novel name, chapter number text or '') for a post title, or (None, '')."""
    t = unescape(title or "").strip()
    m = _MARKER.match(t)
    if m:
        name = m.group("name").strip(" -–—:|~")
        rest = t[m.end() :]
        n = _NUMBER.search(rest)
        return (name or None), (n.group(1) if n else "")
    m = _NUMBERED.match(t)
    if m:
        return m.group("name").strip(" -–—:|~") or None, m.group("num")
    return None, ""


def _chapter_title(title: str, novel: str) -> str:
    t = unescape(title or "").strip()
    rest = re.sub(
        rf"^{re.escape(novel)}\s*[-–—:|]*\s*", "", t, flags=re.IGNORECASE
    ).strip()
    if rest and re.fullmatch(r"\d+(?:\.\d+)?", rest):
        return f"Chapter {rest}"
    return rest or t


def _text(el: Any) -> str:
    return " ".join(el.get_text(" ", strip=True).split())


def _alt_link(entry: dict[str, Any]) -> str | None:
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"), None
    )


def _order(ch: dict[str, Any]) -> tuple[Any, ...]:
    n = float(ch["n"]) if ch.get("n") else None
    return (0, n, ch["p"]) if n is not None else (1, 0.0, ch["p"])


def _words(s: str) -> list[str]:
    return re.findall(r"\w+", s.lower())


def _owner(title: str, groups: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The novel whose name (two words or more) the title starts with, word by word; the longest wins."""
    tw = _words(title)
    best, best_len = None, 0
    for name, g in groups.items():
        nw = _words(name)
        if len(nw) >= 2 and len(nw) > best_len and tw[: len(nw)] == nw:
            best, best_len = g, len(nw)
    return best


def _insert_by_date(chapters: list[dict[str, Any]], post: dict[str, Any]) -> None:
    """Insert after the last chapter published on or before the post; first if there is none."""
    pos = 0
    for i, ch in enumerate(chapters):
        if ch["p"] <= post["p"]:
            pos = i + 1
    chapters.insert(pos, post)


class MaroonCloudCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://marooncloud.blogspot.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- catalog ------------------------------------------------------- #

    def _walk_feed(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        seen = set()
        start = 1
        total: int | None = None
        for page in range(_MAX_PAGES):
            if page:
                time.sleep(random.uniform(0.5, 1.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            data = self.get_json(
                f"{self.home_url}feeds/posts/default?alt=json&max-results=150&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(e)
                    new += 1
            if not batch or new == 0 or (total and len(seen) >= total):
                break
            start += len(batch)
        else:
            raise LNException(f"Post feed exceeds {_MAX_PAGES} pages")
        if total and len(entries) < total:
            raise LNException(f"Post feed incomplete: {len(entries)} of {total} posts")
        return entries

    def _add_credits(self, g: dict[str, Any], content: str) -> None:
        for el in self.make_soup(content).find_all(["p", "div", "span"]):
            for label, names in _credits(_text(el)):
                target = g["tl"] if label.upper().startswith("TL") else g["ed"]
                target.extend(x for x in names if x not in target)

    def _build_catalog(self) -> list[dict[str, Any]]:
        groups: OrderedDict[str, dict[str, Any]] = OrderedDict()
        loose: list[
            tuple[Any, ...]
        ] = []  # (post, body) of posts with no chapter marker
        for e in self._walk_feed():
            raw = e.get("title", {}).get("$t", "")
            name, number = _name_and_number(raw)
            link = _alt_link(e)
            if not link:
                continue
            content = e.get("content", {}).get("$t", "")
            post = {
                "t": unescape(raw).strip(),
                "u": link,
                "n": number,
                "p": e.get("published", {}).get("$t", ""),
            }
            if not name:
                loose.append((post, content))
                continue
            g = groups.setdefault(
                name, {"name": name, "chapters": [], "loose": [], "tl": [], "ed": []}
            )
            self._add_credits(g, content)
            g["chapters"].append(post)
        for post, content in loose:
            owner = _owner(post["t"], groups)
            if owner is None or len(_text(self.make_soup(content))) < _LOOSE_MIN:
                continue
            self._add_credits(owner, content)
            g["loose"].append(post)
        out: list[Any] = []
        for g in groups.values():
            chapters = sorted(g["chapters"], key=_order)
            for post in sorted(g["loose"], key=lambda c: c["p"]):
                _insert_by_date(chapters, post)
            if len(chapters) < _MIN_CHAPTERS:
                continue
            g["chapters"] = chapters
            del g["loose"]
            out.append(g)
        if not out:
            raise LNException("No novels found in the post feed")
        return out

    def _catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            "marooncloud_novels_v2",  # v2: unnumbered posts attached; older caches lack them
            self._build_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def warm_catalog(self) -> int:
        return len(self._catalog(build=True))

    def _novel_url(self, name: str) -> str:
        return f"{self.home_url}{slugify(name)}/"

    def _result(self, g: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=g["name"],
            url=self._novel_url(g["name"]),
            info=f"{len(g['chapters'])} chapters",
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        out = [
            self._result(g)
            for g in self._catalog()
            if all(t in g["name"].lower() for t in terms)
        ]
        return out[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        groups = sorted(self._catalog(), key=lambda g: -len(g["chapters"]))
        return [self._result(g) for g in groups[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        group = next((g for g in self._catalog() if slugify(g["name"]) == slug), None)
        if group is None:
            raise LNException(f"No novel found for slug '{slug}'")
        self.novel_title = group["name"]
        self.translators = list(group["tl"])
        self.editors = list(group["ed"])
        self.volumes = [Volume(id=1)]
        for ch in group["chapters"]:
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=_chapter_title(ch["t"], group["name"]),
                    url=ch["u"],
                    volume=1,
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(_BODY)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in body.find_all(_BLOCKS):
            t = _text(el)
            if _credits(t) or _is_nav(t):
                el.decompose()
        return self.cleaner.extract_contents(body)
