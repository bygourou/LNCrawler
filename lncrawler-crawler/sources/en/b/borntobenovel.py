"""BornToBeNovel (borntobenovel.com). React/SSR hybrid, human English (no MTL on site).

Catalog: /library (one page, all novels). Novel page: window.chapters JSON {num: {url, is_free, date}}.
Locked chapters (is_free false, the newest tail on paywalled novels) are skipped and counted.
Chapter body: base64 text in the const contentData of /novel/<slug>/chapters/ch-N, one paragraph per line.
"""

import base64
import html
import json
import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

HOME = "https://borntobenovel.com/"
CHAPTERS_RE = re.compile(r"window\.chapters\s*=\s*")
DATA_RE = re.compile(r"const contentData = '([A-Za-z0-9+/=]+)'")
# The reader renders *text* as <em>text</em>; the raw base64 keeps the asterisks.
EM_RE = re.compile(r"\*([^*\n]+?)\*")
# Status badge text on the novel page (`<span class="status-tag status-completed">Completed`).
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hold": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
    "cancelled": NovelStatus.cancelled,
}
logger = logging.getLogger(__name__)


class BornToBeNovelCrawler(Crawler):
    base_url: ClassVar[list[Any]] = [HOME]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _catalog(self) -> list[Any]:
        soup = self.get_soup(HOME + "library")
        out, seen = [], set()
        for a in soup.select('a[href^="/novel/"]'):
            m = re.fullmatch(r"/novel/([a-z0-9-]+)/?", str(a["href"]).split("?")[0])
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            name = a.select_one(".novel-title") or a
            title = " ".join(name.get_text(" ", strip=True).split()) or m.group(
                1
            ).replace("-", " ")
            out.append(SearchResult(title=title, url=f"{HOME}novel/{m.group(1)}/"))
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [
            r for r in self._catalog() if q in r.title.lower() or q in r.url.lower()
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        h1 = soup.select_one("h1")
        # h1 reads "<English> more / <romanized> / <hangul>"; keep the English title only.
        raw = " ".join(h1.get_text(" ", strip=True).split()) if h1 else ""
        self.novel_title = re.split(r"\s+more\s+/", raw)[0].strip() or self.novel_url
        self.novel_author = ""  # the page names no author
        desc = soup.select_one('meta[name="description"]')
        self.novel_synopsis = str(desc.get("content", "") if desc else "" or "")
        cover = soup.select_one('meta[property="og:image"]')
        self.novel_cover = str(cover.get("content") if cover else None or "")
        badge = soup.select_one(".status-tag")
        label = (
            " ".join(badge.get_text(" ", strip=True).split()).lower() if badge else ""
        )
        self.status = _STATUS.get(label, NovelStatus.unknown)

        text = self.get_response(self.novel_url).text
        m = CHAPTERS_RE.search(text)
        data, _ = json.JSONDecoder().raw_decode(text, m.end()) if m else ({}, 0)
        free, locked = [], 0
        for num in sorted(data, key=lambda k: int(k)):
            info = data[num]
            if info.get("is_free"):
                free.append((int(num), info["url"]))
            else:
                locked += 1
        self.chapters = [
            Chapter(id=i, url=HOME.rstrip("/") + url, title="", volume=1)
            for i, (n, url) in enumerate(free, 1)
        ]
        self.volumes = [Volume(id=1)]
        self.locked_skipped = locked  # locked chapters are not in the list
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        text = self.get_response(chapter.url).text
        m = DATA_RE.search(text)
        if not m:
            return ""
        body = base64.b64decode(m.group(1)).decode("utf-8", "replace")
        paras = [line.strip() for line in body.splitlines() if line.strip()]
        return "".join(
            f"<p>{EM_RE.sub(r'<em>\1</em>', html.escape(p))}</p>" for p in paras
        )
