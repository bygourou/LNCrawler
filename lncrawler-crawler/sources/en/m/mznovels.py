"""mznovels.com — Django site; novels at /novel/<id>/, chapters at /novel/<id>/chapter/<n>/.

Chapter bodies are only served to logged-in readers: guests get a
"You need to be logged in" popup and no text. A free account is enough.

Chapter list: ``ul.chapter-list`` on the novel page, 18 per page via ``?page=N``.
The ``<n>`` in the chapter URL is the site's internal order, so chapters are
sorted by it. Body text is plain text, one blank line between paragraphs.

Browse uses ``/advanced-search/?page=N`` (21 novels per page); search uses
``/search/?q=``.

Login: ``/accounts/login/`` (CSRF form, field ``login`` takes the username or
email). Credentials come from ``LNCRAWL_MZNOVELS_USERNAME`` /
``LNCRAWL_MZNOVELS_PASSWORD``.
"""

import json
import logging
import re
from typing import Any, ClassVar
from urllib.parse import quote

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

# Safety cap only: paging stops at the first page that adds no chapter (longest novel: 26 pages).
CHAPTER_PAGE_CAP = 200
BROWSE_PAGE_CAP = 20
SEARCH_PAGE_CAP = 5
_LOGIN_POPUP = "You need to be logged in"
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class MZNovelsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://mznovels.com/"]
    language = "en"
    login_required = True

    def initialize(self) -> None:
        # One worker: parallel body requests on one login session came back as guest pages.
        self.init_executor(workers=1, ratelimit=1)

    # -- auth ---------------------------------------------------------- #

    def login(self, email: str, password: str) -> None:
        if not email or not password:
            raise LNException("Missing mznovels credentials")
        # Keep the trailing slash: the slashless POST gets a 301 and the login is lost.
        url = f"{self.home_url}accounts/login/"
        soup = self.get_soup(url)
        token = soup.select_one('input[name="csrfmiddlewaretoken"]')
        if not isinstance(token, Tag) or not token.get("value"):
            raise LNException("mznovels login form has no CSRF token")
        r = self.post_response(
            url,
            data={
                "csrfmiddlewaretoken": token["value"],
                "login": email,
                "password": password,
                "remember": "on",
            },
            headers={"Referer": url},
        )
        if "/accounts/login" in r.url:
            raise LNException("mznovels login failed: credentials rejected")
        logger.info("Logged in to mznovels")

    # -- listings ------------------------------------------------------ #

    def _cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        results: list[SearchResult] = []
        for a in soup.select("a.search-result-title-link"):
            href = a.get("href")
            title = " ".join(a.get_text(" ").split())
            if isinstance(href, str) and title:
                results.append(SearchResult(title=title, url=self.absolute_url(href)))
        return results

    def _paged(
        self, path: str, cap: int, offset: int, limit: int
    ) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        for page in range(1, cap + 1):
            url = self.absolute_url(
                f"{path}&page={page}" if "?" in path else f"{path}?page={page}"
            )
            # Each card is listed twice on a page (desktop and mobile block), so dedupe as we go.
            fresh: list[Any] = []
            for c in self._cards(self.get_soup(url)):
                if c.url not in seen:
                    seen.add(c.url)
                    fresh.append(c)
            if not fresh:
                break
            results.extend(fresh)
            if len(results) >= offset + limit:
                break
        return results[offset : offset + limit]

    def search_novel(self, query: str) -> list[SearchResult]:
        return self._paged(f"/search/?q={quote(query)}", SEARCH_PAGE_CAP, 0, 50)

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._paged("/advanced-search/", BROWSE_PAGE_CAP, offset, limit)

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title = soup.select_one("h1.novel-title")
        self.novel_title = title.get_text(" ", strip=True) if title else ""

        cover = soup.select_one('meta[property="og:image"]')
        if isinstance(cover, Tag) and cover.get("content"):
            self.novel_cover = str(cover["content"]).strip()

        author = soup.select_one("p.novel-author a")
        name = " ".join(author.get_text(" ").split()) if isinstance(author, Tag) else ""
        # A novel with no credited author shows the site's own name there.
        if name and name.casefold() != self._site_name(soup).casefold():
            self.novel_author = name

        summary = soup.select_one(".novel-summary .summary-text")
        if isinstance(summary, Tag):
            self.novel_synopsis = summary.get_text("\n", strip=True)

        status = soup.select_one(".status-indicator")
        word = status.get_text(strip=True).lower() if isinstance(status, Tag) else ""
        self.status = _STATUS.get(word, NovelStatus.unknown)

        genres: list[str] = []
        m = re.search(r'"genre":\s*(\[[^\]]*\])', str(soup))
        if m:
            try:
                genres = [str(g) for g in json.loads(m.group(1))]
            except ValueError:
                genres: list[Any] = []
        self.novel_tags = genres
        self.is_adult = "Adult" in genres

        self.chapters = self._chapters()
        logger.info("mznovels: %d chapters", len(self.chapters))

    def _site_name(self, soup: BeautifulSoup) -> str:
        meta = soup.select_one('meta[property="og:site_name"]')
        return str(meta.get("content") or "").strip() if isinstance(meta, Tag) else ""

    def _chapters(self) -> list[Chapter]:
        found: dict[int, tuple[str, str]] = {}
        for page in range(1, CHAPTER_PAGE_CAP + 1):
            soup = self.get_soup(f"{self.novel_url.rstrip('/')}/?page={page}")
            links = soup.select("ul.chapter-list a.chapter-link")
            new = 0
            for a in links:
                href = a.get("href")
                m = re.search(r"/chapter/(\d+)/?$", str(href or ""))
                if not m:
                    continue
                idx = int(m.group(1))
                if idx in found:
                    continue
                title = a.get_text(" ", strip=True)
                found[idx] = (self.absolute_url(str(href)), title)
                new += 1
            if not new:
                break
        else:
            logger.warning(
                "mznovels: chapter list hit the %d-page cap; it may be incomplete",
                CHAPTER_PAGE_CAP,
            )
        return [
            Chapter(id=i + 1, url=url, title=title)
            for i, (_, (url, title)) in enumerate(sorted(found.items()))
        ]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if _LOGIN_POPUP in soup.get_text(" "):
            raise LNException(
                "mznovels: session is not logged in, chapter body withheld"
            )
        body = soup.select_one("div.formatted-content")
        if not isinstance(body, Tag):
            raise LNException(f"mznovels: no chapter text on {chapter.url}")
        paras = [
            " ".join(block.split())
            for block in re.split(r"\n\s*\n", body.get_text("\n"))
        ]
        return "".join(f"<p>{p}</p>" for p in paras if p)
