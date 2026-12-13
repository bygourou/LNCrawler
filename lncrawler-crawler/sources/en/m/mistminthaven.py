"""MistMint Haven (mistminthaven.com). English web novels, many translated from Chinese and Korean.

- Catalog, search, browse and novel metadata: public JSON API at api.mistminthaven.com.
  It only answers requests carrying the site's Origin/Referer headers.
- Chapter list: same API, grouped by volume. Each chapter has ``isFree``; locked
  (membership / paid, not yet free) chapters are skipped and counted in the log.
- Chapter body: embedded in the chapter page's Next.js RSC payload as a
  ``<hex>:T<hexlen>,<html>`` row (length in bytes). The chapter API detail endpoint
  needs a login, so it is not used.
"""

import logging
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_payload, rsc_rows

logger = logging.getLogger(__name__)

SITE = "https://www.mistminthaven.com"
API = "https://api.mistminthaven.com/api"
HEADERS = {"Origin": SITE, "Referer": SITE + "/"}
_MAX_PAGES = 15
_PAGE = 100
_STATUS = {1: NovelStatus.ongoing, 0: NovelStatus.completed}
_STATUS_TEXT = {1: "Ongoing", 0: "Completed", -1: "Dropped"}


class MistMintHavenCrawler(Crawler):
    base_url: ClassVar[list[Any]] = [SITE + "/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _api(self, path: str) -> dict[str, Any]:
        return cast(dict[str, Any], self.get_json(f"{API}/{path}", headers=HEADERS))

    def _result(self, n: dict[str, Any]) -> SearchResult:
        genres = ", ".join(g["name"] for g in n.get("genres") or [] if g.get("name"))
        info = " · ".join(
            x for x in [_STATUS_TEXT.get(cast(int, n.get("status")), ""), genres] if x
        )
        cover = self.absolute_url(n["avatarUrl"]) if n.get("avatarUrl") else None
        return SearchResult(
            title=n["title"].strip(),
            url=f"{SITE}/novels/{n['slug']}",
            info=info or None,
            cover=cover,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        data = self._api(f"novel?keyword={quote_plus(query)}&skipPage=0&limit=50")[
            "data"
        ]
        return [self._result(n) for n in data]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        items: list[Any] = []
        for page in range(min((offset + limit) // _PAGE + 1, _MAX_PAGES)):
            data = self._api(f"novel?skipPage={page}&limit={_PAGE}&sort=popular")[
                "data"
            ]
            items += data
            if len(data) < _PAGE:
                break
        return [self._result(n) for n in items[offset : offset + limit]]

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        d = self._api(f"novel/slug/{slug}")["data"]

        self.novel_title = d["title"].strip()
        self.novel_author = (d.get("author") or "").strip()
        self.novel_cover = (
            self.absolute_url(d["avatarUrl"]) if d.get("avatarUrl") else None
        )
        self.novel_synopsis = (d.get("description") or "").strip()
        self.novel_tags = [g["name"] for g in d.get("genres") or [] if g.get("name")]
        self.alternative_titles = [d["altTitle"].strip()] if d.get("altTitle") else []
        self.status = _STATUS.get(d.get("status"), NovelStatus.unknown)
        self.is_adult = bool(d.get("isMature"))

        groups = self._api(f"novels/slug/{slug}/chapters")["data"]
        groups.sort(key=lambda g: g.get("volumeIndex") or 0)
        locked = 0
        seen = set()
        for g in groups:
            free: list[Any] = []
            for c in g.get("chapters") or []:
                if c.get("isHidden"):
                    continue
                if not c.get("isFree"):
                    locked += 1
                    continue
                url = f"{SITE}/novels/{slug}/{c['slug']}"
                if url in seen:  # the API sometimes lists one slug twice
                    continue
                seen.add(url)
                free.append((url, c))
            if not free:
                continue
            vol_id = len(self.volumes) + 1
            vol_title = (g.get("volumeTitle") or "").strip()
            self.volumes.append(Volume(id=vol_id, title=vol_title))
            for url, c in free:
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        url=url,
                        title=(c.get("title") or "").strip(),
                        volume=vol_id,
                        volume_title=vol_title,
                    )
                )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        payload = rsc_payload(self.get_response(chapter.url).text)
        html = next((v for v in rsc_rows(payload).values() if isinstance(v, str)), None)
        if html is None:
            raise LNException(f"Locked or no body: {chapter.url}")
        return self.cleaner.extract_contents(self.make_soup(html).body)
