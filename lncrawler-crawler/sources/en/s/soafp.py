"""Shades of Adventure Fan Pages / SOAFP (soafp.com) - WordPress, custom post type.

Catalog = the REST ``novel`` post type (every published novel, paged). Novels
are not WP categories and chapters are ``chapter`` posts with no taxonomy link
to their novel, so the chapter list is read from the novel page: grouped in
volume ``<details>`` blocks, with unpublished (``li.scheduled``) entries skipped.
"""

import logging
import re
from functools import cached_property
from html import unescape
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_MAX_PAGES = 20
_CREDIT_RE = re.compile(
    r"^(?:translated and edited by|translated by|translator)\s*:\s*(.+?)\.?$",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
}


class SOAFPCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://soafp.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    @property
    def api(self) -> str:
        return f"{self.home_url}wp-json/wp/v2/"

    @cached_property
    def _novels(self) -> list[dict[str, Any]]:
        # REST listing, fetched once per run.
        out: list[dict[str, Any]] = []
        seen = set()
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}novel?per_page=100&page={page}&orderby=date&order=desc"
                "&_fields=id,slug,link,title"
            )
            if not isinstance(data, list) or not data:
                break
            for n in data:
                if n.get("slug") and n["slug"] not in seen:
                    seen.add(n["slug"])
                    out.append(n)
            if len(data) < 100:
                break
        return out

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(n.get("title", {}).get("rendered", "")).strip(),
            url=n.get("link") or f"{self.home_url}novel/{n['slug']}/",
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower().strip()
        rows = [self._result(n) for n in self._novels]
        return [r for r in rows if q in r.title.lower()][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._novels][offset : offset + limit]

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        soup = self.get_soup(self.novel_url)

        title = soup.select_one("h1")
        self.novel_title = (
            title.get_text(" ", strip=True) if title else slug.replace("-", " ").title()
        )

        # Cover: the novel's featured image (REST media). The og:image is the site's generic share card.
        article = soup.select_one("article.novel")
        post_id = None
        for cls in (article.get("class") or []) if article is not None else []:
            if cls.startswith("post-") and cls[5:].isdigit():
                post_id = cls[5:]
        if post_id:
            meta = self.get_json(f"{self.api}novel/{post_id}?_fields=featured_media")
            media_id = (meta or {}).get("featured_media")
            if media_id:
                media = self.get_json(f"{self.api}media/{media_id}?_fields=source_url")
                self.novel_cover = (media or {}).get("source_url") or None

        self.novel_tags = [
            a.get_text(" ", strip=True)
            for a in soup.select(
                "#novel-genres-list a.genre-item, #novel-tags-list a.tag-item"
            )
        ]

        synopsis = soup.select_one(".entry-synopsis")
        if synopsis is not None:
            for junk in synopsis.select("script, style, .code-block, h1"):
                junk.decompose()
            self.novel_synopsis = synopsis.get_text("\n", strip=True)

        badge = soup.select_one("#novel-status-display .status-badge")
        if badge is not None:
            self.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown
            )

        self.volumes = []
        volume_no = 0
        skipped = 0
        for details in soup.select("details"):
            label = str(details.select_one("summary.volume-header"))
            if label is None:
                continue
            volume_no += 1
            self.volumes.append(
                Volume(id=volume_no, title=(label.get("data-volume-id") or "").strip())
            )
            skipped += len(details.select("ul.chapter-list li.scheduled"))
            for a in details.select("ul.chapter-list li:not(.scheduled) a[href]"):
                href = a["href"]
                name = a.select_one("span:not(.release-date)")
                self.chapters.append(
                    str(
                        Chapter(
                            id=len(self.chapters) + 1,
                            volume=volume_no,
                            title=(
                                name.get_text(" ", strip=True)
                                if name
                                else a.get_text(" ", strip=True)
                            ),
                            url=href,
                        )
                    )
                )
        if not self.volumes:
            self.volumes = [Volume(id=1)]
        if not self.chapters:
            logger.info("No chapters found on %s", self.novel_url)
        if skipped:
            logger.info(
                "Skipped %d unpublished (locked) chapters on %s",
                skipped,
                self.novel_url,
            )

        # Translator credit lines on the first chapter become the translators metadata.
        names: list[str] = []
        if self.chapters:
            first = self.get_soup(self.chapters[0].url)
            for p in first.select(".entry-content.chapter-content p"):
                m = _CREDIT_RE.match(p.get_text(" ", strip=True))
                if m and m.group(1).strip() not in names:
                    names.append(m.group(1).strip())
        self.translators = names

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(".entry-content.chapter-content")
        if body is None:
            raise LockedChapter(f"No chapter body (locked or removed): {chapter.url}")
        for junk in body.select("script, style, .code-block, ins, iframe"):
            junk.decompose()
        # The credit line is kept as novel metadata (translators), so it is not repeated in the body.
        for p in body.find_all("p"):
            if _CREDIT_RE.match(p.get_text(" ", strip=True)):
                p.decompose()
        return self.cleaner.extract_contents(body)
