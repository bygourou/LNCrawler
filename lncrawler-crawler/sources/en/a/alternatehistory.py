import logging
import re
from typing import Any, cast
from urllib.parse import quote

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, SearchResult

logger = logging.getLogger(__name__)


class XenForoMixinAH(Crawler):
    """Shared XenForo reader/threadmark logic for forum-based web serials."""

    base_path = ""

    _thread_re = re.compile(r"/threads/([^/?#]+?)(?:\.(\d+))?(?:/|$)")
    _post_re = re.compile(r"/posts/(\d+)")

    def _forum_base(self) -> str:
        base = self.base_url
        if isinstance(base, (list, tuple)):
            base = base[0]
        return str(base).rstrip("/")

    def _thread_base(self, url: str) -> str:
        match = self._thread_re.search(url)
        if not match:
            return self.novel_url.rstrip("/") + "/"
        slug = match.group(1)
        if match.group(2):
            slug += "." + match.group(2)
        return f"{self._forum_base()}/threads/{slug}/"

    def _max_page(self, soup: BeautifulSoup) -> int:
        pages: list[Any] = []
        for node in soup.select(".pageNav-page"):
            text = node.get_text(strip=True)
            if text.isdigit():
                pages.append(int(text))
        return max(pages) if pages else 1

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(
            f"{self._forum_base()}/search/search?keywords={quote(query)}"
        )
        results: list[SearchResult] = []
        seen = set()
        for row in soup.select(".contentRow"):
            a = row.select_one(".contentRow-title a[href*='/threads/']")
            if not a:
                continue
            url = self._thread_base(self.absolute_url(a["href"]))
            if url in seen:
                continue
            seen.add(url)
            results.append(
                SearchResult(title=a.get_text(strip=True), url=url, info="Forum thread")
            )
        return results[:10]

    def read_novel_info(self) -> None:
        base = self._thread_base(self.novel_url)
        self.novel_url = base
        soup = self.get_soup(base)

        title = soup.select_one(".p-title-value")
        if title:
            self.novel_title = title.get_text(" ", strip=True)

        cover = soup.select_one('meta[property="og:image"]')
        if cover:
            self.novel_cover = str(cover.get("content") or "")

        first = soup.select_one("article.message")
        if first:
            self.novel_author = str(first.get("data-author", "") or "")

        self._parse_threadmarks(base)
        if not self.chapters:
            self._parse_reader(base)

        # The opening post is the story itself when it is chapter 1; only a
        # separate opening post can serve as the synopsis.
        op_id = (first.get("data-content") or "")[len("post-") :] if first else ""
        opens_story = bool(op_id) and any(
            c["url"].rstrip("/").endswith(f"/posts/{op_id}") for c in self.chapters
        )
        body = first.select_one(".message-content .bbWrapper") if first else None
        if body and not opens_story:
            self.novel_synopsis = self.cleaner.extract_contents(body)[:4000]

    def _parse_threadmarks(self, base: Any) -> None:
        page = 1
        seen = set()
        while True:
            url = f"{base}threadmarks"
            if page > 1:
                url += f"?page={page}"
            try:
                soup = self.get_soup(url)
            except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                break
            found = False
            for a in soup.select("a[href*='#post-']"):
                href = a["href"]
                post = self._post_re.search(str(href))
                if not post:
                    continue
                found = True
                post_id = post.group(1)
                if post_id in seen:
                    continue
                seen.add(post_id)
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=a.get_text(strip=True) or ("Post " + post_id),
                        url=f"{self._forum_base()}/posts/{post_id}/",
                    )
                )
            if not found or page >= self._max_page(soup):
                break
            page += 1

    def _parse_reader(self, base: Any) -> None:
        page = 1
        seen = set()
        while True:
            url = f"{base}reader/"
            if page > 1:
                url += f"?page={page}"
            try:
                soup = self.get_soup(url)
            except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                self._parse_posts(base)
                return
            arts = soup.select("article.message[data-content^='post-']")
            if not arts:
                break
            for art in arts:
                post_id = str(art["data-content"]).split("-", 1)[1]
                if post_id in seen:
                    continue
                seen.add(post_id)
                label = art.select_one(".threadmarkLabel")
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=(label.get_text(strip=True) if label else "")
                        or ("Post " + post_id),
                        url=f"{self._forum_base()}/posts/{post_id}/",
                    )
                )
            if page >= self._max_page(soup):
                break
            page += 1

    def _parse_posts(self, base: Any) -> None:
        """Fall back to every post on the thread when no threadmark page exists."""
        page = 1
        seen = set()
        while True:
            url = base
            if page > 1:
                url += f"page-{page}"
            try:
                soup = self.get_soup(url)
            except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                break
            arts = soup.select("article.message[data-content^='post-']")
            if not arts:
                break
            for art in arts:
                post_id = str(art["data-content"]).split("-", 1)[1]
                if post_id in seen:
                    continue
                seen.add(post_id)
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title="Post " + post_id,
                        url=f"{self._forum_base()}/posts/{post_id}/",
                    )
                )
            if page >= self._max_page(soup):
                break
            page += 1

    def download_chapter_body(self, chapter: Chapter) -> str:
        post = cast("re.Match[str]", self._post_re.search(chapter["url"]))
        post_id = post.group(1)
        soup = self.get_soup(chapter["url"])
        node = soup.select_one(f"article.message[data-content='post-{post_id}']")
        if node is None:
            node = soup.select_one(f"#post-{post_id}")
        contents = node.select_one(".message-content .bbWrapper") if node else None
        self.cleaner.clean_contents(contents)
        return str(contents)


class AlternateHistoryCrawler(XenForoMixinAH, Crawler):
    base_url = "https://www.alternatehistory.com/forum/"
    language = "en"
    base_path = "/forum"
