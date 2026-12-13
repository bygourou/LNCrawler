import json
import logging
import re
from typing import Any, ClassVar, cast

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

SITE = "https://bookriver.ru"
API = "https://api.bookriver.ru/api/v1"
GRAPHQL = "https://api.bookriver.ru/graphql"
HEADERS = {"Referer": SITE + "/", "Origin": SITE}

PAGE_SIZE = 100  # largest page the API serves (perPage=100 checked live)
SEARCH_PAGE_CAP = 1  # one page of 100 hits covers the core's 50-result limit

CHAPTERS_QUERY = (
    "query($id:Int!,$ct:ChapterContentTypeEnum){ chapters(bookId:$id, "
    "contentType:$ct){ id name number free protected } }"
)
CHAPTER_QUERY = "query($id:Int!){ chapter(chapterId:$id){ id free protected content } }"

STATUS = {"complete": NovelStatus.completed, "writing": NovelStatus.ongoing}
# Empty spacer paragraphs such as <p><span></span><br></p>.
EMPTY_P_RE = re.compile(
    r"<p>(?:\s|&nbsp;|<br\s*/?>|<span[^>]*>|</span>)*</p>", re.IGNORECASE
)


class BookriverCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://bookriver.ru/",
        "https://api.bookriver.ru/",
    ]
    language = "ru"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _cover(self, images: Any) -> str | None:
        if isinstance(images, list):
            for img in images:
                if isinstance(img, dict) and img.get("url"):
                    return cast(str | None, img["url"])
        return None

    def _info(self, book: dict[str, Any]) -> str:
        parts = ["free" if book.get("free") else "paid"]
        status = {"complete": "completed", "writing": "ongoing"}.get(
            book.get("statusComplete") or "", ""
        )
        if status:
            parts.append(status)
        if book.get("symbols"):
            parts.append(f"{book['symbols']} chars")
        return ", ".join(parts)

    def _to_result(self, book: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=book.get("name") or "",
            url=f"{SITE}/book/{book['slug']}",
            info=self._info(book),
            cover=self._cover(book.get("coverImages")),
        )

    def _books_page(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self.get_json(f"{API}{path}", params=params, headers=HEADERS),
        )

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        payload = {"query": query, "variables": variables}
        data = self.post_response(GRAPHQL, json=payload, headers=HEADERS).json()
        if data.get("errors"):
            raise LNException(
                f"bookriver GraphQL error: {data['errors'][0].get('message')}"
            )
        return data.get("data") or {}

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        results: list[SearchResult] = []
        for page in range(1, SEARCH_PAGE_CAP + 1):
            data = self._books_page(
                "/search/books",
                {"keyword": query, "page": page, "perPage": PAGE_SIZE},
            )
            books = data.get("data") or []
            results.extend(self._to_result(b) for b in books)
            if not books or len(results) >= (data.get("total") or 0):
                break
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # Free section: fully free books, most popular first. Only the pages that
        # offset + limit reach are fetched, and paging stops at the section's total.
        if limit <= 0:
            return []
        first_page = offset // PAGE_SIZE + 1
        last_page = (offset + limit - 1) // PAGE_SIZE + 1
        collected: list[dict[str, Any]] = []
        for page in range(first_page, last_page + 1):
            data = self._books_page(
                "/books",
                {
                    "free": "true",
                    "sortingType": "bestseller",
                    "page": page,
                    "perPage": PAGE_SIZE,
                },
            )
            books = data.get("data") or []
            collected.extend(books)
            total = data.get("total") or 0
            if not books or (total and page * PAGE_SIZE >= total):
                break
        start = offset - (first_page - 1) * PAGE_SIZE
        return [self._to_result(b) for b in collected[start : start + limit]]

    # -- novel info ---------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = self.novel_url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        soup = self.get_soup(f"{SITE}/book/{slug}")
        tag = soup.select_one("script#__NEXT_DATA__")
        if tag is None:
            raise LNException("bookriver: __NEXT_DATA__ missing on the novel page")
        page = json.loads(tag.get_text())["props"]["pageProps"]["state"]["book"][
            "bookPage"
        ]

        self.novel_title = page.get("name") or ""
        self.novel_author = (page.get("author") or {}).get("name") or ""
        self.novel_cover = self._cover(page.get("coverImages"))
        self.novel_synopsis = page.get("annotation") or ""
        self.novel_tags = [g["name"] for g in page.get("genres") or [] if g.get("name")]
        self.novel_tags += [t["name"] for t in page.get("tags") or [] if t.get("name")]
        self.is_adult = page.get("age") == "18+"
        self.status = STATUS.get(page.get("statusComplete") or "", NovelStatus.unknown)

        book_id = page["id"]
        data = self._graphql(CHAPTERS_QUERY, {"id": book_id, "ct": "text"})
        chapters = data.get("chapters") or []
        chapters.sort(key=lambda c: c.get("number") or 0)

        free = [c for c in chapters if c.get("free") and not c.get("protected")]
        skipped = len(chapters) - len(free)
        logger.info(
            "bookriver: %d free chapters kept, %d paid/locked chapters skipped of %d",
            len(free),
            skipped,
            len(chapters),
        )
        if not free:
            raise LNException(
                f"bookriver: no free chapters in '{self.novel_title}' "
                f"({len(chapters)} total, all paid or locked)"
            )

        for i, c in enumerate(free, 1):
            self.chapters.append(
                Chapter(
                    id=i,
                    title=c.get("name") or "",
                    url=f"{SITE}/reader/{slug}/{c['id']}",
                    chapter_id=c["id"],
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        data = self._graphql(CHAPTER_QUERY, {"id": chapter.chapter_id})
        content = (data.get("chapter") or {}).get("content") or ""
        if not content.strip():
            raise LNException(f"bookriver: empty body for chapter {chapter.chapter_id}")
        soup = self.make_soup(EMPTY_P_RE.sub("", content))
        body = self.cleaner.extract_contents(soup.body or soup)
        if not body.strip():
            raise LNException(
                f"bookriver: no text left after cleaning chapter {chapter.chapter_id}"
            )
        return body
