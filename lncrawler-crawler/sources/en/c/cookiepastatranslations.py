"""Cookiepasta Translations (cookiepastatranslations.com). WordPress (Neve/Solace theme), human English.

Catalog: /novel/ archive (5 novels); search: /?s=. Novel page: cover, author, genre, blurb and a
chapter table with titles. Chapter list: chapter-sitemap.xml grouped by novel slug (/<novel>/ch-N/).
Some chapters are filed under a legacy /chapter/<initials>-N/ URL, where <initials> is the first
letter of each word in the novel slug. Body: div.chapter-content.
Site header totals (e.g. 1489 for Portable Space) are larger than the published chapters; the
missing numbers return 404, so only published chapters are listed.
"""

import re
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

NON_NOVEL = {"about-us", "privacy-policy", "tos", "novel", "chapter", "category"}


def _initials(slug: str) -> str:
    """Legacy chapter prefix of a novel slug: its word initials, e.g. "portable-space" -> "ps"."""
    return "".join(word[0] for word in slug.split("-") if word)


def _chapter_number(url: str, slug: str, home: str, legacy_ok: bool) -> int | None:
    """Chapter number if url belongs to novel `slug`, else None.

    A legacy URL has no slug, so it counts only when `legacy_ok` (the initials are unique in the catalog).
    """
    path = url.replace(home, "")
    legacy = re.fullmatch(r"chapter/([a-z0-9]+)-(\d+)/", path)
    if legacy and legacy_ok and legacy.group(1) == _initials(slug):
        return int(legacy.group(2))
    normal = re.fullmatch(r"([a-z0-9-]+)/ch-(\d+)/", path)
    if normal and normal.group(1) == slug:
        return int(normal.group(2))
    return None


class CookiePastaCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://cookiepastatranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _cards(self, soup: BeautifulSoup) -> list[Any]:
        out: list[SearchResult] = []
        for a in soup.select("main article a.thumbnail-link-grids"):
            href = str(a.get("href", "") or "")
            path = href.replace(self.home_url, "").strip("/")
            if not path or "/" in path or path in NON_NOVEL:
                continue
            img = a.find("img")
            out.append(
                SearchResult(
                    title=(str(img.get("alt") or "") if img else "").strip() or path,
                    url=self.home_url + path + "/",
                    cover=self.image_url(img) if img else None,
                )
            )
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        return self._cards(self.get_soup(f"{self.home_url}?s={quote_plus(query)}"))[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._cards(self.get_soup(f"{self.home_url}novel/"))[
            offset : offset + limit
        ]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title = soup.select_one("h1.novel-title")
        self.novel_title = (
            " ".join(title.get_text(" ", strip=True).split()) if title else ""
        )
        author = soup.select_one("p.novel-author")
        author_text = (
            " ".join(author.get_text(" ", strip=True).split()) if author else ""
        )
        self.novel_author = author_text.removeprefix("by ").strip()
        cover = soup.select_one(".novel-cover img")
        self.novel_cover = self.image_url(cover) if cover else None
        intro = soup.select_one(".novel-intro")
        if intro:
            paras = (
                " ".join(p.get_text(" ", strip=True).split()) for p in intro.select("p")
            )
            self.novel_synopsis = "\n".join(t for t in paras if t)
        genre_tag = soup.select_one("span.novel-genre")
        genre_text = (
            " ".join(genre_tag.get_text(" ", strip=True).split()) if genre_tag else ""
        )
        genre = genre_text.removeprefix("Genre:").strip()
        self.novel_tags = [genre] if genre else []

        # Chapter table on the novel page (titles) and the sitemap (which has gaps
        # and duplicates, e.g. Portable Space 158-166) are merged by chapter number.
        titles: dict[str, str] = {}
        for a in soup.select("div.table-row a.chapter-link"):
            titles[str(a["href"])] = " ".join(a.get_text(" ", strip=True).split())
        sitemap = self.get_response(self.home_url + "chapter-sitemap.xml").text
        slug = self.novel_url.rstrip("/").split("/")[-1]
        catalog = [
            r.url.rstrip("/").split("/")[-1]
            for r in self._cards(self.get_soup(f"{self.home_url}novel/"))
        ]
        legacy_ok = (
            slug in catalog
            and [_initials(s) for s in catalog].count(_initials(slug)) == 1
        )
        urls: dict[int, str] = {}
        for loc in list(titles) + re.findall(r"<loc>([^<]+)</loc>", sitemap):
            num = _chapter_number(loc, slug, self.home_url, legacy_ok)
            if num is not None:
                urls.setdefault(num, loc)
        self.chapters = [
            Chapter(id=i, url=urls[n], title=titles.get(urls[n], ""), volume=1)
            for i, n in enumerate(sorted(urls), 1)
        ]
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.chapter-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        # Leading title line (<h2>/<h3>, or "Chapter N: <title>" paragraph) repeats the TOC title.
        first = body.find(True)
        if first is not None:
            text = " ".join(first.get_text(" ", strip=True).split())
            if (
                first.name in ("h2", "h3")
                or (
                    first.name == "p"
                    and (re.match(r"Chapter \d+:", text) or text == chapter.title)
                )
            ) and len(text) < 150:
                first.decompose()
        return self.cleaner.extract_contents(body)
