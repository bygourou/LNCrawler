"""novelbun.com: English web-novel site, one translator credited on each novel.

Route: HTML. ``/novels/`` is a single page listing every novel; its entries read
"(Completed) Title" or "(Ongoing) Title". A novel page (``/novels/<slug>/``) gives the
author, translator, status and blurb, and links the full chapter list at
``/novels/<slug>/chapters/`` (newest first, not paged). A chapter is
``/novels/<slug>/chapters/<chapter>/``. Its body is the element with the most direct
``<p>`` children, minus the support popup. A chapter-list entry reads
"Chapter N: <title> → <upload date>" (or "vN cN: <title>" for volume N, chapter N); the
date is not part of the title.

Translator and author are read from the novel page's "Label:" lines. Chapters are read
in reading order: by volume and chapter number from the labels. Locked chapters are
skipped and counted.
"""

import logging
import re
from typing import Any, ClassVar
from urllib.parse import urlparse

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

# "(Completed) Title" on the /novels/ list.
_STATUS_PREFIX = re.compile(
    r"^\(\s*(completed|ongoing|hiatus|dropped)\s*\)\s*", re.IGNORECASE
)
# Detail labels on a novel page (each followed by its value on the next line).
_DETAIL_LABELS = {"author", "translator", "status"}
_STATUS = {
    "completed": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}
# Genre or tag words that mark adult content.
_ADULT = re.compile(
    r"\b(smut|nsfw|erotic\w*|adult|18\+|explicit|mature)\b", re.IGNORECASE
)
_LOCKED = re.compile(
    r"\b(this chapter is locked|unlock (?:this|the) chapter|members? only)\b",
    re.IGNORECASE,
)
# Chapter label on the chapter list: "Chapter N:" or "vN cN:" (volume N, chapter N).
_CHAPTER_LABEL = re.compile(
    r"^(?:v(\d+)\s*c(\d+)|Chapter\s+(\d+))\s*:\s*", re.IGNORECASE
)


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


class NovelbunCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://novelbun.com/"]
    language = "en"
    _catalog_cache: list[SearchResult] | None = None

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        soup = self.get_soup(f"{self.home_url.rstrip('/')}/novels/")
        out: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            parts = [s for s in urlparse(str(a["href"])).path.split("/") if s]
            if len(parts) != 2 or parts[0] != "novels" or parts[1] in seen:
                continue
            text = _text(a)
            if not text:  # cover links carry no text
                continue
            seen.add(parts[1])
            m = _STATUS_PREFIX.match(text)
            status = m.group(1).capitalize() if m else None
            title = _STATUS_PREFIX.sub("", text).strip()
            out.append(
                SearchResult(
                    title=title,
                    url=f"{self.home_url.rstrip('/')}/novels/{parts[1]}/",
                    info=status,
                )
            )
        self._catalog_cache = out
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        h1 = soup.select_one("h1")
        title = _text(h1) if h1 else ""
        if not title:
            raise LNException(f"No title on {self.novel_url}")
        self.novel_title = title

        main = soup.select_one("main") or soup.body
        assert main is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        lines = [
            l.strip() for l in main.get_text("\n", strip=True).split("\n") if l.strip()
        ]
        fields: dict[str, Any] = {}
        for i, line in enumerate(lines[:-1]):
            if not line.endswith(":"):
                continue
            key = line.rstrip(":").strip().lower()
            if key in _DETAIL_LABELS and key not in fields and len(lines[i + 1]) < 200:
                fields[key] = lines[i + 1].strip()

        self.novel_author = fields.get("author", "")
        self.translators = [fields["translator"]] if fields.get("translator") else []
        self.status = _STATUS.get(fields.get("status", "").lower(), NovelStatus.unknown)

        meta = str(soup.select_one("meta[name='description']"))
        self.novel_synopsis = (meta.get("content") or "").strip() if meta else ""

        img = next(
            (
                i
                for i in main.select("img")
                if "cover" in (str(i.get("alt") or "")).lower()
            ),
            None,
        )
        self.novel_cover = self.image_url(img) if img is not None else None

        tags: list[Any] = []
        for a in main.select("a[href^='/genres/'], a[href^='/tags/']"):
            t = _text(a)
            if t and t not in tags:
                tags.append(t)
        self.novel_tags = tags
        if _ADULT.search(" ".join(tags + [self.novel_synopsis])):
            self.is_adult = True

        chapters_url = self.novel_url.rstrip("/") + "/chapters/"
        base_path = urlparse(self.novel_url).path.rstrip("/") + "/chapters"
        listing = self.get_soup(chapters_url)
        entries: list[Any] = []  # (volume, number, url, title)
        seen = set()
        for a in listing.select("a[href]"):
            path = urlparse(str(a["href"])).path.rstrip("/")
            if not path.startswith(base_path + "/") or path in seen:
                continue
            seen.add(path)
            # "Chapter 158: Extra 2 → Sep 14, 2024": label, then title, then the date.
            raw = _text(a).split("→")[0].strip()
            m = _CHAPTER_LABEL.match(raw)
            if m:
                vol = int(m.group(1)) if m.group(1) else None
                num, label = int(m.group(2) or m.group(3)), raw[m.end() :].strip()
            else:
                vol, num, label = None, None, raw
            entries.append((vol, num, f"{self.home_url.rstrip('/')}{path}/", label))

        # The list is sorted by upload date, and chapters sharing a date come out in no
        # fixed order. Reading order is (volume, chapter number) from each label. A numbered
        # entry with no volume label takes the highest volume label ("Chapter N" entries come
        # after the volume-labelled ones). If any label has no number, the list is reversed.
        if entries and all(num is not None for _, num, _, _ in entries):
            top = max((e[0] for e in entries if e[0] is not None), default=0)
            entries.sort(key=lambda e: (e[0] if e[0] is not None else top, e[1]))
        else:
            entries.reverse()
        for _, _, url, label in entries:
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=url, title=label, volume=1)
            )
        if not self.chapters:
            raise LNException(f"No chapters for {self.novel_url}")
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        main = soup.select_one("main") or soup.body
        assert main is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        box = max(
            main.find_all("div"),
            key=lambda d: len(d.find_all("p", recursive=False)),
            default=None,
        )
        if box is None or not box.find_all("p", recursive=False):
            if _LOCKED.search(main.get_text(" ", strip=True)):
                raise LockedChapter(f"Locked chapter: {chapter.url}")
            raise LNException(f"No chapter body at {chapter.url}")
        for junk in box.select(
            "script, style, iframe, ins, button, form, .support-popup"
        ):
            junk.decompose()
        # A leading paragraph that repeats the chapter title is dropped: the downloader adds the title itself.
        want = " ".join((chapter.title or "").lower().split())
        first = next((p for p in box.find_all("p", recursive=False)[:2]), None)
        if want and first is not None:
            got = " ".join(first.get_text(" ", strip=True).lower().split())
            if got.startswith(want):
                first.decompose()
        return self.cleaner.extract_contents(box)
