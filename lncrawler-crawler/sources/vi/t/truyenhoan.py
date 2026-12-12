import logging
import re
from typing import Any, ClassVar

from bs4 import Comment, Tag
from bs4.element import NavigableString

from lncrawl.core import body_migrations
from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

# Site-name credit appended to the end of some chapter bodies,
# e.g. "...truyen full, truyenfull, truyenfullvn, truyenfulllive" or "truyenfull,truyenfull.com".
WATERMARK_RE = re.compile(
    r"\s*(?:truyen\s?full(?:vn|live|\.com)?[\s,.]*)+\s*$", re.IGNORECASE
)


class TruyenHoanCrawler(Crawler):
    base_url = "https://truyenhoan.com/"
    has_mtl = False
    version = 2
    body_migrations: ClassVar[dict[Any, Any]] = {2: "_migrate_v2"}

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup("https://truyenhoan.com/tim-kiem", params={"q": query})
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            if not re.match(
                r"^https://truyenhoan\.com/[a-z0-9-]+\.\d+/$", str(href or "")
            ):
                continue
            title = a.get_text(" ", strip=True)
            if not title or href in seen:
                continue
            seen.add(href)
            row = a.find_parent(class_="row")
            cover = row.select_one("[data-desk-image]") if row else None
            results.append(
                str(
                    SearchResult(
                        title=title,
                        url=href,
                        cover=self.absolute_url(cover and cover["data-desk-image"]),
                    )
                    or ""
                )
            )
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        page = 1
        while len(results) < offset + limit:
            url = "https://truyenhoan.com/truyen-hot/"
            if page > 1:
                url = f"https://truyenhoan.com/truyen-hot/trang-{page}/"
            soup = self.get_soup(url)
            items = soup.select(".list-truyen .row")
            if not items:
                break
            for item in items:
                a = item.select_one("h3.truyen-title a")
                if not a:
                    continue
                results.append(
                    SearchResult(
                        title=a.get_text(strip=True),
                        url=self.absolute_url(a["href"]),
                    )
                )
            page += 1
            if page > 40:
                break
        return results[offset : offset + limit]

    def read_novel_info(self) -> None:
        match = re.search(
            r"^(https://truyenhoan\.com/[a-z0-9-]+\.\d+)/?", self.novel_url
        )
        assert match, "No TruyenHoan novel id in url"  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        base = match.group(1) + "/"
        self.novel_url = base

        soup = self.get_soup(base)

        title = soup.select_one("h1") or soup.select_one(".title")
        if title:
            self.novel_title = title.get_text(strip=True)

        author = soup.select_one(".info a")
        if author:
            self.novel_author = author.get_text(strip=True)

        self.genres = [
            a.get_text(strip=True)
            for a in soup.select('.info a[itemprop="genre"]')
            if a.get_text(strip=True)
        ]
        self.tags = [
            a.get_text(strip=True)
            for a in soup.select('.info a[href*="/tag/"]')
            if a.get_text(strip=True)
        ]
        logger.info("Novel tags: %s", self.genres + self.tags)

        status_label = soup.find("h3", string=re.compile(r"Trạng thái"))
        status_value = status_label.find_next_sibling() if status_label else None
        if status_value:
            self.status = self._parse_status(status_value.get_text(" ", strip=True))

        # ".desc" also holds the "latest chapters" box; the blurb is ".desc-text".
        synopsis = soup.select_one(".desc-text")
        if synopsis:
            self.novel_synopsis = self.cleaner.extract_contents(synopsis)

        for img in soup.select("img[src*='/medias/covers/']"):
            url = self.image_url(img)
            if url:
                self.novel_cover = url
                break

        pages = [int(x) for x in re.findall(r"/trang-(\d+)/", str(soup))]
        last_page = max(pages) if pages else 1

        self.volumes.append(Volume(id=1, title="Volume 1"))
        seen = set()
        for page in range(1, last_page + 1):
            page_soup = soup if page == 1 else self.get_soup(f"{base}trang-{page}/")
            # Scope to the main list: the novel page also shows a "latest chapters" box first.
            for a in page_soup.select("ul.list-chapter a[href*='/chuong-']"):
                href = a.get("href", "")
                if not re.match(
                    r"^https://truyenhoan\.com/[a-z0-9-]+/chuong-\d+\.html$",
                    str(href or ""),
                ):
                    continue
                if href in seen:
                    continue
                seen.add(href)
                self.chapters.append(
                    str(
                        Chapter(
                            id=len(self.chapters) + 1,
                            volume=1,
                            title=a.get_text(" ", strip=True),
                            url=href,
                        )
                        or ""
                    )
                )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter["url"])
        body = soup.select_one(".chapter-c") or soup.select_one("#chapter-content")
        if isinstance(body, Tag):
            for text in body.find_all(string=True):
                if isinstance(text, Comment) or text.find_parent(["script", "style"]):
                    continue
                cleaned = WATERMARK_RE.sub("", text)
                if cleaned == text:
                    continue
                if cleaned.strip():
                    text.replace_with(NavigableString(cleaned))
                else:
                    text.extract()
            return self.cleaner.extract_contents(body)
        return ""

    def _migrate_v2(self, body: str, chapter: Chapter) -> Any:
        return body_migrations.sub_text(body, WATERMARK_RE, "")

    @staticmethod
    def _parse_status(label: str) -> Any:
        low = (label or "").lower()
        if "full" in low or "hoàn" in low:
            return NovelStatus.completed
        if "tạm" in low:
            return NovelStatus.hiatus
        if "đang" in low or "còn tiếp" in low:
            return NovelStatus.ongoing
        return NovelStatus.unknown
