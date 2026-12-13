"""futiledevices.blog (Futile Devices) - Chinese BL fan translations.

WordPress block theme. The home page embeds a JSON index (``script#fd-auto-projects-data``,
``routes``) of the novels the site lists, with URL, code, title, status, author and genres;
catalog, search and browse read it. Project pages the index omits (discontinued or
prototype pages) are found in the WP REST ``pages`` collection by their ``CODE – Title``
title; their author comes from the page's Project Details, their status stays empty. A novel
page lists its chapters in the table of contents as dated post links (``/YYYY/MM/DD/slug/``);
bodies are the post pages. Announcement and review posts are not chapters.
``WPCategoryTemplate`` does not fit: nearly all posts sit in category 1.

No lock: the REST API reports ``content.protected`` false for all 6417 posts.
"""

import html
import json
import logging
import re
from typing import Any, ClassVar, cast

from bs4 import Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_POST_RE = re.compile(r"^https://futiledevices\.blog/\d{4}/\d{2}/\d{2}/[^/]+/$")
_PROJECT_TITLE = re.compile(r"^([A-Z][A-Z0-9]{0,3})\s+[–-]\s+")
_MAX_PAGE_PAGES = 5
_NAV_SEL = ".sharedaddy, .sd-block, .jetpack-likes-widget-unloaded, .fd-universal-chapter-navigation"
_NON_CHAPTER_RE = re.compile(
    r"(?:^|-)(?:discontinu|announcement|project-update|notice|novel-review)"
)
_AUTHOR_RE = re.compile(
    r"Project Details\s+Author:\s*(.+?)\s+(?:Native Title:|Genre:|Tags:|Table of Contents)"
)


def _text(tag: Tag | None) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag is not None else ""


def _is_nav_p(p: Any, site: str) -> bool:
    """A paragraph made only of same-site links and separators ("Main Page · Next Chapter →")."""
    links = p.select("a[href]")
    if not links or any(not a["href"].startswith(site) for a in links):
        return False
    own = "".join(s for s in p.find_all(string=True) if s.find_parent("a") is None)
    return re.sub(r"[·←→\s]", "", own) == ""


class FutileDevicesCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://futiledevices.blog/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _index(self) -> list[dict[str, Any]]:
        if getattr(self, "_routes", None) is None:
            node = self.get_soup(self.home_url).select_one(
                "script#fd-auto-projects-data"
            )
            if node is None or not node.string:
                raise LNException(
                    "futiledevices novel index not found on the home page"
                )
            routes = json.loads(node.string)["routes"]
            known = {r["url"].rstrip("/") for r in routes}
            routes += self._project_pages(known)
            self._routes = routes
        return cast(list[dict[str, Any]], self._routes)

    def _project_pages(self, known: set[Any]) -> list[dict[str, Any]]:
        recs: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGE_PAGES + 1):
            batch = self.get_json(
                f"{self.home_url}wp-json/wp/v2/pages?per_page=100&page={page}&_fields=link,title"
            )
            recs += batch or []
            if len(batch or []) < 100:
                break
        found: list[Any] = []
        for rec in recs:
            title = html.unescape(rec.get("title", {}).get("rendered", "")).strip()
            m = _PROJECT_TITLE.match(title)
            if not m or not rec.get("link") or rec["link"].rstrip("/") in known:
                continue
            found.append(
                {
                    "code": m.group(1),
                    "name": title[m.end() :].strip(),
                    "url": rec["link"],
                    "status": "",
                    "author": self._page_author(rec["link"]),
                    "genres": "",
                }
            )
        return found

    def _page_author(self, url: str) -> str:
        ec = self.get_soup(url).select_one(".entry-content")
        m = (
            _AUTHOR_RE.search(" ".join(ec.get_text(" ").split()))
            if ec is not None
            else None
        )
        return m.group(1).strip() if m else ""

    def _result(self, r: dict[str, Any]) -> SearchResult:
        info = " · ".join(
            x for x in (r.get("status", "").title(), r.get("author", "")) if x
        )
        return SearchResult(title=r["name"], url=r["url"], info=info)

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        hits = [
            r
            for r in self._index()
            if q in r["name"].lower() or q in r.get("author", "").lower()
        ]
        return [self._result(r) for r in hits]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(r) for r in self._index()[offset : offset + limit]]

    def read_novel_info(self) -> None:
        route = next(
            (
                r
                for r in self._index()
                if r["url"].rstrip("/") == self.novel_url.rstrip("/")
            ),
            {},
        )
        soup = self.get_soup(self.novel_url)
        ec = soup.select_one(".entry-content")
        if ec is None:
            raise LNException(f"No novel content at {self.novel_url}")
        text = " ".join(ec.get_text(" ").split())

        self.novel_title = route.get("name") or _text(soup.select_one("h1"))
        self.novel_author = ", ".join(
            part.strip() for part in route.get("author", "").split("/") if part.strip()
        )
        self.status = getattr(
            NovelStatus, route.get("status", "").lower(), NovelStatus.unknown
        )
        native = re.search(r"Native Title:\s*(.+?)\s+Genre:", text)
        if native:
            self.alternative_titles = [native.group(1).strip()]
        tags = re.search(r"Tags:\s*(.+?)\s+(?:Table of Contents|Chapters)", text)
        genres = [g.strip() for g in route.get("genres", "").split("·") if g.strip()]
        tag_list = [t.strip() for t in tags.group(1).split("·")] if tags else []
        self.novel_tags = list(dict.fromkeys(genres + tag_list))
        syn = re.search(r"Synopsis\s+(.+?)\s+Project Details", text)
        self.novel_synopsis = syn.group(1).strip() if syn else ""
        og = soup.find("meta", attrs={"property": "og:image"})
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")

        seen = set()
        for a in ec.select("a[href]"):
            url = str(a["href"]).split("#")[0]
            slug = url.rstrip("/").split("/")[-1]
            if not _POST_RE.match(url) or url in seen or _NON_CHAPTER_RE.search(slug):
                continue
            seen.add(url)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=_text(a) or url.rstrip("/").split("/")[-1],
                    url=url,
                    volume=1,
                )
            )
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        ec = self.get_soup(chapter.url).select_one(".entry-content")
        if ec is None:
            raise LNException(f"No content at {chapter.url}")
        for el in ec.select(f"script, style, {_NAV_SEL}"):
            el.decompose()
        for p in ec.find_all("p"):
            if _is_nav_p(p, self.home_url):
                p.decompose()
        return self.cleaner.extract_contents(ec)
