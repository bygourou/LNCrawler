"""Nine Heavens (nineheavens.org). Korean web novels (murim, fantasy) translated into English.

- Catalog and search: /novels/ cards (?page=N, ?q=term), 30 per page.
- Novel page: metadata in the .key-values list (Author, Translator, Original title,
  Also known as, Type, Translation status); the chapter list is at ?tab=chapters&page=N.
- Chapter rows marked ``is-premium`` are elixir-locked ("Free from <date>") and skipped,
  counted in the log. A locked chapter page has no ``.reader-body``.
- Single volume per novel (the site does not group chapters).
"""

import logging
import re
from typing import ClassVar, cast
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

SITE = "https://nineheavens.org"
_MAX_PAGES = 60
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_STATUS_CHIPS = {"ongoing", "completed", "hiatus"}
# Header/footer lines the site's translators paste into every chapter body.
_WATERMARK_RE = re.compile(
    r"^(=+|Translated by .*|Updated by .*|Read (more |it )?(only )?(at|on) nineheavens\.org\.?)$",
    re.IGNORECASE,
)


class NineHeavensCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [SITE + "/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out: list[SearchResult] = []
        for card in soup.select("article.novel-card"):
            a = card.select_one("h3 a")
            if a is None:
                continue
            parts = [
                el.get_text(strip=True)
                for el in (
                    card.select_one(".origin-chip"),
                    card.select_one(".novel-card-genres"),
                )
                if el is not None and el.get_text(strip=True)
            ]
            out.append(
                SearchResult(
                    title=a.get_text(strip=True),
                    url=self.absolute_url(a["href"]),
                    info=" · ".join(parts) or None,
                    cover=self.image_url(card.select_one("img.cover-image")),
                )
            )
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        return self._cards(self.get_soup(f"{SITE}/novels/?q={quote_plus(query)}"))[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        items: list[SearchResult] = []
        seen: set[str] = set()
        for page in range(1, _MAX_PAGES + 1):
            cards = self._cards(self.get_soup(f"{SITE}/novels/?page={page}"))
            if not cards:
                break
            for c in cards:
                if c.url not in seen:
                    seen.add(c.url)
                    items.append(c)
            if len(items) >= offset + limit:
                break
        return items[offset : offset + limit]

    def read_novel_info(self) -> None:
        base = self.novel_url.rstrip("/") + "/"
        soup = cast(Tag, self.get_soup(base))
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker

        self.novel_title = cast(Tag, soup.select_one("h1")).get_text(strip=True)
        kv = {
            dt.get_text(strip=True): dt.find_next_sibling("dd")
            for dt in soup.select(".key-values dt")
        }

        def text(key: str) -> str:
            dd = kv.get(key)
            return dd.get_text(" ", strip=True) if dd is not None else ""

        def names(key: str) -> list[str]:
            dd = kv.get(key)
            if dd is None:
                return []
            links = [a.get_text(strip=True) for a in dd.find_all("a")]
            return [n for n in links or [dd.get_text(" ", strip=True)] if n]

        self.novel_author = text("Author")
        self.translators = names("Translator")
        self.editors = names("Editor")
        self.novel_edition = text("Type").split(",")[0].strip().title()
        self.alternative_titles = [
            t for t in [text("Original title"), text("Also known as")] if t
        ]
        self.status = _STATUS.get(text("Translation").lower(), NovelStatus.unknown)

        cover = soup.select_one("img.cover-image")
        self.novel_cover = self.image_url(cover)

        prose = soup.select_one(".prose")
        if prose is not None:
            paras = [p.get_text(" ", strip=True) for p in prose.find_all("p")]
            self.novel_synopsis = "\n".join(p for p in paras if p) or prose.get_text(
                " ", strip=True
            )

        chips = [c.get_text(strip=True) for c in soup.select(".chip")]
        self.novel_tags = list(
            dict.fromkeys(c for c in chips if c and c.lower() not in _STATUS_CHIPS)
        )

        rows: list[tuple[str, str]] = []
        locked = 0
        seen: set[str] = set()
        for page in range(1, _MAX_PAGES + 1):
            page_soup = self.get_soup(f"{base}?tab=chapters&page={page}")
            links = page_soup.select("#chapters a.ct")
            if not links:
                break
            for a in links:
                if "is-premium" in (a.get("class") or []):
                    locked += 1
                    continue
                url = self.absolute_url(a["href"])
                if url in seen:
                    continue
                seen.add(url)
                title = a.select_one(".ct-t b") or a.select_one(".ct-t")
                rows.append((url, title.get_text(strip=True) if title else ""))
        # The list is newest first; reading order is the reverse.
        self.volumes = [Volume(id=1)]
        for url, chap_title in reversed(rows):
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=url, title=chap_title, volume=1)
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("article.reader .reader-body")
        if body is None:
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        # Translators put the header/footer lines in one <p> separated by <br>.
        for p in body.find_all("p"):
            lines = [ln for ln in p.get_text("\n", strip=True).split("\n") if ln]
            if lines and all(_WATERMARK_RE.match(ln) for ln in lines):
                p.decompose()
        return self.cleaner.extract_contents(body)
