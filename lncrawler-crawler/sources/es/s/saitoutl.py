"""saitoutl.com — Spanish translation hub (Next.js) with several groups.

Novels live at ``/novela/<slug>``; each novel page lists its chapters as
``/novela/<slug>/capitulo-N`` links. Groups (``/a/<group>``) and the home page
list novel cards. Chapter bodies are in ``article.lector .lector__texto``.
Chapters that are image-only (0 palabras) are kept with their images.
Browse and search read the group pages; there is no separate JSON API.
"""

import json
import logging
import re
from html import unescape
from typing import ClassVar, cast
from urllib.parse import quote_plus, unquote, urlparse

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

# Cards are server-rendered as RSC payload: the href comes first, then the cover
# alt ("Portada de <title>") of the same card. Matches both plain and escaped quotes.
CARD_RE = re.compile(r'/novela/([a-z0-9-]+)\\?"|Portada de ([^\\"<]+)')
# Group pages also embed a schema.org ItemList: "url":"…/novela/<slug>","name":"<title>".
JSONLD_NAME_RE = re.compile(
    r'"url":"https://saitoutl\.com/novela/([a-z0-9-]+)","name":"((?:[^"\\]|\\.)*)"'
)
CHAPTER_HREF_RE = re.compile(r"^/novela/([a-z0-9-]+)/capitulo-(\d+)/?$")
GROUP_HREF_RE = re.compile(r"^/a/([a-z0-9-]+)/?$")
MAX_GROUPS = 20


def _jsonld_names(html: str) -> dict[str, str]:
    """slug -> full novel title, from the ItemList. Card alt text is often cut short."""
    names: dict[str, str] = {}
    for slug, raw in JSONLD_NAME_RE.findall(html):
        try:
            names.setdefault(slug, json.loads('"' + raw + '"').strip())
        except ValueError:
            continue
    return names


FOOTER_RE = re.compile(
    r"Sígueme en|Visita mi página|saitoutl\.com|saitoutranslations", re.IGNORECASE
)


class SaitouTlCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://saitoutl.com/",
    ]
    language = "es"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._catalog: dict[str, str] | None = None  # slug -> title

    # -- helpers ------------------------------------------------------- #

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}novela/{slug}"

    def _group_slugs(self) -> list[str]:
        soup = self.get_soup(self.home_url)
        slugs: list[str] = []
        for a in soup.select("a[href]"):
            m = GROUP_HREF_RE.match(str(a["href"]).split("?")[0])
            if m and m.group(1) not in slugs:
                slugs.append(m.group(1))
        return slugs[:MAX_GROUPS]

    def _cards(self, html: str) -> dict[str, str]:
        found: dict[str, str | None] = {}
        pending: str | None = None
        for m in CARD_RE.finditer(html):
            if m.group(1):
                slug = m.group(1)
                if slug not in found:
                    found[slug] = None
                    pending = slug
            elif pending is not None:
                found[pending] = unescape(m.group(2)).strip()
                pending = None
        names = _jsonld_names(html)
        return {
            slug: names.get(slug) or title or slug.replace("-", " ").capitalize()
            for slug, title in found.items()
        }

    def _get_catalog(self) -> dict[str, str]:
        if self._catalog is None:
            catalog: dict[str, str] = {}
            for group in self._group_slugs():
                resp = self.get_response(f"{self.home_url}a/{group}")
                for slug, title in self._cards(resp.text).items():
                    catalog.setdefault(slug, title)
            if not catalog:
                raise LNException("No novels found on the group pages")
            self._catalog = catalog
        return self._catalog

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        resp = self.get_response(f"{self.home_url}buscar?q={quote_plus(query)}")
        results: list[SearchResult] = []
        for slug, title in self._cards(resp.text).items():
            results.append(SearchResult(title=title, url=self._novel_url(slug)))
            if len(results) >= 50:
                break
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        catalog = self._get_catalog()
        items = sorted(catalog.items(), key=lambda kv: kv[1].lower())
        return [
            SearchResult(title=title, url=self._novel_url(slug))
            for slug, title in items[offset : offset + limit]
        ]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        soup = self.get_soup(self._novel_url(slug))

        title = soup.select_one("h1.ficha__titulo")
        if title is None:
            raise LNException(f"No novel page found for '{slug}'")
        self.novel_title = title.get_text(" ", strip=True)

        cover = soup.select_one(".ficha__portada img[src]")
        if cover is not None:
            self.novel_cover = self.absolute_url(cover["src"])

        synopsis = soup.select_one(".sinopsis__texto")
        if synopsis is not None:
            self.novel_synopsis = synopsis.get_text("\n", strip=True)

        body_text = soup.select_one(".ficha__cuerpo")
        text = body_text.get_text(" ", strip=True) if body_text else ""
        if re.search(r"\bEn curso\b", text):
            self.status = NovelStatus.ongoing
        elif re.search(r"\b(Finalizada|Completada)\b", text):
            self.status = NovelStatus.completed
        elif re.search(r"\bEn pausa\b", text):
            self.status = NovelStatus.hiatus

        numbered: dict[int, str] = {}
        for a in soup.select("a[href]"):
            m = CHAPTER_HREF_RE.match(str(a["href"]).split("?")[0])
            if not m or m.group(1) != slug:
                continue
            num = int(m.group(2))
            if num not in numbered:
                title_tag = a.select_one(".cap__titulo")
                title = cast(
                    Tag, title_tag.get_text(" ", strip=True) if title_tag else ""
                )
                numbered[num] = "" if title == "Empezar a leer" else title

        if not numbered:
            raise LNException(f"No chapters listed for '{slug}'")

        for idx, num in enumerate(sorted(numbered), start=1):
            self.chapters.append(
                Chapter(
                    id=idx,
                    url=f"{self._novel_url(slug)}/capitulo-{num}",
                    title=numbered[num],
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("article.lector .lector__texto")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        # The translator's footer (social/site links) is added to every chapter.
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) < 200 and FOOTER_RE.search(text):
                p.decompose()
        for img in body.find_all("img", src=True):
            img["src"] = self.absolute_url(img["src"])
        return self.cleaner.extract_contents(body)
