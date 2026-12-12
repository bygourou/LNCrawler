"""Dragonholic Translations (dragonholictranslations.com). English, WordPress (Lumina theme).

The old host dragonholic.com only serves a "We Have Moved" page; it is kept in
``base_url`` so the move is recognised, but nothing is read from it.

- Catalog: ``/series/page/N/?sort=new&order=desc`` cards (12 per page); search is
  ``/series/?search=<q>``.
- Chapter list: ``/api/chapters?series_id=<id>&sort_order=asc&load_all=1`` (one call
  per novel). The series id is the ``seriesId`` value in the novel page script.
- Body: the chapter HTML page (``div.chapter-content``). The REST ``content`` field
  is empty on this site, so the HTML is the only source of text.

Paywall is judged per novel. A chapter with ``is_premium`` set is locked (a
"Premium Content" placeholder body) and is skipped and logged; a novel with no
free chapters raises an error so it is not offered as an empty book. Many novels
are fully free, others are mostly locked.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)
_CARDS_PER_PAGE = 12
_MAX_PAGES = 100  # 1200 novels in the "new" listing
_LOCK_MARK = "Premium Content"
_STATUS_RE = re.compile(r"(?i)\b(ongoing|completed|hiatus)\b")
_ZWSP = re.compile(r"\u200b")  # zero-width spaces the site puts in titles and blurbs


class DragonholicCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://dragonholictranslations.com/",
        "https://dragonholic.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- listings ------------------------------------------------------ #

    def _cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out, seen = [], set()
        for a in soup.select('a.group.flex[href^="/series/"]'):
            url = self.absolute_url(a["href"]).rstrip("/")
            if url in seen:
                continue
            seen.add(url)
            img = str(a.select_one("img") or "")
            title = unescape((img.get("alt") if img else "") or "").strip()
            if not title:
                title = a.get_text(" ", strip=True)
            status = _STATUS_RE.search(a.get_text(" ", strip=True))
            out.append(
                SearchResult(
                    title=title,
                    url=url,
                    info=status.group(1).capitalize() if status else None,
                    cover=self.image_url(img) if img is not None else None,
                )
            )
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}series/?search={quote_plus(query)}")
        return self._cards(soup)[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        pages = min(-(-(offset + limit) // _CARDS_PER_PAGE), _MAX_PAGES)
        out: list[SearchResult] = []
        seen = set()
        for page in range(1, pages + 1):
            path = "series/" if page == 1 else f"series/page/{page}/"
            soup = self.get_soup(f"{self.home_url}{path}?sort=new&order=desc")
            cards = [c for c in self._cards(soup) if c.url not in seen]
            if not cards:
                break
            for c in cards:
                seen.add(c.url)
            out += cards
        return out[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def _parse_page(self, soup: BeautifulSoup) -> None:
        h1 = soup.select_one("h1")
        self.novel_title = h1.get_text(" ", strip=True) if h1 else ""

        author = soup.select_one('a[href*="/author/"]')
        if author:
            self.novel_author = author.get_text(" ", strip=True)

        tags: list[Any] = []
        for a in soup.select('a[href*="/genre/"]'):
            name = a.get_text(" ", strip=True)
            if name and name.lower() not in {t.lower() for t in tags}:
                tags.append(name)
        self.novel_tags = tags

        head = next(
            (
                h
                for h in soup.select("h2, h3, h4")
                if h.get_text(strip=True).lower() == "synopsis"
            ),
            None,
        )
        if head is not None:
            # The blurb follows the heading as <p> tags or bare text nodes, up to
            # the next heading. Collect each non-empty text piece as a paragraph.
            paras: list[Any] = []
            for sib in head.next_siblings:
                if getattr(sib, "name", None) in ("h1", "h2", "h3", "h4"):
                    break
                if isinstance(sib, str):
                    text = sib.strip()
                else:
                    text = " ".join(sib.stripped_strings)
                if text:
                    paras.append(text)
            if paras:
                self.novel_synopsis = "\n\n".join(paras)

        # The current theme renders the blurb in an Alpine box with no heading:
        # <div x-ref="synopsis"><p>...</p></div>. It takes precedence when present.
        box = soup.select_one('div[x-ref="synopsis"]')
        if box is not None:
            blurb: list[Any] = []
            for p in box.find_all("p"):
                text = re.sub(
                    r"\s+", " ", _ZWSP.sub("", " ".join(p.stripped_strings))
                ).strip()
                if text:
                    blurb.append(text)
            if blurb:
                self.novel_synopsis = "\n\n".join(blurb)

        # Status is a pill badge next to the title ("OnGoing"), no label.
        self.status = NovelStatus.unknown
        for node in soup.find_all(string=True):
            word = node.strip().lower()
            parsed = parse_status(word)
            if parsed is not None:
                self.status = parsed
                break

        for img in soup.select("img[alt]"):
            if str(img.get("alt", "") or "").strip() == self.novel_title and img.get(
                "src"
            ):
                self.novel_cover = self.image_url(img)
                break

    def read_novel_info(self) -> None:
        novel = self.novel_url.rstrip("/") + "/"
        soup = self.get_soup(novel)
        self._parse_page(soup)

        m = re.search(r"seriesId:\s*(\d+)", str(soup))
        if not m:
            raise LNException(f"Series id not found on {novel}")
        data = self.get_json(
            f"{self.home_url}api/chapters?series_id={m.group(1)}"
            "&sort_order=asc&load_all=1",
            headers={
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": novel,
            },
        )
        items = (data or {}).get("chapters") or []
        if (data or {}).get("hasMore"):
            logger.warning("Chapter list of %s may be incomplete (hasMore)", novel)

        # Volumes: named when the API gives volume_name; unnamed chapters
        # inherit the most recent name (or the first one at the start).
        names = [(i.get("volume_name") or "").strip() for i in items]
        first_name = next((n for n in names if n), "")
        vol_ids: dict[str, Any] = {}
        current = first_name
        locked = 0
        seen = set()
        for item, vname in zip(items, names):
            if item.get("is_premium"):
                locked += 1
                continue
            slug = (item.get("slug") or "").strip()
            url = f"{novel}{slug}/"
            if not slug or url in seen:
                continue
            seen.add(url)
            if vname:
                current = vname
                vol_ids.setdefault(vname, len(vol_ids) + 1)
            name = _ZWSP.sub(
                "", (item.get("heading") or item.get("name") or "")
            ).strip()
            sub = _ZWSP.sub("", (item.get("subtitle") or "")).strip()
            title = f"{name} – {sub}" if name and sub else (name or sub)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=title,
                    volume=vol_ids.get(current, 1),
                    volume_title=current or None,
                )
            )

        if locked:
            logger.info("Skipped %d locked (premium) chapter(s) of %s", locked, novel)
        if not self.chapters:
            raise LNException(f"No free chapters on {novel} (all premium)")

        if vol_ids:
            self.volumes = [Volume(id=i, title=n) for n, i in vol_ids.items()]
        else:
            self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.chapter-content") or soup.select_one(
            "div.prose.chapter-content"
        )
        if body is None:
            raise LNException(f"Chapter body not found: {chapter.url}")
        text = body.get_text(" ", strip=True)
        if _LOCK_MARK in text and len(text) < 300:
            raise LockedChapter(f"Locked chapter (login/purchase): {chapter.url}")
        return self.cleaner.extract_contents(body)
