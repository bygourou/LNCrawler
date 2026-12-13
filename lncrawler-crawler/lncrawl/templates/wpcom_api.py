"""WordPress.com-hosted blogs (Jetpack, ``*.data.blog``) without ``/wp-json/wp/v2``.

Posts come from the public WordPress.com REST API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/posts/``, oldest first
(``order=ASC``), 100 per page). Each page's ``meta.next_page`` is sent back as ``page_handle``.
The post ``content`` field is the chapter body, so no per-chapter request is
made; a post with empty ``content`` falls back to its page's
``div.entry-content``.

Subclasses set ``novel_key(post)``: the novel name of a post, or ``None`` for
posts that are not chapters (audio drama, song lyrics, pages). A novel URL's
last path segment must slugify to the same value as its name, e.g.
``<home>category/almadinos-eiyuuden/`` for the name "Almadinos Eiyuuden".

A ``category/<slug>/`` or ``tag/<slug>/`` novel URL reads only that term's posts.
A subclass sets ``locked_re``: posts whose text matches it (and posts with a
password form) are locked chapters and are skipped. ``adult_re`` is tested against
the category and tag names of the novel's posts; a hit sets ``is_adult``.

Sites whose novels are categories can opt in to search and browse with
``WordPressComCatalogMixin`` (see its docstring). Existing subclasses are unaffected.
"""

import logging
import re
from html import unescape
from typing import Any, cast
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult, Volume

logger = logging.getLogger(__name__)
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_PAGES = 50
# ``date`` is required: without it the API omits ``meta.next_page``.
_FIELDS = "ID,title,URL,content,categories,tags,date"


def _name_slugs(post: dict[str, Any], name: str) -> set[str]:
    """Slugs for a novel name: its slugify() and the WordPress slug of a term with that name
    (WordPress slugs "Boss's" as "bosss", slugify as "boss-s")."""
    want = slugify(name)
    slugs = {want}
    for field in ("categories", "tags"):
        for t in (post.get(field) or {}).values():
            if t.get("slug") and slugify(unescape(t.get("name") or "")) == want:
                slugs.add(slugify(unquote(t["slug"])))
    return slugs


def _term_names(post: dict[str, Any]) -> list[str]:
    """Category and tag names of a post."""
    return [
        t["name"]
        for field in ("categories", "tags")
        for t in (post.get(field) or {}).values()
        if t.get("name")
    ]


