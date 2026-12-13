"""taffygirl13.wordpress.com (~Taffy Translations~) — English translations of Chinese novels.

WordPress.com theme without the REST API (wp-json and ?rest_route return 404).
Each series is a page (``/cheating-craft/``) that lists its chapters as dated posts in
``.entry-content``. Yu Brothers' Case Book groups them under "Volume N" labels; the rest
are one volume. Chapter text is the post body. Series with a dropped translation are kept
(their chapters are free); the status is taken from the site note.
The catalog is found from the site's own data: each novel category (WordPress.com categories API)
whose posts link to a series page on the home page (its title is that page's). A category with no
series page is a novel when it has posts: its title is the posts' common title prefix, and its posts
are the chapters.
"""

import logging
import re
from collections import Counter
from html import unescape
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_SITE = "taffygirl13.wordpress.com"
_INDEX = f"https://{_SITE}/"  # the home page links each series page
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
# Site-level: category slugs that hold no novel. A category counts as a novel only when its posts link to
# one of the home page's series pages, so a category without a series page of its own is left out.
_NON_NOVEL = re.compile(r"^(quick-links|teasers|announcements?)$", re.IGNORECASE)
_NOT_SERIES = {"category", "tag", "page", "author", "wp-content", "feed"}
_POST_LINK = re.compile(rf'href="https?://{re.escape(_SITE)}/([^"?#]+)')
_CHAPTER_RE = re.compile(r"/20\d\d/\d\d/\d\d/")
# A volume label is "Volume N" (ending the line or followed by a separator), "VN:" or "V N -".
# "V2 is out now" in a synopsis is not a label.
_VOLUME_RE = re.compile(
    r"^\s*(?:Volume\s+\d+(?=\s*(?:[:\-–—]|$))|V\s*\d+\s*[:\-–—])", re.IGNORECASE
)
# Status comes only from a statement about the English translation. "complete at N chapters" describes
# the Chinese original (Close Combat Mage: 426 posted chapters), so it is not used. "ongoing" or "hiatus"
# in the same note keeps the status unknown.
_COMPLETE_RE = re.compile(
    r"\btranslation (?:is )?(?:complete|completed|finished)\b", re.IGNORECASE
)
_UNSETTLED_RE = re.compile(r"\b(?:ongoing|hiatus)\b", re.IGNORECASE)
_PLACEHOLDER_COVER_RE = re.compile(
    r"cropped-cropped-taffy"
)  # the site avatar, set as og:image
_DATE_RE = re.compile(r"/(20\d\d)/(\d\d)/(\d\d)/")
_SYNOPSIS_STOP_RE = re.compile(
    r"^(Disclaimer|TL/N|Translator Notes|TABLE OF CONTENTS|Volume\s|V\d+:)",
    re.IGNORECASE,
)
_AUTHOR_RE = re.compile(r"written by (?:the )?(?:author\s+)?([^(.]+?)\s*\(([^)]+)\)")
# Credit line of a chapter: 'Translated by: Taffy', 'Edited by: Frosty'.
_CREDIT_RE = re.compile(
    r"^\s*(Translated|Edited|Proofread) by:?\s*([^:]{1,40}?)\s*$", re.IGNORECASE
)
# A series introduced by its announcement post: 'Title ( alt ) is a … novel series written by Author (alt).'
_INTRO_RE = re.compile(
    r"(?P<title>[^()?.!]{2,80}?)\s*\(\s*(?P<alt>[^()]+?)\s*\)\s+is an? [^.]{0,160}?\bnovel series written by "
    r"(?:the author\s+)?(?P<author>[^()]+?)\s*(?:\((?P<author_alt>[^()]+)\))?\s*\."
)
_TRANSLATED_BY_RE = re.compile(
    r"translated[^.]*?\bby\s+([^.,;()]+?)\s*[.,;]", re.IGNORECASE
)
_NAV_RE = re.compile(
    r"^\s*((index|content|contents|previous|prev|next|table of contents|back to top|[«»←→|])\s*)+$",
    re.IGNORECASE,
)


