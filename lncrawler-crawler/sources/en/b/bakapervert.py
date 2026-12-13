"""bakapervert.wordpress.com: WordPress (WP.com-hosted) blog of fan translations.

Catalog: the site menu has an "Ongoing Projects" and a "Finished Projects"
group, each listing its novel pages. Those groups give the status. Entries
written in brackets (a fanfic collection) are not novels and are left out.

Novel page: a "Author: ..." line, the blurb, and then headings (one per
volume or part). Each run of headings followed by chapter links (slug pages)
starts a volume; a series-title heading with no chapters under it is not one. Share, comment, gallery,
illustration and manga pages are not chapters and are left out.
"""

import re
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

_SKIP_PATH = re.compile(
    r"/(?:projects|links|gallery|about_me|comment-page|category|tag|page|feed)(?:/|$)|\?|#",
    re.IGNORECASE,
)
_NOT_CHAPTER = re.compile(r"illustrat|manga|\bgallery\b|\bpdf\b", re.IGNORECASE)
_AUTHOR = re.compile(r"Author\s*:\s*([^\n]{1,160})")
_NAV_TEXT = re.compile(r"^(share|bagikan|comments?|next|prev(ious)?)$", re.IGNORECASE)
# Navigation line of a chapter page: 'Prev Table of Content Next', 'Previous Table of Content Next'.
# Licensor promo under licensed novels (site-wide, not a novel).
_PROMO = re.compile(r"\bJ-Novel Club\b", re.IGNORECASE)
_NAV_LINE = re.compile(
    r"^(Prev(ious)?|Next|Table of Contents?|\|)(\s+(Prev(ious)?|Next|Table of Contents?|\|))*\s*$",
    re.IGNORECASE,
)


def _status(label: str) -> NovelStatus:
    t = label.lower()
    if "ongoing" in t:
        return NovelStatus.ongoing
    if "finished" in t or "complete" in t:
        return NovelStatus.completed
    if "hiatus" in t:
        return NovelStatus.hiatus
    return NovelStatus.unknown


class BakapervertCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://bakapervert.wordpress.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- catalog ------------------------------------------------------- #

    def _novels(self) -> list[tuple[str, str, NovelStatus]]:
        """(title, url, status) of every novel listed in the site menu."""
        cached = getattr(self, "_novel_cache", None)
        if cached is not None:
            return cast(list[tuple[str, str, NovelStatus]], cached)
        soup = self.get_soup(self.home_url)
        out: list[tuple[str, str, NovelStatus]] = []
        seen = set()
        for group in soup.select("div.menu-header > ul.menu > li"):
            label = group.find("a")
            if label is None:
                continue
            status = _status(label.get_text(" ", strip=True))
            if status == NovelStatus.unknown:
                continue
            for a in group.select("ul.sub-menu a[href]"):
                title = " ".join(a.get_text(" ", strip=True).split())
                url = str(a["href"]).split("?")[0].split("#")[0]
                if not title or re.match(r"^\[.*\]$", title) or url in seen:
                    continue
                seen.add(url)
                out.append((title, url, status))
        self._novel_cache = out
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        return [
            self._result(t, u, s)
            for t, u, s in self._novels()
            if all(x in t.lower() for x in terms)
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        rows = self._novels()
        return [self._result(t, u, s) for t, u, s in rows[offset : offset + limit]]

    @staticmethod
    def _result(title: str, url: str, status: NovelStatus) -> SearchResult:
        return SearchResult(title=title, url=url, info=status.name)

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        url = self.novel_url.split("?")[0].split("#")[0]
        entry = next(
            (n for n in self._novels() if n[1].rstrip("/") == url.rstrip("/")), None
        )
        soup = self.get_soup(url)
        content = soup.select_one("div.entry-content")
        if content is None:
            raise LNException(f"No novel page at {url}")

        h1 = soup.select_one("h1.entry-title, h1")
        self.novel_title = (
            entry[0] if entry else (h1.get_text(" ", strip=True) if h1 else "")
        )
        self.status = entry[2] if entry else NovelStatus.unknown

        m = _AUTHOR.search(content.get_text("\n", strip=True))
        if m:
            authors = [a.strip() for a in m.group(1).split(" / ") if a.strip()]
            self.novel_author = ", ".join(authors)

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")

        self.novel_synopsis = self._synopsis(content)
        self._chapters_from(content, url)

    def _synopsis(self, content: Any) -> str:
        parts: list[Any] = []
        for el in content.find_all(["h2", "p"]):
            if el.name == "h2" and parts:
                break
            if el.name != "p":
                continue
            t = " ".join(el.get_text(" ", strip=True).split())
            if _PROMO.search(t):
                break  # licensor promo closes the blurb; nothing after it belongs in it
            if len(t) >= 80 and not re.match(
                r"^(Author|Illustrator|Translat)", t, re.IGNORECASE
            ):
                parts.append(t)
        return "\n".join(parts[:4])

    def _chapters_from(self, content: Any, novel_url: str) -> None:
        host = urlparse(self.home_url).netloc
        novel_path = urlparse(novel_url).path.rstrip("/")
        index: dict[str, int] = {}
        titles: dict[str, str] = {}
        volume_of: dict[str, int] = {}
        volume = 0
        new_volume = (
            True  # a heading since the last chapter; the next chapter opens a volume
        )
        for el in content.find_all(["h1", "h2", "h3", "h4", "a"]):
            if el.name != "a":
                new_volume = True
                continue
            href = el.get("href") or ""
            p = urlparse(href)
            if p.netloc and p.netloc != host:
                continue
            path = p.path.rstrip("/")
            if not path or path == novel_path or _SKIP_PATH.search(href):
                continue
            label = " ".join(el.get_text(" ", strip=True).split())
            if _NOT_CHAPTER.search(path) or _NOT_CHAPTER.search(label):
                continue
            full = f"https://{host}{path}/"
            if full not in index:
                if new_volume:
                    volume += 1
                    new_volume = False
                index[full] = len(index)
                volume_of[full] = volume
                titles[full] = label
            elif (
                label
                and not _NAV_TEXT.match(label)
                and _NAV_TEXT.match(titles[full] or "x")
            ):
                titles[full] = label
        if not index:
            raise LNException(f"No chapters on {novel_url}")
        self.chapters = []
        for url, _ in sorted(index.items(), key=lambda kv: kv[1]):
            title = titles[url] or url.rstrip("/").split("/")[-1]
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=title,
                    volume=volume_of[url],
                )
            )
        vols = sorted({c.volume for c in self.chapters if c.volume is not None})
        self.volumes = [Volume(id=v) for v in vols]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LockedChapter(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if tag is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for bad in tag.select(
            "div.sharedaddy, div#jp-post-flair, .post-navigation, script, style"
        ):
            bad.decompose()
        for el in tag.find_all("p"):
            if _NAV_LINE.match(" ".join(el.get_text(" ", strip=True).split())):
                el.decompose()
        return self.cleaner.extract_contents(tag)
