# -*- coding: utf-8 -*-
"""silkscrolls.wordpress.com: WordPress.com blog of English web-novel translations.

Route: WordPress.com public API (wpcom_api). Each novel is a category: its chapter
posts are the category's posts, in post order. A novel's series page in the home
menu gives its synopsis and cover; the page's own chapter index can lag behind the
posts, so the posts are the chapter list. Browse lists the categories that have a
menu page; the title is the category's name. Chapters that show a lock notice are
skipped and counted in the log. Chapters hosted off-site are not read.
"""
import re
from html import unescape
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse

from lncrawl.models import SearchResult
from lncrawl.templates.wpcom_api import WordPressComBlogTemplate, WordPressComCatalogMixin

# Lock notice of a members-only chapter.
_LOCKED = re.compile(
    r"\b(this (?:chapter|post) is (?:locked|for (?:members|patrons|supporters))|members[- ]only)\b",
    re.I,
)
# Chapter-title NSFW marker.
_NSFW = re.compile(r"\s*[\(\[–-]?\s*NSFW\s*[\)\]]?", re.I)
# Site promo lines: Ko-fi, Novel Updates rating requests, "Special Promo" blocks.
_PROMO = re.compile(r"Ko-fi|Special Promo|on Novel Updates", re.I)
# A series page's 'Label: value' line (author, cover, tags...) is metadata, not blurb.
_LABEL = re.compile(r"^(author|artist|translator|cover|warnings?|tags?|genres?|word count|status)\s*:", re.I)
_AUTHOR = re.compile(r"^author\s*:\s*(.{1,120})$", re.I)
_DIVIDER = set("─•✦·-—━ ")
# A post's link: the date path that WordPress puts before every post slug.
_POST_LINK = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")


def _blurb(body) -> str:
    """Text blocks before the series page's 'CHAPTER LIST' heading, minus 'Label: value' lines."""
    out = []
    for el in body.find_all(recursive=False):
        if el.name in ("h1", "h2", "h3"):
            break
        text = " ".join(el.get_text(" ", strip=True).split())
        if not text or _LABEL.match(text) or set(text) <= _DIVIDER:
            continue
        out.append(text)
    return "\n".join(out)


def _author(body) -> str:
    """Value of the series page's 'Author:' line, if it has one."""
    for el in body.find_all(recursive=False):
        m = _AUTHOR.match(" ".join(el.get_text(" ", strip=True).split()))
        if m:
            return m.group(1).strip()
    return ""


class SilkScrollsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://silkscrolls.wordpress.com/"]
    is_disabled = True
    disable_reason = (
        "Site moved to ravenarchives.com (checked 2026-12-09): every novel here is "
        "continued there with more chapters. Use the ravenarchives source."
    )
    language = "en"
    locked_re = _LOCKED

    def novel_key(self, post: dict):
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c.get("slug", "")):
                return unescape(c["name"]).strip()
        return None

    def _page_index(self) -> Dict[str, str]:
        """Category slug -> series page. A series page's menu name need not match its category,
        so a page belongs to the category whose posts it links most (its chapter links)."""
        if getattr(self, "_page_map", None) is None:
            cat_posts: Dict[str, set] = {}
            self._indexing = True  # the whole blog, not one novel's category
            try:
                posts = self._posts()
            finally:
                self._indexing = False
            for post in posts:
                url = self._norm(post.get("URL") or "")
                for c in (post.get("categories") or {}).values():
                    if not self.non_novel_re.match(c.get("slug", "")):
                        cat_posts.setdefault(c["slug"], set()).add(url)
            best: Dict[str, tuple] = {}
            for page in sorted(set(self._menu_pages().values())):
                soup = self.get_soup(page)
                linked = {
                    self._norm(urljoin(page, a["href"]))
                    for a in soup.select("a[href]")
                    if _POST_LINK.search(urlparse(urljoin(page, a["href"])).path)
                }
                for slug, urls in cat_posts.items():
                    hits = len(linked & urls)
                    if hits and hits > best.get(slug, (None, 0))[1]:
                        best[slug] = (page, hits)
            self._page_map = {slug: page for slug, (page, _) in best.items()}
        return self._page_map

    def _novel_term(self):
        if getattr(self, "_indexing", False):
            return None
        return super()._novel_term()

    @staticmethod
    def _norm(url: str) -> str:
        return url.split("?")[0].split("#")[0].rstrip("/")

    def _page_for(self, cat: dict, pages: Dict[str, str]) -> Optional[str]:
        return self._page_index().get(cat.get("slug", ""))

    def _catalog(self) -> List[SearchResult]:
        """Categories with a series page. The URL is the category's (chapters are read by it)."""
        if getattr(self, "_catalog_cache", None) is None:
            index = self._page_index()
            self._catalog_cache = [
                SearchResult(
                    title=unescape(c["name"]).strip(),
                    url=f"{self.home_url}category/{c['slug']}/",
                    info=f"{c.get('post_count', 0)} posts",
                )
                for c in self._categories()
                if c["slug"] in index
            ]
        return self._catalog_cache

    def download_chapter_body(self, chapter):
        """The base body, without promo blocks and without a first line that repeats the chapter title."""
        body = super().download_chapter_body(chapter)
        if not body:
            return body
        soup = self.make_soup(body)
        for el in soup.body.find_all(["p", "div"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if _PROMO.search(text) and len(text) <= 300:
                el.decompose()
        want = " ".join(chapter.title.split()).casefold()
        if not want:
            return self.cleaner.extract_contents(soup.body)
        for el in soup.body.find_all(["p", "div", "h1", "h2", "h3"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if text.casefold().startswith(want) and len(text) <= len(want) + 80:
                el.decompose()
            break
        return self.cleaner.extract_contents(soup.body)

    def read_novel_info(self):
        super().read_novel_info()
        self.is_adult = self.is_adult or any(
            _NSFW.search(unescape(c.title)) for c in self.chapters
        )
        for ch in self.chapters:
            ch.title = _NSFW.sub("", ch.title).strip()

        slug = self.novel_url.rstrip("/").split("/")[-1]
        page = self._page_index().get(slug)
        soup = self.get_soup(page) if page else None
        body = (soup.select_one("div.entry-content") or soup.body) if soup else None
        self.novel_synopsis = _blurb(body) if body else ""
        self.novel_author = _author(body) if body else ""
        og = soup.select_one("meta[property='og:image']") if soup else None
        self.novel_cover = og["content"] if og else None
