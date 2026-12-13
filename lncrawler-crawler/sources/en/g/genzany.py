"""genzany.com - fan translations, WordPress REST API.

One WordPress category = one novel, posts = chapters (WPCategoryTemplate).

Quirks handled here:
- A novel's first post ("<Title> - Summary and Chapters") carries "Title:",
  "Author:", "Blurb:" / "Summary:" and the cover (featured image). It is parsed
  for metadata and is never a chapter; the same goes for index-like posts.
- Announcement categories (by description) and categories without story text
  are left out of the catalog. A single-story novel is one post: that post is
  its chapter.
- Post titles give the novel name ("<Title> - Chapter N"), so the catalog title
  comes from them.
- The catalog is cached (cached_catalog) and built by warm_catalog.
"""

import logging
import re
from collections import Counter
from datetime import timedelta
from html import unescape
from typing import Any, ClassVar, cast

from bs4 import Tag

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_CATALOG_KEY = "genzany_novels"
_MAX_POST_PAGES = 10
_NON_NOVEL = re.compile(r"\bannouncements?\b", re.IGNORECASE)
_STORY = re.compile(r"\bAuthor\s*[:：]|\bSummary\s*[:：]", re.IGNORECASE)

_CHAPTER_LIKE = re.compile(
    r"\b(?:Chapter\s*\d|Chapters?\b|Ch\.|Prologue|Epilogue|Volume|Vol\.|Part\s+\d+|Extra\s+\d+|Interlude|Afterword|Preface|Side Story|V\d+-S\d+-C\d+)\b",
    re.IGNORECASE,
)
_INDEX_LIKE = re.compile(
    r"\b(?:Summary|Index|Table of Contents|Chapter List)\b", re.IGNORECASE
)
_NUMBERED = re.compile(
    r"\bChapters?\s+(?!List\b|Summary\b|and\b|&)(?:\d+|[A-Z][a-z]+)\b"
)
_SPLIT = re.compile(
    r"\s*[–—:|]?\s*\b(?:Chapter\s*\d|Chapters?|Ch\.|Prologue|Epilogue|Volume|Vol\.|Part\s+\d+|Extra\s+\d+|Interlude"
    r"|Afterword|Preface|Side Story|Summary|Table of Contents|V\d+-S\d+-C\d+)\b.*$",
    re.IGNORECASE,
)
_CODE = re.compile(r"[A-Z0-9]{2,}")
_HEAD = re.compile(r"^(.*?)\s*(?:Author|作者|Summary|Status)\s*[:：]", re.DOTALL)
_AUTHOR = re.compile(
    r"Author\s*[:：]\s*([^\n]{1,80}?)(?=\s+(?:Status|Summary|Blurb|Length|Genre|Tags?|One line"
    r"|link|Cp link|CP link|Novel updates|Copyright|Translator|Original|Chapters?)\b|\s*[(\[]|\s*$)",
    re.IGNORECASE,
)
_SYNOPSIS = re.compile(
    r"Summary\s*[:：]\s*(.{20,4000}?)(?=\s+(?:Copyright|Translator|Translation|Note|Table of Contents"
    r"|Glossary|Previous)\b|\s+Chapters?\s*[:：]?\s*(?:\d|Chapter\b)|\s+Status\s*[:：]|\s*$)",
    re.IGNORECASE,
)
_STATUS = re.compile(
    r"Status\s*[:：]\s*(.{1,60}?)(?=\s+(?:Summary|Author|Blurb|Genre)\b|\s*$)",
    re.IGNORECASE,
)
_NOTE = re.compile(
    r"^\s*(?:[^\n]{0,80}\s)?(?:Author|Status|Summary)\s*[:：]|ko-?fi|patreon|early access|support this translation|brought to you by|^\s*(?:Previous Chapter|Next Chapter|Prev\s*\|\s*TOC\s*\|\s*Next|Chapter\s*\d+\s*\|\s*Table of Contents)|^\s*Next\s*$",
    re.IGNORECASE,
)
_CJK = re.compile(r"[⺀-鿿＀-￯　-〿]+")


def _strip_cjk(text: str) -> str:
    return " ".join(_CJK.sub(" ", text).split()).strip(" -–—:|/,")


def _has_latin(text: str) -> bool:
    return bool(re.search(r"[A-Za-z]{2}", text))


def _is_index(title: str) -> bool:
    return bool(_INDEX_LIKE.search(title)) and not _NUMBERED.search(title)


def _is_chapter(title: str) -> bool:
    return bool(_CHAPTER_LIKE.search(title)) and not _is_index(title)


def _prefix(title: str) -> str:
    """The novel name in a chapter title: the text before the chapter marker."""
    cut = _SPLIT.sub("", title).strip(" \t –—-:|\"“”'‘’")
    return cut if len(cut) >= 2 else ""


def _status(text: str) -> NovelStatus:
    if re.search(r"finish|complete", text, re.IGNORECASE):
        return NovelStatus.completed
    if re.search(r"hiatus", text, re.IGNORECASE):
        return NovelStatus.hiatus
    if re.search(r"ongoing|updating", text, re.IGNORECASE):
        return NovelStatus.ongoing
    return NovelStatus.unknown


class GenzanyCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://genzany.com/"]
    language = "en"
    has_mtl = False
    is_adult = False

    # -- catalog ------------------------------------------------------- #

    def _catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            _CATALOG_KEY,
            self._build_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def warm_catalog(self) -> int:
        return len(self._catalog(build=True))

    def _build_catalog(self) -> list[dict[str, Any]]:
        found: dict[str, Any] = {}
        for cat in self._categories("", 5):
            if _NON_NOVEL.search(
                f"{cat.get('name') or ''} {cat.get('description') or ''}"
            ):
                logger.info(
                    "Category %s is an announcement page: not a novel", cat.get("slug")
                )
                continue
            posts = self._titled_posts(cat["id"])
            chapters = [t for _, t in posts if _is_chapter(t)]
            if not chapters and not self._is_story(posts):
                logger.info(
                    "Category %s has no story text: not a novel", cat.get("slug")
                )
                continue
            name = self._title_for(cat, posts, chapters)
            key = re.sub(r"\W+", "", name.lower())
            if not key:
                continue
            rec = {
                "name": name,
                "url": cat.get("link") or f"{self.home_url}category/{cat['slug']}/",
                "chapters": len(chapters) or len(posts),
            }
            if key not in found or rec["chapters"] > found[key]["chapters"]:
                found[key] = rec
        if not found:
            raise LNException("No novel categories found")
        return sorted(found.values(), key=lambda r: (-r["chapters"], r["name"]))

    def _result(self, rec: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=rec["name"], url=rec["url"], info=f"{rec['chapters']} chapters"
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: list[Any] = []
        for rec in self._catalog():
            if all(t in rec["name"].lower() for t in terms):
                results.append(self._result(rec))
                if len(results) >= 50:
                    break
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(r) for r in self._catalog()[offset : offset + limit]]

    # -- helpers ------------------------------------------------------- #

    def _titled_posts(self, cat_id: int) -> list[tuple[int, str]]:
        """(post id, title) of every post in the category, oldest first."""
        out: list[tuple[int, str]] = []
        for page in range(1, _MAX_POST_PAGES + 1):
            data = self.get_json(
                f"{self.api}posts?categories={cat_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,title"
            )
            if not isinstance(data, list) or not data:
                break
            out += [
                (p["id"], unescape((p.get("title") or {}).get("rendered", "")).strip())
                for p in data
                if isinstance(p, dict) and "id" in p
            ]
            if len(data) < 100:
                break
        return out

    def _post_text(self, post_id: int) -> tuple[dict[str, Any], str]:
        data = self.get_json(
            f"{self.api}posts/{post_id}?_fields=content.rendered,featured_media"
        )
        if not isinstance(data, dict):
            return {}, ""
        html = (data.get("content") or {}).get("rendered", "")
        if not html:
            return data, ""
        return data, " ".join(
            cast(Tag, self.make_soup(html).body).get_text(" ", strip=True).split()
        )

    def _title_for(
        self, cat: dict[str, Any], posts: list[tuple[int, str]], chapters: list[str]
    ) -> str:
        # A non-chapter post titled with the novel name (e.g. "Dawn and Dusk").
        for _, title in posts[:3]:
            if (
                not _is_chapter(title)
                and not _is_index(title)
                and _has_latin(title)
                and not _CODE.fullmatch(title)
            ):
                return title
        counts = Counter(p for p in (_prefix(t) for t in chapters) if p)
        mode = counts.most_common(1)[0][0] if counts else ""
        if mode and _has_latin(mode) and not _CODE.fullmatch(mode):
            return mode
        # Opaque code (or no Latin name): read the English name from an index post.
        for pid, title in posts[:3]:
            if _is_chapter(title):
                continue
            _, text = self._post_text(pid)
            m = _HEAD.match(text)
            head = _strip_cjk(m.group(1) if m else text[:200])
            head = re.sub(r"^Title\s*[:：]\s*", "", head)
            if _has_latin(head):
                return head[:120]
        if mode:
            return mode
        return unescape(cat.get("name") or "").strip() or cat.get("slug", "")

    def _is_story(self, posts: list[tuple[int, str]]) -> bool:
        """A single-story novel: its only post is the story, with Author:/Summary: text."""
        if not posts:
            return False
        _, body = self._post_text(posts[0][0])
        return bool(_STORY.search(body))

    def _media_url(self, media_id: int | None) -> str | None:
        if not media_id:
            return None
        data = self.get_json(f"{self.api}media/{media_id}?_fields=source_url")
        return data.get("source_url") if isinstance(data, dict) else None

    # -- novel --------------------------------------------------------- #

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        posts = self._titled_posts(cat["id"])
        chapters = [t for _, t in posts if _is_chapter(t)]
        if chapters:
            self.novel_title = self._title_for(cat, posts, chapters)

        meta, text = {}, ""
        for pid, _ in posts[:3]:
            data, body = self._post_text(pid)
            if re.search(r"Author\s*[:：]", body):
                meta, text = data, body
                break
        if not text:
            logger.info("No metadata post for %s", cat.get("slug"))
            return

        m = _AUTHOR.search(text)
        if m:
            self.novel_author = re.sub(r"\s+Author$", "", _strip_cjk(m.group(1)))
        m = _SYNOPSIS.search(text)
        if m:
            self.novel_synopsis = m.group(1).strip()
        m = _STATUS.search(text)
        if m:
            self.status = _status(m.group(1))
        self.novel_cover = self._media_url(meta.get("featured_media")) or None

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html).body
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        for p in soup.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) < 600 and _NOTE.search(text):
                p.decompose()
        return soup.decode_contents()

    def read_novel_info(self) -> None:
        super().read_novel_info()
        kept = [c for c in self.chapters if _is_chapter(c.title or "")]
        if (
            not kept and len(self.chapters) == 1
        ):  # single-story novel: its one post is the story
            kept = self.chapters
            kept[0].title = self.novel_title
        if not kept:
            raise LNException("No chapter posts (only index or meta posts)")
        for idx, ch in enumerate(kept, 1):
            ch.id = idx
        self.chapters = kept
