"""BOTI Translation (botitranslation.com): human English translations of web novels.

- Site front end is a Vite SPA behind Cloudflare. Its JS bundle names
  api.mystorywave.com as the production API base, so that host is the site's
  own backend. Requests send the Referer, `lang` and `site-domain` headers.
- Search: content/books/search (keyWord, pageNumber, pageSize); first page only.
- Catalog: the site's Rank list POST content/books/custom/MostPopularLocal, paged
  by pageNumber/pageSize. Only `type == "translation"` entries are kept.
- Novel: content/books/<id> (id taken from the /book/<id>-<slug> URL).
- Chapters: content/chapters/page (bookId, pageNumber, pageSize). Chapters whose
  paywallStatus is not "free" are skipped and counted in the log.
- Bodies: content/chapters/<id>, the `content` field (HTML paragraphs).
"""

import json
import logging
import re
from collections.abc import MutableMapping
from html import escape
from typing import Any, ClassVar, cast
from urllib.parse import urlencode

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://botitranslation.com"
_API = "https://api.mystorywave.com/story-wave-backend/api/v1"
_HEADERS = {
    "Referer": _SITE + "/",
    "lang": "en_US",
    "site-domain": "botitranslation.com",
}
_TRANSLATOR = "BOTI Translation"
_RANK_CONDITION = json.dumps({"title": "Rank", "maxSize": 5})
_CATALOG_PAGE_SIZE = 500
_SEARCH_SIZE = 50
_PAGE_SIZE = 100
_TAG_LINE = re.compile(r"^\s*\[([^\]\n]+)\]")
_BOOK_ID = re.compile(r"/book/(\d+)")
_EMPTY_PARA = re.compile(r"<p>(?:\s|<br\s*/?>)*</p>", re.IGNORECASE)


class BotiTranslationCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://botitranslation.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _api(self, path: str, body: dict[str, Any] | None = None) -> Any:
        url = f"{_API}/{path}"
        if body is None:
            data = self.get_json(url, headers=_HEADERS)
        else:
            data = self.post_json(
                url,
                data=cast("MutableMapping[str, Any]", json.dumps(body)),
                headers=_HEADERS,
            )
        if (
            not isinstance(data, dict)
            or data.get("code") != 0
            or data.get("data") is None
        ):
            msg = data.get("message") if isinstance(data, dict) else data
            raise LNException(f"API error on {path}: {msg}")
        return data["data"]

    def _catalog_page(self, number: int) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._api(
                "content/books/custom/MostPopularLocal",
                {
                    "conditionJson": _RANK_CONDITION,
                    "pageNumber": number,
                    "pageSize": _CATALOG_PAGE_SIZE,
                },
            ),
        )

    def _result(self, n: dict[str, Any]) -> SearchResult:
        book_id = n["id"]
        info = f"{n.get('genreName') or 'Novel'}, {n.get('publishedChapters') or 0} chapters"
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=f"{_SITE}/book/{book_id}",
            info=info,
            cover=self.absolute_url(n["coverImgUrl"]) if n.get("coverImgUrl") else None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        data = self._api(
            "content/books/search?"
            + urlencode({"keyWord": query, "pageNumber": 1, "pageSize": _SEARCH_SIZE})
        )
        return [
            self._result(n)
            for n in data.get("list") or []
            if n.get("type") == "translation" and n.get("title")
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        kept = 0
        page, total_pages = 1, 1
        while page <= total_pages and len(results) < limit:
            data = self._catalog_page(page)
            total_pages = data.get("totalPages") or 0
            for n in data.get("list") or []:
                if n.get("type") != "translation" or not n.get("title"):
                    continue
                kept += 1
                if kept <= offset:
                    continue
                results.append(self._result(n))
                if len(results) >= limit:
                    break
            page += 1
        return results

    def read_novel_info(self) -> None:
        match = _BOOK_ID.search(self.novel_url)
        if not match:
            raise LNException(f"Not a novel URL: {self.novel_url}")
        book_id = int(match.group(1))

        book = self._api(f"content/books/{book_id}")
        self.novel_title = (book.get("title") or "").strip()
        if book.get("coverImgUrl"):
            self.novel_cover = self.absolute_url(book["coverImgUrl"])
        tags = [book["genreName"]] if book.get("genreName") else []
        synopsis = (book.get("synopsis") or "").strip()
        tag_line = _TAG_LINE.match(synopsis)
        if tag_line:
            tags += [t.strip() for t in tag_line.group(1).split("+") if t.strip()]
            synopsis = synopsis[tag_line.end() :].strip()
        if synopsis:
            self.novel_synopsis = "".join(
                f"<p>{escape(line.strip())}</p>"
                for line in synopsis.splitlines()
                if line.strip()
            )
        self.novel_tags = list(dict.fromkeys(tags))
        pseudonym = (book.get("authorPseudonym") or "").strip()
        if pseudonym and pseudonym != _TRANSLATOR:
            self.novel_author = pseudonym
        self.translators = [_TRANSLATOR]
        self.status = NovelStatus.unknown

        locked = 0
        seen = set()
        page, total_pages = 1, 1
        while page <= total_pages:
            data = self._api(
                f"content/chapters/page?sortDirection=ASC&bookId={book_id}"
                f"&pageNumber={page}&pageSize={_PAGE_SIZE}"
            )
            total_pages = data.get("totalPages") or 0
            for c in data.get("list") or []:
                if c.get("status") != "published" or c["id"] in seen:
                    continue
                if c.get("paywallStatus") != "free":
                    locked += 1
                    continue
                seen.add(c["id"])
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        url=f"{_API}/content/chapters/{c['id']}",
                        title=(c.get("title") or "").strip(),
                    )
                )
            page += 1
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", book_id, locked)

    def download_chapter_body(self, chapter: Chapter) -> str:
        chapter_id = chapter.url.rsplit("/", 1)[-1]
        data = self._api(f"content/chapters/{chapter_id}")
        if data.get("paywallStatus") != "free":
            raise LockedChapter(f"Chapter is locked: {chapter.url}")
        body = _EMPTY_PARA.sub("", data.get("content") or "").strip()
        if not body:
            raise LNException(f"Chapter body missing: {chapter.url}")
        return body
