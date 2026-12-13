"""Curspe (curspe.com) - WordPress, JormunTL theme, CPT ``webnovel`` and ``chapter``.

- Catalog: ``wp-sitemap-posts-webnovel-1.xml`` lists every novel URL (about 70). Titles
  come from the slug in browse, and from the page in read_novel_info.
- Search: ``/novels/?s=<query>`` (article cards).
- Novel page ``/novels/<slug>/``: ``h1.wn-title``, ``p.wn-alt-title``, ``.wn-synopsis``,
  ``.wn-meta-row`` (Author, Origin, Status), ``a.wn-genre``, cover in ``.wn-cover img``.
- Chapter list ``#wn-chapter-list a.wn-chapter-item``: ``data-locked="1"`` rows are
  paywalled and skipped (counted in the log).
- Body: ``div.chapter-content`` of the chapter page.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_NOVEL_RE = re.compile(r"https://curspe\.com/novels/[^/\"]+/")
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "translating": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class CurspeCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://curspe.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self.cleaner.bad_css.update(
            {'[class*="ai-viewport"]', '[class*="ai-insert"]', 'a[href*="/jbm/"]'}
        )

    def _slugs(self) -> list[Any]:
        """Every novel URL from the webnovel sitemap (sorted, de-duplicated)."""
        xml = self.get_response(f"{self.home_url}wp-sitemap-posts-webnovel-1.xml").text
        urls = re.findall(r"https://curspe\.com/novels/[^<\s]+/", xml)
        return sorted(set(urls))

    def search_novel(self, query: str) -> list[Any]:
        soup = self.get_soup(f"{self.home_url}novels/?s={query}")
        out, seen = [], set()
        for a in soup.select("article h3 a[href]"):
            url = str(a["href"])
            if not _NOVEL_RE.fullmatch(url) or url in seen:
                continue
            seen.add(url)
            out.append(SearchResult(title=unescape(a.get_text(strip=True)), url=url))
        return out[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[Any]:
        urls = self._slugs()[offset : offset + limit]
        return [
            SearchResult(
                title=u.rstrip("/").split("/")[-1].replace("-", " ").title(), url=u
            )
            for u in urls
        ]

    # -- novel --------------------------------------------------------- #

    def _meta(self, soup: BeautifulSoup, label: str) -> str:
        for row in soup.select(".wn-meta-row"):
            lab = row.select_one(".wn-meta-label")
            if lab and lab.get_text(strip=True) == label:
                val = row.select_one(".wn-meta-value")
                return val.get_text(" ", strip=True) if val else ""
        return ""

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title = soup.select_one("h1.wn-title")
        if not title:
            raise LNException(f"No novel title on {self.novel_url}")
        self.novel_title = title.get_text(strip=True)

        alt = soup.select_one(".wn-alt-title")
        self.alternative_titles = [alt.get_text(strip=True)] if alt else []
        self.novel_author = self._meta(soup, "Author")
        self.novel_tags = [a.get_text(strip=True) for a in soup.select("a.wn-genre")]
        pill = soup.select_one(".wn-status-pill")
        self.status = (
            _STATUS.get(pill.get_text(strip=True).lower(), NovelStatus.unknown)
            if pill
            else NovelStatus.unknown
        )
        syn = soup.select_one(".wn-synopsis")
        for hidden in syn.select('a[href*="/jbm/"]') if syn else []:  # hidden SEO links
            hidden.decompose()
        self.novel_synopsis = syn.get_text("\n", strip=True) if syn else ""
        img = soup.select_one(".wn-cover img")
        self.novel_cover = (
            self.absolute_url(img["src"]) if img and img.get("src") else None
        )

        self.volumes = [Volume(id=1)]
        locked, seen = 0, set()
        for item in soup.select("#wn-chapter-list a.wn-chapter-item"):
            url = str(item.get("href") or "")
            if item.get("data-locked") == "1":
                locked += 1
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            h = item.select_one("h4.wn-chapter-title")
            name = (
                h.get_text(strip=True) if h else str(item.get("data-title") or "")
            ) or f"Chapter {len(seen)}"
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=name, url=url, volume=1)
            )
        if not self.chapters and not locked:
            raise LNException(f"No chapter list on {self.novel_url}")
        logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one("div.chapter-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        text = self.cleaner.extract_contents(body)

        # Drop the leading paragraph that repeats the chapter title (the downloader adds its own).
        def key(s: str) -> str | None:
            km = re.match(r"\s*(chapter\s+\d+|prologue|epilogue)", s, re.IGNORECASE)
            return km.group(0) if km else None

        m = re.match(r"<p>(.*?)</p>", text)
        first_key = key(m.group(1)) if m else None
        if (
            m
            and len(m.group(1)) < 150
            and first_key
            and first_key.lower() == (key(chapter.title) or "").lower()
        ):
            text = text[m.end() :]
        return text