def _page_title(soup: BeautifulSoup) -> str:
    """Series name of a page: og:title, else <title> without the site name."""
    meta = soup.select_one('meta[property="og:title"]')
    raw = (
        str(meta.get("content"))
        if meta and meta.get("content")
        else (soup.title.get_text(" ", strip=True) if soup.title else "")
    )
    return re.split(r"\s+[|–]\s+", raw)[0].strip()


# Site-level: a lead word that is not part of a title ('Announcement + KSM V3C5').
_LEAD_NOISE = re.compile(r"^(announcements?|updates?)\s*[+:\-–—]\s*", re.IGNORECASE)


def _title_prefix(titles: list[str]) -> str:
    """Leading words that at least half of the titles share, one word per position (up to 3)."""
    words = [re.findall(r"\w+", _LEAD_NOISE.sub("", t)) for t in titles]
    out: list[str] = []
    for i in range(3):
        counts = Counter(w[i] for w in words if len(w) > i)
        if not counts:
            break
        word, n = counts.most_common(1)[0]
        if 2 * n < len(titles):
            break
        out.append(word)
    return " ".join(out)


class TaffyTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://taffygirl13.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._novel_cache: list[tuple[str, str, str]] | None = None
        self._intro_map: dict[
            str, dict[str, Any]
        ] = {}  # category slug -> series facts from its announcement post

    # -- search / browse ----------------------------------------------- #

    def _index_pages(self) -> dict[str, str]:
        """Last path segment -> URL, for the one- and two-segment links of the home page."""
        prefix = f"https://{_SITE}/"
        out: dict[str, str] = {}
        for a in self.get_soup(_INDEX).select("a[href]"):
            href = str(a["href"]).split("?")[0].split("#")[0]
            if not href.startswith(prefix):
                continue
            segs = href[len(prefix) :].strip("/").split("/")
            if (
                not 1 <= len(segs) <= 2
                or not segs[0]
                or segs[0] in _NOT_SERIES
                or segs[-1].isdigit()
            ):
                continue
            out.setdefault(segs[-1], prefix + "/".join(segs) + "/")
        return out

    def _novels(self) -> list[tuple[str, str, str]]:
        """(category slug, title, URL) of each novel category, found from the site's own data."""
        if self._novel_cache is None:
            index = self._index_pages()
            cats = (
                self.get_json(f"{_API}{_SITE}/categories?number=100").get("categories")
                or []
            )
            picks: dict[str, str] = {}
            owners: Counter[Any] = Counter()
            plain: dict[
                str, tuple[str, list[str], dict[str, Any]]
            ] = {}  # category without a series page: (description, titles, intro)
            for c in cats:
                slug = c.get("slug") or ""
                if not c.get("post_count") or _NON_NOVEL.search(slug):
                    continue
                posts = (
                    self.get_json(
                        f"{_API}{_SITE}/posts/?number=100&fields=URL,title,content&category={slug}"
                    ).get("posts")
                    or []
                )
                hits: Counter[Any] = Counter()
                for p in posts:
                    links = {
                        m.strip("/").split("/")[-1]
                        for m in _POST_LINK.findall(p.get("content") or "")
                    }
                    hits.update(links & set(index))
                if hits and 2 * hits.most_common(1)[0][1] >= len(posts):
                    # The series page must be linked by at least half the category's posts.
                    picks[slug] = index[hits.most_common(1)[0][0]]
                    owners[picks[slug]] += 1
                else:
                    desc = unescape(
                        re.sub(r"<[^>]+>", " ", c.get("description") or "")
                    ).strip()
                    plain[slug] = (
                        desc,
                        [unescape(p.get("title") or "").strip() for p in posts],
                        self._intro(posts),
                    )
            # A page linked from two categories is shared navigation, not one novel's page.
            out = [
                (slug, _page_title(self.get_soup(url)), url)
                for slug, url in picks.items()
                if owners[url] == 1
            ]
            for slug, (desc, titles, intro) in plain.items():
                self._intro_map[slug] = intro
                title = intro.get("title") or desc or _title_prefix(titles)
                if title and len(title) > 1:
                    out.append((slug, title, f"{_INDEX}category/{slug}/"))
            self._novel_cache = out
        return self._novel_cache

    def _intro(self, posts: list[dict[str, Any]]) -> dict[str, Any]:
        """Series facts from a category's own posts: the post that introduces the series. {} if none does."""
        for p in posts:
            text = " ".join(
                self.make_soup(p.get("content") or "").get_text(" ", strip=True).split()
            )
            m = _INTRO_RE.search(text)
            if m:
                tl = _TRANSLATED_BY_RE.search(text, m.end())
                author = m.group("author").strip()
                if m.group("author_alt"):
                    author += f" ({m.group('author_alt').strip()})"
                return {
                    "title": m.group("title").strip(),
                    "alt": m.group("alt").strip(),
                    "author": author,
                    "translator": tl.group(1).strip() if tl else "",
                    "intro": m.group(0).strip(),
                }
        return {}

    def _catalog(self) -> list[SearchResult]:
        return [SearchResult(title=title, url=url) for _, title, url in self._novels()]

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        if "/category/" in self.novel_url:
            self._read_category()
            self._chapter_credits()
            return
        soup = self.get_soup(self.novel_url)
        content = soup.select_one("div.entry-content")
        if content is None:
            raise LNException(f"No novel content at {self.novel_url}")

        # The <title> is "Cheating Craft – ~Taffy Translations~"; keep the series name.
        raw = soup.title.get_text(" ", strip=True) if soup.title else ""
        self.novel_title = re.split(r"\s+[|–]\s+", raw)[0].strip()
        if not self.novel_title:
            raise LNException(f"No title on {self.novel_url}")

        # The series page states a dropped translation in its note.
        if re.search(
            r"translation is dropped", content.get_text(" ", strip=True), re.IGNORECASE
        ):
            self.status = NovelStatus.cancelled

        og = soup.select_one('meta[property="og:image"]')
        if (
            og
            and og.get("content")
            and not _PLACEHOLDER_COVER_RE.search(str(og["content"]))
        ):
            self.novel_cover = self.absolute_url(og["content"])

        # Walk the page in order. Every "Volume N" / "VN:" label opens a new block: Season 2 restarts
        # its numbering, so the blocks, not the labels, are the volume ids.
        in_synopsis = False
        synopsis: list[str] = []
        block = 0
        volume_titles: dict[int, str] = {}
        found: list[tuple[Any, ...]] = []  # (block, post date, url, title)
        seen = set()
        for el in content.find_all(["h2", "h3", "h4", "p", "a"]):
            text = el.get_text(" ", strip=True)
            if el.name == "a":
                href = str(el.get("href") or "").split("?")[0].split("#")[0]
                if (
                    not _CHAPTER_RE.search(href)
                    or href == self.novel_url
                    or not text
                    or href in seen
                ):
                    continue
                seen.add(href)
                date = _DATE_RE.search(href)
                found.append(
                    (block, "".join(date.groups()) if date else "", href, text)
                )
                continue
            if el.name != "p":
                continue

            if _VOLUME_RE.match(text) and len(text) <= 80:
                block += 1
                volume_titles[block] = text.rstrip(":").strip()
                in_synopsis = False
                continue
            if text.endswith(":") and len(text) <= 40:
                in_synopsis = bool(
                    re.match(r"(synopsis|description)\b", text, re.IGNORECASE)
                )
                continue
            if in_synopsis:
                if _SYNOPSIS_STOP_RE.match(text):
                    in_synopsis = False
                    continue
                if el.find("a", href=_CHAPTER_RE):
                    continue  # a chapter link, not blurb
                synopsis.append(
                    re.sub(
                        r"^(description|synopsis)[^:]*:\s*",
                        "",
                        text,
                        flags=re.IGNORECASE,
                    )
                )

        self.novel_synopsis = "\n".join(
            s
            for s in (
                re.sub(r"\s*\(Translated by[^)]*\)\s*", " ", x).strip()
                for x in synopsis
            )
            if s
        )
        author = _AUTHOR_RE.search(self.novel_synopsis)
        if author:
            self.novel_author = f"{author.group(1).strip()} ({author.group(2).strip()})"

        # Status from the site note: set only when the note settles it, never guessed.
        if getattr(self, "status", None) != NovelStatus.cancelled:
            if _COMPLETE_RE.search(self.novel_synopsis) and not _UNSETTLED_RE.search(
                self.novel_synopsis
            ):
                self.status = NovelStatus.completed
            else:
                self.status = NovelStatus.unknown

        # The tables list chapters column by column, so order each volume by post date.
        found.sort(key=lambda c: (c[0], c[1]))
        # Chapters before the first label (a parody or prologue) belong to volume 1, as does a page without labels.
        self.chapters.extend(
            Chapter(id=i, url=url, title=title, volume=max(blk, 1))
            for i, (blk, _, url, title) in enumerate(found, 1)
        )
        used = sorted(
            {
                volume
                for c in self.chapters
                if (volume := c.volume) is not None and volume > 0
            }
        )
        if len(used) > 1 or (used and used[0] in volume_titles):
            self.volumes = [
                Volume(id=v, title=volume_titles.get(v, f"Volume {v}")) for v in used
            ]

        if not self.chapters:
            logger.warning("No chapters found for %s", self.novel_url)
        self._chapter_credits()

    def _read_category(self) -> None:
        """A novel with no series page: each post of its category is a chapter, oldest first."""
        slug = self.novel_url.rstrip("/").split("/")[-1]
        entry = next((e for e in self._novels() if e[0] == slug), None)
        if entry is None:
            raise LNException(f"Not a novel category: {self.novel_url}")
        self.novel_title = entry[1]
        intro = self._intro_map.get(slug, {})
        if intro:
            self.novel_synopsis = intro[
                "intro"
            ]  # the blurb: the fallback would take the category's meta text
            self.novel_author = intro["author"]
            self.alternative_titles = [intro["alt"]] if intro["alt"] else []
            self.translators = [intro["translator"]] if intro["translator"] else []
        posts = (
            self.get_json(
                f"{_API}{_SITE}/posts/?number=100&fields=URL,title&order=ASC&category={slug}"
            ).get("posts")
            or []
        )
        self.chapters.extend(
            Chapter(
                id=i,
                url=p["URL"],
                title=unescape(p.get("title") or "").strip(),
                volume=1,
            )
            for i, p in enumerate(posts, 1)
        )
        self.volumes = [Volume(id=1)]

    def _chapter_credits(self) -> None:
        """Translator and editor named in the credit lines of up to five evenly spaced chapters."""
        if not self.chapters:
            return
        names: dict[str, list[str]] = {"translated": [], "edited": []}
        step = max(1, len(self.chapters) // 5)
        for ch in self.chapters[::step][:5]:
            for p in self.get_soup(ch.url).select("div.entry-content p"):
                m = _CREDIT_RE.match(" ".join(p.get_text(" ", strip=True).split()))
                if m and m.group(1).lower() in names:
                    names[m.group(1).lower()] += [
                        n for n in re.split(r"\s*(?:,|&|\band\b)\s*", m.group(2)) if n
                    ]
        self.translators = list(
            dict.fromkeys([*getattr(self, "translators", []), *names["translated"]])
        )
        self.editors = list(
            dict.fromkeys([*getattr(self, "editors", []), *names["edited"]])
        )

    # -- chapter ------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one("div.entry-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, .wpcom-remote-login"
        ):
            bad.extract()
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) <= 60 and (_NAV_RE.match(text) or _CREDIT_RE.match(text)):
                p.extract()

        return self.cleaner.extract_contents(body)
