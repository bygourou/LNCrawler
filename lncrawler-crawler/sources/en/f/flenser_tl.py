"""Flenser TL (flenser-tl.nz) — human translations on a Jekyll / Just the Docs site.

Static HTML, no paywall or lock markers (the Ko-fi note is a support request).

    /                                   sidebar nav: every novel with its chapter tree
    /docs/<Title>/<slug>.html           novel page: description, tags, author, cover
    /docs/<Title>/.../<episode>.html    episode page: body is the <p> list in <main>

The sidebar nav is the same on every page, so one request gives the catalog and
the chapter tree. Groups that have children (chapters, parts, volumes) become
volumes; leaf links are chapters. Novels with no groups get a single volume.
"""

import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_BASE = "https://flenser-tl.nz/"
_SKIP_PAGES = {"book-list", "tags", "authors"}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _loose(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _clean(text).lower().replace("’", "'"))


def _is_novel_href(href: str) -> bool:
    """/docs/<Title>/<page>.html, exactly two segments below /docs/."""
    path = unquote(urlparse(href).path)
    match = cast("re.Match[str]", re.search(r"/docs/([^/]+)/([^/]+)\.html$", path))
    return bool(match) and match.group(2) not in _SKIP_PAGES


class FlenserTlCrawler(Crawler):
    base_url: ClassVar[list[Any]] = [_BASE]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog: list[SearchResult] | None = None

    def _nav_root(self, soup: BeautifulSoup) -> Any:
        return soup.select_one("nav#site-nav ul.nav-list")

    def _top_items(self, nav: Any) -> list[Tag]:
        items: list[Any] = []
        for li in nav.find_all("li", recursive=False):
            link = li.find("a", recursive=False, href=True)
            if link is not None and _is_novel_href(link["href"]):
                items.append(li)
        return items

    def _load_catalog(self) -> list[SearchResult]:
        if self._catalog is not None:
            return self._catalog
        soup = self.get_soup(_BASE)
        nav = self._nav_root(soup)
        if nav is None:
            raise ValueError("Site navigation not found on the home page")
        results: list[SearchResult] = []
        for li in self._top_items(nav):
            link = cast(Tag, li.find("a", recursive=False, href=True))
            results.append(
                SearchResult(
                    title=_clean(link.get_text(" ")),
                    url=self.absolute_url(link["href"]),
                )
            )
        if not results:
            raise ValueError("No novels found in the site navigation")
        self._catalog = results
        return results

    def search_novel(self, query: str) -> list[SearchResult]:
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        if not words:
            return []
        return [
            item
            for item in self._load_catalog()
            if all(w in item.title.lower() for w in words)
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        return self._load_catalog()[offset : offset + limit]

    def read_novel_info(self) -> None:
        self.novel_edition = ""
        soup = self.get_soup(self.novel_url)
        main = soup.find("main")
        nav = self._nav_root(soup)
        if not isinstance(main, Tag) or nav is None:
            raise ValueError(f"Unexpected page layout: {self.novel_url!r}")

        page_path = unquote(urlparse(self.novel_url).path)
        top = None
        for li in self._top_items(nav):
            link = cast(Tag, li.find("a", recursive=False, href=True))
            if unquote(urlparse(self.absolute_url(link["href"])).path) == page_path:
                top = li
                assert top is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
                assert top is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
                break
        if top is None:
            raise ValueError(f"Novel not in site navigation: {self.novel_url!r}")
        self.novel_title = _clean(
            cast(Tag, top.find("a", recursive=False)).get_text(" ")
        )

        self._read_main(main)
        self._list_chapters(top)

    def _read_main(self, main: Tag) -> None:
        heading_text: dict[str, Any] = {}
        for h2 in main.find_all("h2"):
            heading_text[_clean(h2.get_text(" "))] = h2

        original = heading_text.get("Original Title")
        if original is not None:
            value = original.find_next_sibling("p")
            if value is not None and _clean(value.get_text(" ")):
                self.alternative_titles = [_clean(value.get_text(" "))]

        tags: list[str] = []
        status = NovelStatus.unknown
        tag_block = cast(Tag, main.find("a", href=re.compile(r"tags\.html#")))
        assert tag_block is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if tag_block is not None:
            for a in cast(Tag, tag_block.find_parent()).find_all(
                "a", href=re.compile(r"tags\.html#")
            ):
                label = _clean(a.get_text(" "))
                if not label:
                    continue
                if label.lower() == "complete":
                    status = NovelStatus.completed
                elif label.lower() == "ongoing":
                    status = NovelStatus.ongoing
                elif label.lower() == "hiatus":
                    status = NovelStatus.hiatus
                else:
                    tags.append(label)
        self.tags = list(dict.fromkeys(tags))
        self.novel_tags = list(self.tags)
        self.genres = []
        self.status = status

        for p in main.find_all("p", recursive=False):
            text = _clean(p.get_text(" "))
            match = re.search(r"Author:\s*(.+)$", text)
            if match:
                self.novel_author = _clean(match.group(1))
                break

        description = heading_text.get("Description")
        paragraphs: list[Any] = []
        if description is not None:
            for sib in description.find_next_siblings():
                if sib.name == "h2":
                    break
                if sib.name != "p":
                    continue
                text = _clean(sib.get_text(" "))
                if not text or "Author:" in text or "Japanese Web Novel" in text:
                    continue
                paragraphs.append(f"<p>{sib.decode_contents()}</p>")
        self.novel_synopsis = "".join(paragraphs)

        img = main.find("img")
        if img is not None:
            self.novel_cover = self.image_url(img)

    def _list_chapters(self, top: Tag) -> None:
        # (volume label, title, url) for each leaf, in nav order.
        leaves: list[Any] = []

        def walk(ul: Tag, group: str | None) -> None:
            for li in ul.find_all("li", recursive=False):
                link = li.find("a", recursive=False, href=True)
                sub = li.find("ul", recursive=False)
                if sub is not None:
                    label = _clean(link.get_text(" ")) if link else ""
                    walk(sub, group if group is not None else (label or None))
                    continue
                if link is None:
                    continue
                leaves.append(
                    (group, _clean(link.get_text(" ")), self.absolute_url(link["href"]))
                )

        walk(top.find("ul", recursive=False) or top, None)

        volume_ids: dict[str, Any] = {}
        volumes: list[Volume] = []
        chapters: list[Chapter] = []
        seen = set()
        for group, title, url in leaves:
            if url in seen:
                continue
            seen.add(url)
            key = group or ""
            if key not in volume_ids:
                volume_ids[key] = len(volumes) + 1
                volumes.append(Volume(id=volume_ids[key], title=group or "Volume 1"))
            chapters.append(
                Chapter(
                    id=len(chapters) + 1,
                    url=url,
                    title=title,
                    volume=volume_ids[key],
                )
            )

        self.volumes = volumes
        self.chapters = chapters
        logger.info("Found %d chapters in %d volumes", len(chapters), len(volumes))

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        main = soup.find("main")
        if not isinstance(main, Tag):
            return ""
        paragraphs: list[Tag] = list(main.find_all("p", recursive=False))
        # The first paragraph repeats the episode title; curly and straight quotes differ.
        if paragraphs and _loose(paragraphs[0].get_text(" ")) == _loose(chapter.title):
            paragraphs = paragraphs[1:]
        return "".join(
            f"<p>{p.decode_contents()}</p>"
            for p in paragraphs
            if _clean(p.get_text(" "))
        )
