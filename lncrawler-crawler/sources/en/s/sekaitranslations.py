"""sekaitranslations.com: English translations of Chinese novels, free chapters only.

The site is a React app on a Convex backend (deployment elated-cardinal-622). The
public HTTP query endpoint POST https://elated-cardinal-622.convex.cloud/api/query
serves the catalogue (novels:list, novels:search, novels:getBySlug), the chapter
list with its isLocked flag (chapters:listByNovel) and the chapter body
(chapters:getByNumber).

Locked chapters (paid with Stars) are left out of the table of contents and
logged, never downloaded. getByNumber also returns the body of a locked chapter,
so only chapters listed as free are requested.
"""

import json
import logging
import re
from collections.abc import MutableMapping
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

API_URL = "https://elated-cardinal-622.convex.cloud/api/query"
PAGE_SIZE = 100
MAX_PAGES = 30  # about 3000 novels, far above the catalogue (682)

STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class SekaiTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://sekaitranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- Convex query endpoint ----------------------------------------- #

    def _query(self, path: str, args: dict[str, Any]) -> Any:
        payload = json.dumps({"path": path, "args": args, "format": "json"})
        response = self.post_json(
            API_URL,
            data=cast("MutableMapping[str, Any]", payload),
            headers={"Content-Type": "application/json"},
        )
        if not isinstance(response, dict) or response.get("status") != "success":
            raise ValueError(f"Convex {path} failed: {str(response)[:200]}")
        return response.get("value")

    # -- helpers -------------------------------------------------------- #

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}novels/{slug}"

    @staticmethod
    def _num(value: Any) -> str:
        number = float(value)
        return str(int(number)) if number.is_integer() else str(number)

    @staticmethod
    def _clean(text: Any) -> str:
        # Zero-width spaces count as whitespace here; runs collapse to one space.
        return re.sub(r"[\s\u200b]+", " ", str(text or "")).strip()

    def _html(self, html: str) -> str:
        body = self.make_soup(html or "").body
        return self.cleaner.extract_contents(body) if body else ""

    def _result(self, item: dict[str, Any]) -> SearchResult:
        info = f"{str(item.get('status') or '').title()} · {int(item.get('chapterCount') or 0)} chapters"
        return SearchResult(
            title=self._clean(item.get("title")),
            url=self._novel_url(item["slug"]),
            info=info,
            cover=item.get("coverUrl") or None,
        )

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        items = self._query("novels:search", {"query": query}) or []
        return [self._result(item) for item in items][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # novels:list is newest first, the order of the site's Latest tab.
        needed = offset + limit
        found: list[SearchResult] = []
        cursor = None
        for _ in range(MAX_PAGES):
            page = self._query(
                "novels:list",
                {"paginationOpts": {"numItems": PAGE_SIZE, "cursor": cursor}},
            )
            found += [self._result(item) for item in page.get("page", [])]
            if page.get("isDone") or len(found) >= needed:
                break
            cursor = page.get("continueCursor")
        return found[offset:needed]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = urlparse(self.novel_url).path.rstrip("/").split("/")[-1]
        novel = self._query("novels:getBySlug", {"slug": slug})
        if not novel:
            raise ValueError(f"Novel not found: {slug}")
        self._novel_id = novel["_id"]

        self.novel_title = self._clean(novel.get("title"))
        self.novel_cover = novel.get("coverUrl") or None
        self.novel_synopsis = self._html(novel.get("synopsis") or "")
        self.status = STATUS.get(novel.get("status"), NovelStatus.unknown)
        if novel.get("authorName"):
            self.novel_author = self._clean(novel["authorName"])
        if novel.get("alternativeName"):
            self.alternative_titles = [self._clean(novel["alternativeName"])]

        tags = list(novel.get("genres") or []) + list(novel.get("tags") or [])
        self.novel_tags = list(dict.fromkeys(self._clean(t) for t in tags if t))

        translator = self._query("users:getById", {"id": novel["translatorId"]}) or {}
        name = self._clean(translator.get("name") or translator.get("username"))
        if name:
            self.translators = [name]

        chapters = (
            self._query("chapters:listByNovel", {"novelId": self._novel_id}) or []
        )
        free = sorted(
            (c for c in chapters if not c.get("isLocked")),
            key=lambda c: c["chapterNumber"],
        )
        locked = len(chapters) - len(free)
        if locked:
            logger.info("%s: skipped %d locked chapters", slug, locked)

        self.chapters = [
            Chapter(
                id=i,
                url=f"{self._novel_url(slug)}/chapter/{self._num(c['chapterNumber'])}",
                title=self._title(c),
            )
            for i, c in enumerate(free, 1)
        ]

    def _title(self, chapter: dict[str, Any]) -> str:
        title = self._clean(chapter.get("title"))
        subtitle = self._clean(chapter.get("subtitle"))
        return f"{title}: {subtitle}" if subtitle else title

    def download_chapter_body(self, chapter: Chapter) -> str:
        number = float(chapter.url.rsplit("/", 1)[-1])
        doc = self._query(
            "chapters:getByNumber", {"novelId": self._novel_id, "chapterNumber": number}
        )
        if not doc or doc.get("isLocked"):
            # Listed as free but now locked: do not use the body the server returned.
            raise LockedChapter(f"Chapter {number} is locked")
        return self._html(doc.get("content") or "")
