"""Draconictls (draconictls.com): English light novel translations, custom site (no API).

- Discovery: the home page links every chapter as ``/<slug>/chapter/<n>``. A slug is either a
  standalone novel or one volume of a series. A series page ``/<slug>`` with an "Available
  Volumes" section groups its volume slugs (the series page slug need not match the volume
  slugs). Volume slugs not claimed by a series page are grouped by the slug with its
  ``-v<N>`` / ``-v<N>_<M>`` suffix removed.
- Series page metadata: the "Series Information" label/value lines (author, illustrator,
  publisher, genre/theme, status, translator, original title), the "Complete English
  Translation by" line, the edition from the lead line, and the "Story Synopsis" paragraphs.
  Standalone pages carry only the "About This Novel" blurb.
- Titles: the series page <h1>, else a chapter page <title>.
- Volumes: one Volume per volume slug, in number order; covers from the volume cards.
- Body: ``.chapter-content``; the Mimicard ``<aside>`` study ads are removed.
"""

import logging
import re
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)
_CHAPTER_HREF = re.compile(r"^/([a-z0-9_-]+)/chapter/(\d+)/?$")
_SERIES_HREF = re.compile(r"^/([a-z0-9_-]+)/?$")
assert _SERIES_HREF is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
assert _SERIES_HREF is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
_VOLUME_SUFFIX = re.compile(r"-v(\d+)(?:_(\d+))?$")
_TITLE_TAIL = re.compile(r"\s+-\s+(Chapter|Volume)\s.*$")
_TRANSLATION = re.compile(r"Complete English Translation by\s+(.+)", re.IGNORECASE)
_EDITION = re.compile(r"\b(light|web) novel series\b", re.IGNORECASE)
_LABEL_LINE = re.compile(r"^([A-Za-z][A-Za-z ]{1,30}):\s*(.+)$")
_SYNOPSIS_HEAD = re.compile(r"synopsis|about this novel", re.IGNORECASE)
# Series Information labels -> where the value goes.
_FIELD = {
    "author": "author",
    "publisher": "publisher",
    "genre": "tags",
    "theme": "tags",
    "status": "status",
    "translator": "translator",
    "original title": "alt",
}


class DraconicTlsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://draconictls.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._groups: list[dict[str, Any]] | None = None

    # ---- discovery -------------------------------------------------------

    def _build_groups(self) -> list[dict[str, Any]]:
        if self._groups is not None:
            return self._groups
        soup = self.get_soup(self.home_url)
        chapters: dict[str, dict[int, str]] = {}  # slug -> {number: label}
        for a in soup.select("a[href]"):
            m = _CHAPTER_HREF.match(str(a["href"]).split("#")[0])
            if m:
                label = a.get_text(" ", strip=True) or f"Chapter {m.group(2)}"
                chapters.setdefault(m.group(1), {}).setdefault(int(m.group(2)), label)

        # Series pages: single-segment links that are not chapter slugs. Only the ones with
        # an "Available Volumes" section are series.
        series: dict[str, dict[str, Any]] = {}
        for a in soup.select("a[href]"):
            m = _SERIES_HREF.match(str(a["href"]).split("#")[0])
            if not m or m.group(1) in chapters or m.group(1) in series:
                continue
            try:
                page = self.get_soup(self.home_url + m.group(1))
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("series page %s failed: %s", m.group(1), e)
                continue
            vols = self._available_volumes(page)
            if vols:
                series[m.group(1)] = {"soup": page, "vols": vols}

        groups: list[dict[str, Any]] = []
        claimed = set()
        for slug, info in series.items():
            slugs = [s for s in info["vols"] if s in chapters]
            if not slugs:
                continue
            claimed.update(slugs)
            groups.append(
                {
                    "slug": slug,
                    "slugs": slugs,
                    "soup": info["soup"],
                    "covers": info["vols"],
                }
            )

        by_base: dict[str, list[str]] = {}
        for slug in chapters:
            if slug not in claimed:
                by_base.setdefault(_VOLUME_SUFFIX.sub("", slug), []).append(slug)
        for base, slugs in by_base.items():
            groups.append(
                {
                    "slug": base if base in slugs else slugs[0],
                    "slugs": slugs,
                    "soup": None,
                    "covers": {},
                }
            )

        # Order groups by their first chapter on the home page.
        order = {slug: i for i, slug in enumerate(chapters)}
        groups.sort(key=lambda g: min(order[s] for s in g["slugs"]))
        for g in groups:
            g["url"] = self.home_url + g["slug"]
            g["chapters"] = {s: chapters[s] for s in g["slugs"]}
            g["title"] = self._group_title(g, chapters)
        self._groups = groups
        return groups

    def _available_volumes(self, page: Tag) -> dict[str, str]:
        """Volume slug -> cover URL ('' when none) from the page's "Available Volumes" section."""
        heading = next(
            (
                h
                for h in page.find_all(["h2", "h3"])
                if "available volumes" in h.get_text(" ", strip=True).lower()
            ),
            None,
        )
        if heading is None:
            return {}
        section = heading.find_parent() or heading
        out: dict[str, str] = {}
        for a in section.select("a[href]"):
            m = _SERIES_HREF.match(str(a["href"]).split("#")[0])
            if m and m.group(1) not in out:
                out[m.group(1)] = ""
        for img in section.select("img"):
            node: Tag | None = img
            for _ in range(4):
                if node is None:
                    break
                node = node.parent
                if node is None:
                    break
                link_tag = node.find("a", href=True)
                if link_tag and _SERIES_HREF.match(str(link_tag["href"]).split("#")[0]):
                    slug = cast(
                        "re.Match[str]",
                        _SERIES_HREF.match(str(link_tag["href"]).split("#")[0]),
                    ).group(1)
                    if slug in out and not out[slug]:
                        out[slug] = self.image_url(img) or ""
                    break
        return out

    def _group_title(
        self, g: dict[str, Any], chapters: dict[str, dict[int, str]]
    ) -> str:
        if g["soup"] is not None and g["soup"].select_one("h1"):
            return cast(str, g["soup"].select_one("h1").get_text(" ", strip=True))
        title = ""
        slug = g["slugs"][0]
        for num in sorted(chapters[slug])[:3]:
            try:
                soup = self.get_soup(f"{self.home_url}{slug}/chapter/{num}")
            except Exception:  # noqa: BLE001, S112 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                continue
            raw = soup.title.get_text(strip=True).split(" | ")[0] if soup.title else ""
            title = _TITLE_TAIL.sub("", raw).strip()
            if title:
                break
        return title

    def _group_for(self, url: str) -> dict[str, Any] | None:
        url = url.rstrip("/")
        slug = url.split("/")[-1]
        for g in self._build_groups():
            if g["url"].rstrip("/") == url or slug in g["slugs"]:
                return g
        return None

    # ---- listings ----------------------------------------------------------

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [
            SearchResult(title=g["title"], url=g["url"])
            for g in self._build_groups()
            if g["title"] and q in g["title"].lower()
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            SearchResult(title=g["title"], url=g["url"])
            for g in self._build_groups()
            if g["title"]
        ][offset : offset + limit]

    # ---- novel page --------------------------------------------------------

    def read_novel_info(self) -> None:
        group = self._group_for(self.novel_url)
        if group is None:
            raise LNException(f"Unknown Draconictls series: {self.novel_url}")
        self.novel_title = group["title"]
        self.translators = []
        soup = group["soup"] or self.get_soup(group["url"])
        # Some slug pages show a different novel's page, so metadata is taken only from a
        # page whose h1 names this novel.
        h1 = soup.select_one("h1")
        if h1 is not None and h1.get_text(" ", strip=True) == self.novel_title:
            self._apply_series_page(soup)

        volumes: list[tuple[Any, ...]] = []  # (number, slug)
        for slug in group["slugs"]:
            m = _VOLUME_SUFFIX.search(slug)
            num = (
                (int(m.group(1)) + (int(m.group(2)) / 10 if m.group(2) else 0))
                if m
                else 1
            )
            volumes.append((num, slug))
        volumes.sort()
        standalone = len(volumes) == 1 and not _VOLUME_SUFFIX.search(volumes[0][1])

        for vid, (num, slug) in enumerate(volumes, start=1):
            cover = group["covers"].get(slug) or None
            if standalone:
                self.volumes.append(Volume(id=vid))
            else:
                label = f"{num:g}"
                self.volumes.append(
                    Volume(id=vid, title=f"Volume {label}", cover_url=cover)
                )
            for n, label in sorted(group["chapters"][slug].items()):
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=label,
                        url=f"{self.home_url}{slug}/chapter/{n}",
                        volume=vid,
                    )
                )
        if not self.novel_cover:
            covers = [c for c in (group["covers"].get(s) for _, s in volumes) if c]
            self.novel_cover = covers[0] if covers else None

    def _apply_series_page(self, soup: BeautifulSoup) -> None:
        for p in soup.select("p"):
            text = p.get_text(" ", strip=True)
            m = _TRANSLATION.search(text)
            if m and m.group(1) not in self.translators:
                self.translators.append(m.group(1).strip())
            m = _EDITION.search(text)
            if m and not self.novel_edition:
                self.novel_edition = f"{m.group(1).title()} Novel"
            m = _LABEL_LINE.match(text)
            if not m:
                continue
            field = _FIELD.get(m.group(1).strip().lower())
            value = m.group(2).strip()
            if field == "author":
                self.novel_author = value
            elif field == "publisher":
                self.original_publisher = value
            elif field == "translator" and value not in self.translators:
                self.translators.append(value)
            elif field == "tags":
                self.novel_tags += [t.strip() for t in value.split(",") if t.strip()]
            elif field == "alt":
                self.alternative_titles.append(value)
            elif field == "status":
                self.status = _parse_status(value)
        self.novel_tags = list(dict.fromkeys(self.novel_tags))
        self.novel_synopsis = _synopsis(soup)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        box = soup.select_one(".chapter-content")
        if box is None:
            raise LNException(f"Chapter body not found: {chapter.url}")
        for ad in box.select("aside"):
            ad.decompose()
        return self.cleaner.extract_contents(box)


def _synopsis(soup: BeautifulSoup) -> str:
    """Paragraphs under the synopsis heading. Standalone pages nest "Story Synopsis" (h4)
    under "About This Novel" (h2), so a synopsis heading may be followed by another one."""
    for h in soup.find_all(["h2", "h3", "h4"]):
        if not _SYNOPSIS_HEAD.search(h.get_text(" ", strip=True)):
            continue
        paras: list[Any] = []
        for el in h.find_all_next(["p", "h2", "h3", "h4"]):
            if el.name != "p":
                if paras or not _SYNOPSIS_HEAD.search(el.get_text(" ", strip=True)):
                    break
                continue
            t = el.get_text(" ", strip=True)
            if t:
                paras.append(t)
        if paras:
            return "\n".join(paras)
    return ""


def _parse_status(value: str) -> NovelStatus:
    # "Complete (Original), Ongoing (Translation)": the English translation's status counts.
    text = value.lower()
    m = re.search(r"([^,()]+)\(translation\)", text)
    if m:
        text = m.group(1)
    if "ongoing" in text:
        return NovelStatus.ongoing
    if "complete" in text:
        return NovelStatus.completed
    if "hiatus" in text:
        return NovelStatus.hiatus
    return NovelStatus.unknown
