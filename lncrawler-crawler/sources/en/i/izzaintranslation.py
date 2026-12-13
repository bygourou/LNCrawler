"""Izzain Translation (izzaintranslation.com) — free English translations of Chinese novels.

Astro server-rendered HTML, no paywall and no lock markers:

    /novels/                       catalog (li.novel-card, one request)
    /search/?q=<term>              search (article.novel-row)
    /novels/<slug>/                novel page; chapters in #chapters ol.chapter-list
    /novels/<slug>/chapter-N/      chapter body in article.reader .chapter-content
"""

import logging
import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_BASE = "https://izzaintranslation.com/"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class IzzainTranslationCrawler(Crawler):
    base_url: ClassVar[list[Any]] = [_BASE]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(self.absolute_url(f"/search/?q={query}"))
        results: list[SearchResult] = []
        for card in soup.select("article.novel-row"):
            link = card.select_one("h3 a[href]")
            if link is None:
                continue
            img = card.select_one("img")
            meta = card.select_one(".meta")
            results.append(
                SearchResult(
                    title=_clean(link.get_text(" ")),
                    url=self.absolute_url(link["href"]),
                    info=_clean(meta.get_text(" ")) if meta else None,
                    cover=self.image_url(img) if img else None,
                )
            )
        return results[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        soup = self.get_soup(self.absolute_url("/novels/"))
        results: list[SearchResult] = []
        for card in soup.select("li.novel-card"):
            link = card.select_one("h3 a[href]")
            if link is None:
                continue
            img = card.select_one("img")
            meta = card.select_one(".meta")
            results.append(
                SearchResult(
                    title=_clean(link.get_text(" ")),
                    url=self.absolute_url(link["href"]),
                    info=_clean(meta.get_text(" ")) if meta else None,
                    cover=self.image_url(img) if img else None,
                )
            )
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title = soup.select_one(".novel-info h1")
        if title is None:
            raise ValueError(f"Novel page has no title: {self.novel_url!r}")
        self.novel_title = _clean(title.get_text(" "))

        alt = soup.select_one("p.alt")
        if alt:
            alt_text = re.sub(
                r"^Alternative titles?:\s*",
                "",
                _clean(alt.get_text(" ")),
                flags=re.IGNORECASE,
            )
            if alt_text:
                self.alternative_titles = [alt_text]

        facts: dict[str, Any] = {}
        for dt in soup.select("dl.facts dt"):
            dd = dt.find_next_sibling("dd")
            if dd is None:
                continue
            label = _clean(dt.get_text(" "))
            # Drop the Chinese name span so only the romanized name remains.
            value = " ".join(
                _clean(s)
                for s in dd.find_all(string=True, recursive=True)
                if not (s.parent and "cjk" in (s.parent.get("class") or []))
            )
            facts[label] = _clean(value)

        self.novel_author = facts.get("Author", "")
        translator = facts.get("Translator", "")
        if translator:
            self.translators = [translator]

        status_text = facts.get("Translation", "") or facts.get("Original", "")
        if not status_text:
            meta_line = soup.select_one("p.meta-line [data-status]")
            status_text = meta_line.get("data-status", "") if meta_line else ""
        self.status = (
            parse_status(str(status_text).strip().lower()) or NovelStatus.unknown
        )

        genres = [_clean(a.get_text(" ")) for a in soup.select("ul.card-genres a")]
        self.genres = [g for g in dict.fromkeys(genres) if g]
        self.tags = []
        self.novel_tags = list(self.genres)

        og = soup.find("meta", attrs={"property": "og:image"})
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])

        synopsis = soup.select_one("div.head-synopsis")
        if isinstance(synopsis, Tag):
            paragraphs = [
                f"<p>{p.decode_contents()}</p>"
                for p in synopsis.find_all("p")
                if _clean(p.get_text(" "))
            ]
            self.novel_synopsis = "".join(paragraphs)

        self._list_chapters(soup)

    def _list_chapters(self, soup: BeautifulSoup) -> None:
        chapters: list[Chapter] = []
        seen = set()
        for item in soup.select("#chapters ol.chapter-list > li"):
            link = item.find("a", href=True)
            if link is None:
                continue
            url = self.absolute_url(link["href"])
            if url in seen:
                continue
            seen.add(url)
            title_tag = link.select_one(".ch-title")
            title = _clean((title_tag or link).get_text(" "))
            chapters.append(
                Chapter(id=len(chapters) + 1, url=url, title=title, volume=1)
            )
        self.chapters = chapters
        if chapters:
            self.volumes = [Volume(id=1, title="Volume 1")]
        logger.info("Found %d chapters", len(chapters))

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("article.reader .chapter-content")
        if not isinstance(body, Tag):
            return ""
        # Site credit line ('Translated by Izzain Translation. Read the original ...').
        for mark in body.select(".src-mark"):
            mark.decompose()
        return self.cleaner.extract_contents(body)
