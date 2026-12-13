"""kaede726.blogspot.com: Blogger blog of a translator (official light novels).

Page-based: each static page of the blog's pages feed that links to chapter posts is a
novel, with the linked posts as chapters (link text = chapter title, "Volume N" headings
= volumes). A page whose posts are already claimed by a larger page (a grab-bag or a
shared page) is dropped. Labels are not used: a novel is spread over several labels.
"""

import re
from typing import Any, ClassVar, cast
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult, Volume

#: early-access teasers of Ko-fi / membership posts
_LOCKED_RE = re.compile(
    r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE
)
#: credit and notice lines the blog adds under chapters ("Translation: X", "Reposts are ...")
_CREDIT = r"(?i:^\s*(translation|scans provided by|editor)\s*:|^\s*reposts are prohibited|^\s*support the official release|^\s*-{3,}\s*$)"
#: blurb-free text blocks: notices, author/illustrator/store lines, "All translations ..."
_LABEL_RE = re.compile(
    r"^\s*\*|\b(author|illustrator|where to buy):|^\s*(notice|translations?\b|all translations|volume \d|latest revision)",
    re.IGNORECASE,
)
_VOLUME_RE = re.compile(r"^Volume (\d+)$")
assert _VOLUME_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
assert _VOLUME_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker


class KaedeCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://kaede726.blogspot.com/"]
    language = "en"
    has_mtl = False
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        # previous/next navigation line under each chapter
        self.cleaner.bad_text_regex.add(
            r"(?i:^[\s←→]*((previous|next) chapter[\s←→]*)+$)"
        )
        self.cleaner.bad_text_regex.add(_CREDIT)

    # -- catalog ------------------------------------------------------- #

    def _post_re(self) -> re.Pattern[str]:
        # the blog's own post permalinks, http or https (both occur in the page HTML)
        host = urlparse(self.home_url).netloc
        return re.compile(r"^https?://" + re.escape(host) + r"/\d{4}/\d{2}/")

    def _chapters(
        self, root: BeautifulSoup
    ) -> tuple[list[tuple[int, str, str]], dict[int, str]]:
        """((volume, title, url) of the chapter posts in page order, {volume: cover url})."""
        post = self._post_re()
        seen: set[str] = set()
        out: list[tuple[int, str, str]] = []
        covers: dict[int, str] = {}
        vol, headed = 1, False
        for el in root.find_all(True):
            if el.name == "img" and headed and el.get("src"):
                covers.setdefault(
                    vol, re.sub(r"/s\d+(?:-c)?/", "/s1600/", str(el["src"]))
                )
            elif el.name == "a":
                url = urljoin(self.home_url, str(el.get("href") or "")).split("#")[0]
                text = el.get_text(" ", strip=True)
                if text and url not in seen and post.match(url):
                    seen.add(url)
                    out.append((vol, text, url))
            elif el.string and _VOLUME_RE.match(el.string.strip()):
                vol, headed = (
                    int(
                        cast(
                            "re.Match[str]", _VOLUME_RE.match(el.string.strip())
                        ).group(1)
                    ),
                    True,
                )
        return out, covers

    def _novels(self) -> list[dict[str, Any]]:
        """Pages that link to chapter posts, in feed order. Largest page first claims its posts;
        a smaller page sharing any of them is dropped."""
        data = self.get_json(
            f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
        )
        pages: list[Any] = []
        for e in data.get("feed", {}).get("entry") or []:
            link = next(
                (x["href"] for x in e.get("link", []) if x.get("rel") == "alternate"),
                None,
            )
            title = e.get("title", {}).get("$t", "").strip()
            root = self.make_soup(e.get("content", {}).get("$t", ""))
            chapters, covers = self._chapters(root)
            if link and title and chapters:
                pages.append(
                    {
                        "title": title,
                        "url": link,
                        "root": root,
                        "chapters": chapters,
                        "covers": covers,
                    }
                )
        keep: set[int] = set()
        claimed: set[str] = set()
        for i in sorted(range(len(pages)), key=lambda i: -len(pages[i]["chapters"])):
            urls = {c[2] for c in pages[i]["chapters"]}
            if not urls & claimed:
                keep.add(i)
                claimed |= urls
        return [n for i, n in enumerate(pages) if i in keep]

    def search_novel(self, query: str) -> list[SearchResult]:
        words = query.lower().split()
        return [
            SearchResult(
                title=n["title"], url=n["url"], info=f"{len(n['chapters'])} chapters"
            )
            for n in self._novels()
            if all(w in n["title"].lower() for w in words)
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            SearchResult(
                title=n["title"], url=n["url"], info=f"{len(n['chapters'])} chapters"
            )
            for n in self._novels()[offset : offset + limit]
        ]

    # -- novel --------------------------------------------------------- #

    def _info(self, root: BeautifulSoup) -> tuple[str, str]:
        """(author, synopsis) from the text blocks above the first chapter link."""
        post = re.compile(r"/\d{4}/\d{2}/")
        author, synopsis, skip = "", "", False
        for el in (
            root.body or root
        ).children:  # top-level blocks; some blurbs are bare text
            if isinstance(el, Tag):
                if el.find("a", href=post):
                    break
                if el.name in ("h3", "h4"):
                    continue
            text = (
                el.get_text(" ", strip=True) if isinstance(el, Tag) else str(el).strip()
            )
            if skip or not text:
                skip = False
                continue
            if text.lower() == "notice:":
                skip = True  # the notice paragraph after it is not the synopsis
                continue
            m = re.search(
                r"\bAuthor:\s*(.+?)(?=\s*(?:Illustrator:|Where to Buy:|\"|$))", text
            )
            if m and not author:
                author = m.group(1).strip()
            if _LABEL_RE.search(text):
                q = text.find('"')
                if q < 0:
                    continue
                text = text[q:]
            text = text.strip('"“”* ')
            if not synopsis and len(text) >= 40:
                synopsis = text
        return author, synopsis

    def read_novel_info(self) -> None:
        want = self.novel_url.rstrip("/")
        novel = next((n for n in self._novels() if n["url"].rstrip("/") == want), None)
        if not novel:
            raise LNException(f"No novel page at {self.novel_url}")
        self.novel_title = novel["title"]
        self.novel_author, self.novel_synopsis = self._info(novel["root"])
        img = novel["root"].find("img", src=True)
        self.novel_cover = (
            re.sub(r"/s\d+(?:-c)?/", "/s1600/", img["src"]) if img else None
        )
        for vol, text, url in novel["chapters"]:
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=text, url=url, volume=vol)
            )
        self.volumes = [
            Volume(id=v, cover_url=novel["covers"].get(v))
            for v in sorted({c[0] for c in novel["chapters"]})
        ]
        # the translator's credit is only in the chapter tails, so read it from the first chapter
        first = (
            self.get_soup(self.chapters[0].url).select_one(self.body_selector)
            if self.chapters
            else None
        )
        m = re.search(
            r"^\s*Translation:\s*(\S.*?)\s*$",
            first.get_text("\n") if first else "",
            re.MULTILINE,
        )
        if m:
            self.translators = [m.group(1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_RE.search(body.get_text(" ", strip=True)):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(body)
