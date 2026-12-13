"""ByteTranslations (bytetranslations.com). English WordPress site, custom post types.

- Catalog: REST ``novel`` posts (``/wp-json/wp/v2/novel``), 9 novels at last check.
- Chapter list: the ``parent_novel`` taxonomy term of the novel, whose slug is
  ``novel-<novel post id>``; ``chapter?parent_novel=<term id>`` is a server-side
  filter, so only that novel's chapters are fetched.
- Body: ``chapter/<post id>`` ``content.rendered``.
- Metadata: the novel page (author, tags, status badge, blurb, cover).

Patreon-gated chapters are not returned by the REST API (401 on the post, and
absent from the term). The novel page lists them as well, so they are counted
by comparing the two lists and logged as skipped.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)
_PER_PAGE = 100
_MAX_PAGES = 20  # 2000 chapters per novel


class ByteTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://bytetranslations.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    @property
    def api(self) -> str:
        return f"{self.home_url}wp-json/wp/v2/"

    # -- catalog ------------------------------------------------------- #

    def _status_names(self) -> dict[str, Any]:
        data = self.get_json(f"{self.api}novel_status?per_page=100&_fields=id,name")
        return {s["id"]: s.get("name", "") for s in data or []}

    def _result(self, n: dict[str, Any], statuses: dict[str, Any]) -> SearchResult:
        title = unescape(n.get("title", {}).get("rendered", "")).strip()
        media = ((n.get("_embedded") or {}).get("wp:featuredmedia") or [{}])[0]
        status = ", ".join(
            statuses[i] for i in n.get("novel_status") or [] if i in statuses
        )
        return SearchResult(
            title=title,
            url=n["link"],
            info=status,
            cover=media.get("source_url") or None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        data = self.get_json(
            f"{self.api}novel?search={quote_plus(query)}&per_page=50&_embed"
        )
        statuses = self._status_names()
        return [self._result(n, statuses) for n in data or []][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        pages = (offset + limit) // _PER_PAGE + 1
        out: list[Any] = []
        for page in range(1, min(pages, _MAX_PAGES) + 1):
            data = self.get_json(
                f"{self.api}novel?per_page={_PER_PAGE}&page={page}"
                "&orderby=date&order=desc&_embed"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < _PER_PAGE:
                break
        statuses = self._status_names()
        return [self._result(n, statuses) for n in out][offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def _novel_slug(self) -> str:
        return [s for s in urlparse(self.novel_url).path.split("/") if s][-1]

    def _novel_term(self, title: str) -> dict[str, Any]:
        novel = self.get_json(f"{self.api}novel?slug={self._novel_slug()}&_fields=id")
        if isinstance(novel, list) and novel:
            terms = self.get_json(
                f"{self.api}parent_novel?slug=novel-{novel[0]['id']}&_fields=id,name,count"
            )
            if isinstance(terms, list) and terms:
                return cast(dict[str, Any], terms[0])
        # Fallback: exact name match on the term list
        terms = self.get_json(
            f"{self.api}parent_novel?search={quote_plus(title)}&_fields=id,name,count"
        )
        for term in terms if isinstance(terms, list) else []:
            if unescape(term.get("name", "")).strip() == title:
                return cast(dict[str, Any], term)
        raise LNException(f"No chapter collection for {self.novel_url}")

    def _parse_page(self, soup: BeautifulSoup) -> None:
        info = cast(Tag, soup.select_one(".novel-info"))
        assert info is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if info is None:
            raise LNException(f"Novel page layout not recognised: {self.novel_url}")

        self.novel_title = cast(Tag, info.select_one(".novel-title")).get_text(
            " ", strip=True
        )

        author_el = info.select_one(".novel-author")
        if author_el:
            raw = re.sub(r"^\s*Author:\s*", "", author_el.get_text(" ", strip=True))
            names = [n.strip() for n in raw.split(" / ") if n.strip()]
            self.novel_author = ", ".join(names)

        seen = set()
        for tag in info.select(".novel-tag"):
            name = tag.get_text(" ", strip=True)
            if name and name.lower() not in seen:
                seen.add(name.lower())
                self.novel_tags.append(name)

        desc = info.select_one(".novel-description")
        if desc:
            paras = [
                "\n".join(p.get_text("\n", strip=True).splitlines())
                for p in desc.select("p")
            ]
            paras = [p for p in paras if p]
            self.novel_synopsis = (
                "\n\n".join(paras) if paras else desc.get_text("\n", strip=True)
            )

        badge = soup.select_one(".cover-status")
        label = badge.get_text(" ", strip=True).lower() if badge else ""
        self.status = parse_status(label) or NovelStatus.unknown

        img = soup.select_one("img.novel-cover")
        if img is not None:
            self.novel_cover = self.image_url(img)

    def _page_chapters(self, soup: BeautifulSoup) -> dict[str, Any]:
        """Chapter slug -> the chapter's own name, from the novel page rows.

        The REST title only carries "Chapter N"; the row has the name in
        ``.bt-ch-title`` (the date in ``.bt-ch-date`` is left out).
        """
        slug = self._novel_slug()
        out: dict[str, Any] = {}
        for a in soup.select("a.bt-ch[href], a.chapter-row[href]"):
            path = [s for s in urlparse(str(a["href"])).path.split("/") if s]
            if (
                len(path) == 2
                and path[0] == slug
                and re.fullmatch(r"chapter-[\w-]+", path[1])
            ):
                name = a.select_one(".bt-ch-title")
                out[path[1]] = name.get_text(" ", strip=True) if name else ""
        for a in soup.select("a[href]"):
            path = [s for s in urlparse(str(a["href"])).path.split("/") if s]
            if (
                len(path) == 2
                and path[0] == slug
                and re.fullmatch(r"chapter-[\w-]+", path[1])
            ):
                out.setdefault(path[1], "")
        return out

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        self._parse_page(soup)
        page_chapters = self._page_chapters(soup)
        page_slugs = set(page_chapters)

        term = self._novel_term(self.novel_title)
        posts: list[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}chapter?parent_novel={term['id']}&per_page={_PER_PAGE}"
                f"&page={page}&orderby=date&order=asc"
                "&_fields=id,link,title,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < _PER_PAGE:
                break

        prefix = re.compile(r"^\s*" + re.escape(self.novel_title) + r"\s*[–—-]\s*")
        locked = 0
        seen = set()
        for post in posts:
            link = post.get("link", "")
            title = unescape(post.get("title", {}).get("rendered", "")).strip()
            if (post.get("content") or {}).get("protected") or title.lower().startswith(
                ("protected:", "private:")
            ):
                locked += 1
                continue
            if link in seen:
                continue
            seen.add(link)
            slug_ = urlparse(link).path.strip("/").split("/")[-1]
            title = page_chapters.get(slug_) or prefix.sub("", title, count=1).strip()
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=title,
                    url=link,
                    volume=1,
                    extra={"post_id": post["id"]},
                )
            )

        listed = {urlparse(c.url).path.strip("/").split("/")[-1] for c in self.chapters}
        gated = len(page_slugs - listed)
        if gated or locked:
            logger.info(
                "Skipped %d Patreon-gated and %d protected chapter(s) of %s",
                gated,
                locked,
                self.novel_url,
            )
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        if not post_id:
            raise LNException(f"No post id for {chapter.url}")
        data = self.get_json(f"{self.api}chapter/{post_id}?_fields=content.rendered")
        html = (data.get("content") or {}).get("rendered", "")
        if not html:
            raise LNException(f"Empty chapter body: {chapter.url}")
        return self.cleaner.extract_contents(self.make_soup(html).body)
