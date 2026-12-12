"""warriorlegendtrad.wordpress.com — French fan translations (WordPress.com).

The site's own ``/wp-json`` is not served, so the WordPress.com public API is
used: ``public-api.wordpress.com/rest/v1.1/sites/<site>/``.

Each novel is a child category of "novel articles". Its posts are the
chapters, and the ``Tome N`` sub-categories give the volume. Posts that carry
a password are skipped and counted in the log.
"""

import logging
import re
from html import unescape
from typing import Any
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)

SITE = "warriorlegendtrad.wordpress.com"
API = f"https://public-api.wordpress.com/rest/v1.1/sites/{SITE}/"
# "novel articles" category: the parent of every novel series.
NOVEL_ROOT_ID = 63618233

TOME_RE = re.compile(r"Tome\s*(\d+)", re.IGNORECASE)
POST_ID_RE = re.compile(r"[?&]p=(\d+)")


class WarriorlegendtradCrawler(Crawler):
    base_url = "https://warriorlegendtrad.wordpress.com/"
    language = "fr"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._cats: list[dict[str, Any]] | None = None

    # -- helpers ------------------------------------------------------- #

    def _categories(self) -> list[dict[str, Any]]:
        if self._cats is None:
            data = self.get_json(f"{API}categories?number=100")
            self._cats = data.get("categories", [])
            found = int(data.get("found") or 0)
            if found > len(self._cats):
                logger.warning(
                    "Only %d of %d categories loaded; some novels may be missing",
                    len(self._cats),
                    found,
                )
        return self._cats

    def _novel_cats(self) -> list[dict[str, Any]]:
        return [
            c
            for c in self._categories()
            if c.get("parent") == NOVEL_ROOT_ID and c.get("post_count", 0) > 0
        ]

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}category/{slug}/"

    @staticmethod
    def _clean(text: str) -> str:
        return unescape(text).strip()

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        words = [w.lower() for w in query.split() if w]
        if not words:
            return []
        results: list[SearchResult] = []
        for c in self._novel_cats():
            name = self._clean(c["name"])
            if all(w in name.lower() for w in words):
                results.append(SearchResult(title=name, url=self._novel_url(c["slug"])))
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results = [
            SearchResult(
                title=self._clean(c["name"]),
                url=self._novel_url(c["slug"]),
            )
            for c in self._novel_cats()
        ]
        return results[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        cat = next((c for c in self._categories() if c.get("slug") == slug), None)
        if cat is None:
            raise LNException(f"No novel category found for slug '{slug}'")

        self.novel_title = self._clean(cat["name"])
        self.novel_synopsis = self._clean(cat.get("description") or "")
        # The API has no novel author. The post author is the translator's account,
        # so it is not used here.
        self.novel_author = ""
        # Post featured_image is one generic illustration reused across posts, not
        # the series cover, so no cover is set.
        self.novel_cover = None

        # Series-level category holds the posts of every tome.
        posts: list[dict[str, Any]] = []
        handle = None
        while True:
            url = (
                f"{API}posts/?category={quote_plus(slug)}&number=100"
                "&order=ASC&order_by=date"
                "&fields=ID,title,URL,date,password,categories"
            )
            if handle:
                url += f"&page_handle={quote_plus(handle)}"
            data = self.get_json(url)
            batch = data.get("posts", [])
            posts.extend(batch)
            handle = (data.get("meta") or {}).get("next_page")
            if not batch or not handle:
                break

        volumes: dict[int, Volume] = {}
        skipped = 0
        untagged = 0
        seen = set()
        for post in posts:
            if post["ID"] in seen:
                continue
            seen.add(post["ID"])
            if post.get("password"):
                skipped += 1
                continue

            vol_id = None
            for cat_name in (
                c.get("name", "") for c in post.get("categories", {}).values()
            ):
                m = TOME_RE.search(self._clean(cat_name))
                if m:
                    vol_id = int(m.group(1))
                    break
            if vol_id is None:
                untagged += 1
                vol_id = 1
            if vol_id not in volumes:
                volumes[vol_id] = Volume(id=vol_id, title=f"Tome {vol_id}")

            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    volume=vol_id,
                    title=self._clean(post["title"]),
                    url=f"{self.home_url}?p={post['ID']}",
                )
            )

        if skipped:
            logger.info("Skipped %d password-protected chapters", skipped)
        if untagged:
            logger.warning(
                "%d chapters have no 'Tome N' category; filed under Tome 1", untagged
            )
        self.volumes = [volumes[k] for k in sorted(volumes)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        m = POST_ID_RE.search(chapter.url)
        if not m:
            raise LNException(f"No post id in chapter url: {chapter.url}")
        post = self.get_json(f"{API}posts/{m.group(1)}?fields=content")
        soup = self.make_soup(post.get("content") or "")
        for tag in soup.select(
            "script, style, iframe, form, .sharedaddy, .jp-relatedposts"
        ):
            tag.decompose()
        return self.cleaner.extract_contents(soup.body or soup)
