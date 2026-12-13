"""Indra Translations (indratranslations.com): WordPress theme with a per-novel paywall.

- Catalog: /series/ and /series/page/N/ (``series-card`` tiles with an onclick link).
  Paging stops at the first page that adds no new novel.
- Novel: /<slug>/. The chapter list is the ``var TD_Story_Chapters`` JSON array
  (``link``, ``title``, ``vip``). ``vip`` "0" is free, "1" is locked (coins); locked
  chapters are skipped and counted in the log.
- Body: the chapter page's ``p.td-text-para`` paragraphs, ordered by ``data-order``
  (the theme shuffles them in the DOM). Translator noise paragraphs are dropped.
"""

import json
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_SITE = "https://indratranslations.com"
_MAX_CATALOG_PAGES = 20
_CARD = re.compile(r'series-card[^"]*" onclick="location\.href=\'([^\']+)\'')
_CHAPTERS = re.compile(r"var TD_Story_Chapters = (\[.*?\]);\s*\n", re.DOTALL)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _is_free(chapter: dict[str, Any]) -> bool:
    return str(chapter.get("vip", "1")) == "0"


class IndraTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://indratranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- catalog -----------------------------------------------------

    def _catalog(self, limit: int = 0) -> list[str]:
        urls: list[str] = []
        seen = set()
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            url = f"{_SITE}/series/" if page == 1 else f"{_SITE}/series/page/{page}/"
            text = self.get_response(url).text
            fresh = [u for u in _CARD.findall(text) if u not in seen]
            if not fresh:
                break
            for u in fresh:
                seen.add(u)
                urls.append(u)
            if limit and len(urls) >= limit:
                break
        return urls

    def _result(self, url: str) -> SearchResult:
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        return SearchResult(
            title=slug.replace("-", " ").title(),
            url=url,
            info=None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            u
            for u in self._catalog()
            if q in u.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
        ]
        return [self._result(u) for u in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            self._result(u)
            for u in self._catalog(limit=offset + limit)[offset : offset + limit]
        ]

    # ---- novel page --------------------------------------------------

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        h1 = soup.select_one("h1.story-main-title")
        if h1 is None:
            raise LNException(f"Novel title not found: {self.novel_url}")
        self.novel_title = h1.get_text(" ", strip=True)

        og = soup.find("meta", property="og:image")
        self.novel_cover = str(
            og["content"] if og and og.get("content") else None or ""
        )
        og = soup.find("meta", property="og:description")
        if og and og.get("content"):
            self.novel_synopsis = str(og["content"]).strip()
        block = soup.select_one(".synopsis-wrapper")
        if block is not None:
            paras = [p.get_text(" ", strip=True) for p in block.find_all("p")]
            paras = [p for p in paras if p]
            if paras:
                self.novel_synopsis = "\n".join(paras)

        # The site does not show the original author; translators are the site team.
        self.novel_author = ""
        self.novel_tags = []
        for label in soup.find_all("span", class_="td-hero-subtext"):
            text = label.get_text(" ", strip=True).rstrip(":").strip().lower()
            container = label.find_parent("div", class_="d-flex")
            if container is None or text != "genres":
                continue
            self.novel_tags = [
                a.get_text(" ", strip=True)
                for a in container.find_all("a")
                if a.get_text(strip=True)
            ]
        status_link = soup.find("a", href=re.compile(r"/(ongoing|completed|hiatus)/?$"))
        if status_link is not None:
            word = str(status_link["href"]).rstrip("/").rsplit("/", 1)[-1]
            self.status = _STATUS.get(word, NovelStatus.unknown)

        m = _CHAPTERS.search(str(soup))
        if not m:
            raise LNException("Chapter list (TD_Story_Chapters) not found")
        rows = json.loads(m.group(1))
        self.volumes = [Volume(id=1)]
        locked = 0
        for row in rows:
            if not _is_free(row):
                locked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=row["link"],
                    title=(row.get("title") or "").strip(),
                    volume=1,
                )
            )
        logger.info(
            "%s: %d free chapters, skipped %d locked",
            self.novel_url,
            len(self.chapters),
            locked,
        )

    # ---- body --------------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        # Hidden watermark spans (credit lines) are removed inline, before the text is read.
        for junk in soup.select(
            "span.td-hidden-watermark, span.td-s-noise, p.td-s-para-noise"
        ):
            junk.decompose()
        paras = soup.select("p.td-text-para")
        paras.sort(key=lambda p: float(str(p.get("data-order") or 0)))
        out: list[Any] = []
        for p in paras:
            text = p.get_text(" ", strip=True)
            if text:
                out.append(f"<p>{text}</p>")
        return "".join(out)
