"""nomad-translations.com: self-hosted WordPress, English fan translations.

Catalog: the "novel list" page (/novel-list-2/, paginated with ?query-0-page=N).
Each entry is a novel page whose h2 heading names it. The WordPress categories
are status buckets (Completed / Ongoing / Future), not novels, so they are not
used for the catalog; they give the status when a novel page has no status line.

Novel page: a "Nomad translation – <status>" line, the blurb, and the chapter
links (under the novel's URL, or in a folder whose name differs from it; each
chapter URL ends in "chapter-N"). Chapters are read in page order; each chapter
page's body is the article content.
"""

import re
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

_LIST = "https://nomad-translations.com/novel-list-2/"
_MAX_LIST_PAGES = 10
_STATUS = re.compile(r"Nomad translation\s*[–-]\s*(\w+)", re.IGNORECASE)
_NAV_TEXT = re.compile(r"^(next|prev(ious)?|next page.*|→|←)$", re.IGNORECASE)
# Footer lines of a chapter page: 'Next: X →', 'X Contents Page', 'Leave a Reply'.
_FOOTER = re.compile(
    r"^(←\s*)?(Previous|Prev|Next)\b.*|.*Contents Page$|^Leave a Reply", re.IGNORECASE
)
# The comment block under a chapter: 'One response to “…”', '2 responses to “…”'.
_COMMENTS = re.compile(r"^(One|\d+) responses? to\b", re.IGNORECASE)
_CHAPTER_URL = re.compile(r"chapter-\d", re.IGNORECASE)
_API = "https://nomad-translations.com/wp-json/wp/v2"


def _status(word: str) -> NovelStatus:
    w = word.lower()
    if w.startswith("complet"):
        return NovelStatus.completed
    if w.startswith(("ongoing", "current")):
        return NovelStatus.ongoing
    if w.startswith("hiatus"):
        return NovelStatus.hiatus
    return NovelStatus.unknown


class NomadTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://nomad-translations.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- catalog ------------------------------------------------------- #

    def _novels(self) -> list[SearchResult]:
        cached = getattr(self, "_novel_cache", None)
        if cached is not None:
            return cast(list[SearchResult], cached)
        host = urlparse(self.home_url).netloc
        out: dict[str, str] = {}
        for page in range(1, _MAX_LIST_PAGES + 1):
            url = _LIST if page == 1 else f"{_LIST}?query-0-page={page}"
            soup = self.get_soup(url)
            container = (
                soup.select_one("div.entry-content") or soup.select_one("main") or soup
            )
            before = len(out)
            for a in container.select("a[href]"):
                p = urlparse(str(a["href"]))
                if p.netloc and p.netloc != host:
                    continue
                segs = [s for s in p.path.split("/") if s]
                if len(segs) != 1 or segs[0] in (
                    "novel-list-2",
                    "category",
                    "tag",
                    "page",
                ):
                    continue
                full = f"https://{host}/{segs[0]}/"
                # The title is the link text of the heading; the image link above it has none.
                title = (
                    " ".join(a.get_text(" ", strip=True).split())
                    if a.find_parent(["h2", "h3"])
                    else ""
                )
                if full not in out or (title and not out[full]):
                    out[full] = title
            if len(out) == before:
                break
        rows: list[SearchResult] = []
        for url, title in out.items():
            if not title:
                title = url.rstrip("/").split("/")[-1].replace("-", " ").title()
            rows.append(SearchResult(title=title, url=url, info=None))
        self._novel_cache = rows
        return rows

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        return [r for r in self._novels() if all(t in r.title.lower() for t in terms)][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._novels()[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        url = self.novel_url.split("?")[0].split("#")[0]
        if not url.endswith("/"):
            url += "/"
        soup = self.get_soup(url)
        content = soup.select_one("div.entry-content")
        if content is None:
            raise LNException(f"No novel page at {url}")
        h1 = soup.select_one("h1.entry-title, h1")
        self.novel_title = " ".join(h1.get_text(" ", strip=True).split()) if h1 else url

        text = content.get_text(" ", strip=True)
        m = _STATUS.search(text)
        self.status = _status(m.group(1)) if m else NovelStatus.unknown
        if self.status == NovelStatus.unknown:
            self.status = self._bucket_status(url)

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")
        self.novel_synopsis = self._synopsis(content)

        self._chapters_from(content, url)

    def _bucket_status(self, url: str) -> NovelStatus:
        """Status from the WP category of the novel's post (Completed / Ongoing / Future novels)."""
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        try:
            posts = self.get_json(f"{_API}/posts?slug={slug}&_fields=categories")
            cats = self.get_json(f"{_API}/categories?per_page=100&_fields=id,name")
        except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            return NovelStatus.unknown  # the bucket is optional
        names = {c["id"]: c["name"] for c in cats}
        for cid in posts[0]["categories"] if posts else []:
            status = _status(names.get(cid, "").split(" ")[0])
            if status != NovelStatus.unknown:
                return status
        return NovelStatus.unknown

    def _synopsis(self, content: Any) -> str:
        parts: list[Any] = []
        for el in content.find_all(["p", "h3"]):
            if el.name == "h3":
                break
            t = " ".join(el.get_text(" ", strip=True).split())
            if len(t) >= 40 and not _STATUS.search(t):
                parts.append(t)
        return "\n".join(parts[:8])

    def _chapters_from(self, content: Any, novel_url: str) -> None:
        host = urlparse(novel_url).netloc
        base = urlparse(novel_url).path.rstrip("/") + "/"
        titles: dict[str, str] = {}
        for a in content.select("a[href]"):
            href = a["href"].split("?")[0].split("#")[0]
            p = urlparse(href)
            if p.netloc and p.netloc != host:
                continue
            path = p.path if p.path.endswith("/") else p.path + "/"
            last = path.rstrip("/").rsplit("/", 1)[-1]
            if path == base or "comment-page" in path:
                continue
            if not (path.startswith(base) or _CHAPTER_URL.search(last)):
                continue
            label = " ".join(a.get_text(" ", strip=True).split())
            full = f"https://{host}{path}"
            if (
                full not in titles
                or (titles[full] and _NAV_TEXT.match(titles[full]))
                or label
                and not _NAV_TEXT.match(label)
                and not titles[full]
            ):
                titles[full] = label
        if not titles:
            raise LNException(f"No chapters on {novel_url}")
        self.chapters = []
        for url, label in titles.items():
            if not label or _NAV_TEXT.match(label):
                label = url.rstrip("/").split("/")[-1].replace("-", " ").title()
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=url, title=label, volume=1)
            )
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LockedChapter(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if tag is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for bad in tag.select("div.sharedaddy, .post-navigation, script, style"):
            bad.decompose()
        for el in tag.find_all(["div", "section"]):
            if _COMMENTS.match(" ".join(el.get_text(" ", strip=True).split())):
                el.decompose()
        for el in tag.find_all(["p", "div", "h3", "small"]):
            t = " ".join(el.get_text(" ", strip=True).split())
            if t and len(t) < 160 and _FOOTER.match(t):
                el.decompose()
        return self.cleaner.extract_contents(tag)