class WordPressComBlogTemplate(Crawler):
    is_template = True
    # Subclass hooks: locked_re matches a post's text (Patreon, Ko-fi, early access);
    # adult_re matches the category and tag names of the novel.
    locked_re: re.Pattern[str] | None = None
    adult_re: re.Pattern[str] | None = None
    _bodies: dict[str, str]

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """Hook: novel name of a post, or None if the post is not a chapter."""
        raise NotImplementedError()

    def search_novel(self, query: str) -> list[SearchResult]:
        """No catalog: these blogs are read by novel URL only."""
        return []

    def _novel_term(self) -> str | None:
        """Query part for a novel URL ``.../category/<slug>/`` or ``.../tag/<slug>/``."""
        segs = [s for s in urlparse(self.novel_url).path.split("/") if s]
        if len(segs) >= 2 and segs[0] in ("category", "tag"):
            return f"{segs[0]}={quote(unquote(segs[-1]), safe='')}"
        return None

    def _is_locked(self, post: dict[str, Any]) -> bool:
        """Password-protected, or its text matches ``locked_re``."""
        content = post.get("content") or ""
        if "post-password-form" in content:
            return True
        if self.locked_re is None or not content:
            return False
        return bool(
            self.locked_re.search(self.make_soup(content).get_text(" ", strip=True))
        )

    def _posts(self) -> list[dict[str, Any]]:
        """Posts of the blog, or of the novel's category/tag, oldest first."""
        host = urlparse(self.home_url).netloc
        term = self._novel_term()
        query = f"&{term}" if term else ""
        posts: list[dict[str, Any]] = []
        handle = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            # order=ASC: oldest first, so a page cap drops the newest posts, not the oldest.
            url = f"{_API}{host}/posts/?number=100&fields={_FIELDS}&order=ASC{query}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            # A handle that comes back a second time means the API is looping.
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d pages of %s: later posts not read", _MAX_PAGES, host
            )
        return posts

    def read_novel_info(self) -> None:
        want = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
        matches: list[tuple[str, dict[str, Any]]] = []
        for post in self._posts():
            name = self.novel_key(post)
            if name and want in _name_slugs(post, name):
                matches.append((name, post))
        if not matches:
            raise LNException(f"No posts for {self.novel_url}")

        self.novel_title = matches[0][0]
        if self.adult_re and any(
            self.adult_re.search(n) for _, p in matches for n in _term_names(p)
        ):
            self.is_adult = True

        self._bodies: dict[str, str] = {}
        seen = set()
        locked = 0
        for _, post in matches:
            url = post["URL"]
            if url in seen:
                continue
            seen.add(url)
            if self._is_locked(post):
                locked += 1
                continue
            self._bodies[url] = (post.get("content") or "").strip()
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=unescape(post.get("title") or "").strip(),
                    volume=1,
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if not self.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if html:
            soup2 = self.make_soup(html)
            return self.cleaner.extract_contents(soup2.body or soup2)
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LockedChapter(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if tag is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re is not None and self.locked_re.search(
            tag.get_text(" ", strip=True)
        ):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(tag)


# -- catalog (opt-in) ---------------------------------------------------- #

# WordPress's default buckets; a site adds its own non-novel categories in ``non_novel_re``.
_NON_NOVEL_RE = re.compile(r"^(no-category|uncategorized)$")
_MENU_SKIP_RE = re.compile(r"/(category|tag)/")


class WordPressComCatalogMixin(Crawler):
    """Opt-in search and browse for a WordPress.com blog whose novels are its categories.

    Mix it in ahead of the crawler base: ``class X(WordPressComCatalogMixin, Crawler)``.
    Every category with posts, except those matching ``non_novel_re``, is a novel. Its series
    page is the home-menu link whose path slug or link text slugifies to the category's slug
    or name. A category with no such link is left out, unless ``category_fallback`` is True:
    then it is listed at ``<home>category/<slug>/``. Results carry ``catalog_info`` as ``info``.
    """

    non_novel_re: re.Pattern[str] = _NON_NOVEL_RE
    _catalog_cache: list[SearchResult]
    category_fallback: bool = False
    catalog_info: str | None = None

    def _categories(self) -> list[dict[str, Any]]:
        host = urlparse(self.home_url).netloc
        data = self.get_json(f"{_API}{host}/categories?number=100") or {}
        return [
            c
            for c in data.get("categories") or []
            if c.get("post_count", 0) > 0
            and not self.non_novel_re.match(c.get("slug", ""))
        ]

    def _menu_pages(self) -> dict[str, str]:
        """Series pages linked from the home menu, keyed by path slug and by link text slug."""
        pages: dict[str, str] = {}
        base = self.home_url.rstrip("/")
        for a in self.get_soup(self.home_url).select("a[href]"):
            href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
            if not href.startswith(base + "/") or _MENU_SKIP_RE.search(href):
                continue
            pages.setdefault(href.rsplit("/", 1)[-1], href + "/")
            text = slugify(a.get_text(" ", strip=True))
            if text:
                pages.setdefault(text, href + "/")
        return pages

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str | None:
        url = pages.get(cat.get("slug", "")) or pages.get(slugify(cat.get("name", "")))
        if not url and self.category_fallback:
            url = f"{self.home_url}category/{cat['slug']}/"
        return url or None

    def _catalog(self) -> list[SearchResult]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(list[SearchResult], cached)
        pages = self._menu_pages()
        out: list[SearchResult] = []
        for c in self._categories():
            url = self._page_for(c, pages)
            if url:
                out.append(
                    SearchResult(
                        title=unescape(c["name"]).strip(),
                        url=url,
                        info=self.catalog_info,
                    )
                )
        self._catalog_cache = out
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._catalog()[offset : offset + limit]
