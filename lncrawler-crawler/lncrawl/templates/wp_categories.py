"""WordPress sites where one post category = one novel, posts = chapters.

Uses the public REST API (``/wp-json/wp/v2``):

- catalog: ``categories`` (``hide_empty``), minus ``excluded_categories``
  slugs; search = ``categories?search=``; browse = by post count;
- novel URL: the category link (``/category/<slug>/``);
- chapters: ``posts?categories=<id>`` oldest first, 100 per page;
  password-protected posts and titles matching ``locked_title_re`` are
  skipped and counted;
- body: ``content.rendered`` of the post from the API (theme independent);
  a body matching ``locked_body_re`` is refused.

Subclasses set ``base_url`` and can override ``parse_novel_extras(cat)``
to read a separate novel page for cover / author / status.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)
_MAX_PAGES = 50


class WPCategoryTemplate(Crawler):
    is_template = True

    excluded_categories: ClassVar[set[str]] = {
        "uncategorized",
        "announcements",
        "announcement",
        "news",
        "teasers",
        "updates",
    }
    locked_title_re: re.Pattern[str] | None = re.compile(
        r"^\s*(Protected|Private):", re.IGNORECASE
    )
    locked_body_re: re.Pattern[str] | None = re.compile(
        r"Premium Chapter Locked|This chapter is locked|unlock this chapter",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    @property
    def api(self) -> str:
        return f"{self.home_url}wp-json/wp/v2/"

    def _cat_result(self, c: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(c.get("name", "")).strip(),
            url=c.get("link") or f"{self.home_url}category/{c['slug']}/",
            info=f"{c.get('count', 0)} chapters",
        )

    def _categories(self, query: str, pages: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, pages + 1):
            data = self.get_json(
                f"{self.api}categories?per_page=100&page={page}&hide_empty=true"
                f"&_fields=id,name,slug,link,count,description,parent{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += [
                c
                for c in data
                if c.get("slug", "").lower() not in self.excluded_categories
            ]
            if len(data) < 100:
                break
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        cats = self._categories(f"&search={quote_plus(query)}", 1)
        return [self._cat_result(c) for c in cats][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        pages = (offset + limit) // 100 + 1
        cats = self._categories("&orderby=count&order=desc", pages)
        return [self._cat_result(c) for c in cats][offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def novel_category(self) -> dict[str, Any]:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        data = self.get_json(
            f"{self.api}categories?slug={quote_plus(slug)}&_fields=id,name,slug,link,count,description"
        )
        if not data:
            raise LNException(f"No category for {self.novel_url}")
        return cast(dict[str, Any], data[0])

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        """Hook: cover / author / status / tags from a novel page."""

    def read_novel_info(self) -> None:
        cat = self.novel_category()
        self.novel_title = unescape(cat["name"]).strip()
        if cat.get("description"):
            self.novel_synopsis = cat["description"].strip()
        posts: list[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}posts?categories={cat['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            # Stop at the category's post count too: when it is a multiple of 100,
            # WordPress answers the page after the last one with HTTP 400.
            if len(data) < 100 or len(posts) >= cat.get("count", float("inf")):
                break
        locked = 0
        seen = set()
        for p in posts:
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if (p.get("content") or {}).get("protected") or (
                self.locked_title_re and self.locked_title_re.search(title)
            ):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=title,
                    url=p["link"],
                    volume=1,
                    extra={"post_id": p["id"]},
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        self.volumes = [Volume(id=1)]
        self.parse_novel_extras(cat)

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        if post_id:
            data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
            html = data["content"]["rendered"]
        else:
            data = self.get_json(
                f"{self.api}posts?_fields=content&slug="
                + quote_plus(chapter.url.rstrip("/").split("/")[-1])
            )
            html = data[0]["content"]["rendered"]
        if self.locked_body_re and self.locked_body_re.search(html[:3000]):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        soup = self.make_soup(html)
        return self.cleaner.extract_contents(soup.body or soup)
