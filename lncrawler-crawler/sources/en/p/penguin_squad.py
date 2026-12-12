"""penguin-squad.com — Next.js App Router (RSC), human translations.

Routes (all server-rendered, no API):

* ``GET /novels`` and ``/novels?page=N``  catalog cards, 60 per page
* ``GET /search?q=<q>``                   search, same card markup
* ``GET /novels/<slug>``                  metadata (LD+JSON Book, genre/tag
                                          links, status badge) and the chapter
                                          list, which sits in the RSC payload
* ``GET /novels/<slug>/<chapter-slug>``   chapter body (``div.reader-content``)

Premium chapters are paywalled. Their page keeps about 150 words and an
"Unlock this chapter" block, so they are left out of the chapter list and
counted in the log. Measured on 4 novels: 180 of 477 chapters are premium
(37.7%), so the site is not treated as mostly paywalled.

``rsc_payload`` and ``rsc_objects`` are a generic App Router helper: they join
the ``self.__next_f.push`` flight chunks and cut balanced JSON objects out of
the result. They are kept identical to the copy in ``dreamy_translations.py``.
"""

import json
import logging
import re
from html import escape
from typing import Any, ClassVar
from urllib.parse import quote, urlencode

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_objects, rsc_payload

logger = logging.getLogger(__name__)


_MAX_CATALOG_PAGES = 20
_SEARCH_LIMIT = 20
_CHAPTER_START = re.compile(r'\{"id":"[0-9a-f-]{36}","title":')


# -- helpers --------------------------------------------------------------- #


def _names(value: Any) -> list[str]:
    """Names from an LD+JSON value: a dict, a list of dicts, or plain strings."""
    items = value if isinstance(value, list) else [value]
    names: list[str] = []
    for item in items:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


def _unique(values: Any) -> list[str]:
    out: list[str] = []
    for value in values:
        value = (value or "").strip()
        if value and value not in out:
            out.append(value)
    return out


class PenguinSquadCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://penguin-squad.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _novel_slug(self, url: str = "") -> str:
        match = re.search(r"/novels/([^/?#]+)", url or self.novel_url)
        return match.group(1) if match else ""

    def _cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        for link in soup.select('a[href^="/novels/"]'):
            href = (str(link.get("href") or "")).split("?")[0]
            slug = href[len("/novels/") :]
            title_tag = link.select_one("h3")
            if (
                not slug
                or "/" in slug
                or slug in seen
                or not isinstance(title_tag, Tag)
            ):
                continue
            seen.add(slug)
            genre = link.select_one("p")
            image = link.select_one("img")
            results.append(
                SearchResult(
                    title=title_tag.get_text(" ", strip=True),
                    url=f"{self.home_url}novels/{quote(slug)}",
                    info=genre.get_text(" ", strip=True)
                    if isinstance(genre, Tag)
                    else None,
                    cover=self.image_url(image) if isinstance(image, Tag) else None,
                )
            )
        return results

    # -- Crawler API --------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        soup = self.get_soup(f"{self.home_url}search?{urlencode({'q': query})}")
        return self._cards(soup)[:_SEARCH_LIMIT]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            if len(results) >= offset + limit:
                break
            url = f"{self.home_url}novels" + (f"?page={page}" if page > 1 else "")
            fresh = [c for c in self._cards(self.get_soup(url)) if c.url not in seen]
            if not fresh:
                break
            for card in fresh:
                seen.add(card.url)
                results.append(card)
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        slug = self._novel_slug()
        if not slug:
            raise ValueError(f"Cannot determine novel slug from {self.novel_url!r}")
        url = f"{self.home_url}novels/{quote(slug)}"
        html = self.get_response(url).text
        soup = self.make_soup(html)

        book: dict[str, Any] = {}
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or script.get_text() or "")
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Book":
                book = data
                break

        title = book.get("name") if isinstance(book.get("name"), str) else ""
        if not title:
            heading = soup.select_one("h1")
            title = (
                heading.get_text(" ", strip=True) if isinstance(heading, Tag) else ""
            )
        self.novel_title = title.strip()
        self.novel_author = ", ".join(_names(book.get("author")))
        self.translators = _names(book.get("translator"))
        self.alternative_titles = _names(book.get("translationOfWork"))

        image = book.get("image")
        if isinstance(image, list):
            image = image[0] if image else None
        if isinstance(image, dict):
            image = image.get("url")
        if not isinstance(image, str) or not image:
            meta = soup.select_one('meta[property="og:image"]')
            image = meta.get("content") if isinstance(meta, Tag) else None
        self.novel_cover = self.absolute_url(image) if image else None

        meta = str(soup.select_one('meta[name="description"]'))
        self.novel_synopsis = (
            (str(meta.get("content") or "")).strip() if isinstance(meta, Tag) else ""
        )

        self.status = NovelStatus.unknown
        for node in soup.select("span"):
            key = node.get_text(strip=True).lower()
            parsed = parse_status(key)
            if parsed is not None:
                self.status = parsed
                break

        self.genres = _unique(
            a.get_text(" ", strip=True)
            for a in soup.select('a[href^="/novels?genre="]')
        )
        self.tags = _unique(
            a.get_text(" ", strip=True) for a in soup.select('a[href^="/novels?tag="]')
        )
        self.novel_tags = self.genres + self.tags

        rows: dict[str, Any] = {}
        for obj in rsc_objects(rsc_payload(html), _CHAPTER_START):
            number = obj.get("chapter_number")
            if isinstance(number, int) and obj.get("slug"):
                rows.setdefault(number, obj)

        locked = 0
        self.volumes.append(Volume(id=1, title="Volume 1"))
        for number in sorted(rows):
            row = rows[number]
            if row.get("premium"):
                locked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=(row.get("title") or "").strip(),
                    url=f"{url}/{quote(str(row['slug']))}",
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, %d premium chapters skipped",
            self.novel_title,
            len(self.chapters),
            locked,
        )
        if not self.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.make_soup(self.get_response(chapter.url).text)
        reader = soup.select_one("div.reader-content")
        if not isinstance(reader, Tag):
            return ""
        if "Unlock this chapter" in reader.get_text(" "):
            return ""
        paragraphs: list[Any] = []
        for para in reader.find_all("p"):
            if "sr-only" in (para.get("class") or []):
                continue
            text = para.get_text(" ", strip=True)
            if text:
                paragraphs.append(f"<p>{escape(text)}</p>")
        return "\n".join(paragraphs)
