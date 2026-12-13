"""piperpickups.com (Piper's Pickups) - English translations of Chinese webnovels.

The site is served from ``piperpickups.wpcomstaging.com`` (WordPress.com); the
public domain redirects there. Read through the REST API (``WPCategoryTemplate``):
each novel is a post category (named by its abbreviation, e.g. ``ACS``), and
its chapters are the posts in that category.

Titles are not in the categories, so the real titles, novel-page paths and
completed flags come from a catalog built once from the home page, the
``/completed/`` page and each novel page's chapter links:

- ``warm_catalog()`` builds the catalog (sequential, one page at a time, with a
  random pause). Lookups read the cached copy only. Without a cached copy the
  source still works: titles fall back to the category name, and search
  matches category names only.
- A novel page links to its chapter posts (``<prefix>-chapter-N`` or
  ``<prefix>_chapter_N``); the most-linked prefix identifies the novel. When the
  prefix is a category slug, the novel is read through that category. Novels whose
  posts sit in Uncategorized have no category: they are listed by their novel
  page, and their posts are found by prefix (``_read_uncategorized``).

Novel page: cover (first image in ``.entry-content``) and the synopsis (paragraphs
before the ``Chapters :`` line, minus the "Novelupdates" and support lines).
Translators: the ``Translator: <name>`` credit that the chapter bodies carry
(read from the first chapters that have one, then removed from the bodies).
Status is ``completed`` when the novel is on ``/completed/``, else unknown.

Excluded categories: ``originals`` (a parent of ``ss``), ``teasers``, and
``uncategorized`` (template default).
"""

import logging
import random
import re
import time
from datetime import timedelta
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus, urlparse

from bs4 import Tag

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_CATALOG_KEY = "piperpickups_novels_v2"
_NOT_NOVEL = {
    "contact",
    "translations",
    "completed",
    "originals",
    "teasers",
    "wp-content",
}
_BOILERPLATE_RE = re.compile(
    r"novelupdate|support the author|^other languages", re.IGNORECASE
)
_STOP_RE = re.compile(r"^chapters?\s*:|:\s*\d+\s*-\s*\d+\s*$")
_PREFIX_RE = re.compile(r"^([a-z0-9]+)[-_]ch(?:apter)?[-_]?\d", re.IGNORECASE)
_MIN_NOVELS = 5
_MIN_CHAPTERS = 2  # distinct chapter posts that must share a prefix
_MAX_PAGES = 20
_TRANSLATOR_RE = re.compile(r"^translators?\s*:\s*(.{1,60})$", re.IGNORECASE)
# Post titles start with the abbreviation: "MGCH Chapter 20".
_ABBR_RE = re.compile(r"^[A-Za-z0-9]{2,8}[\s\-]+(?=Chapter\b)", re.IGNORECASE)
_CREDIT_RE = re.compile(
    r"^(translator|proofreader|proof-reader|editor|typesetter)\b[^:]{0,40}:",
    re.IGNORECASE,
)
_NAV_RE = re.compile(r"^[\s<>|«»\-~]+$")


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag is not None else ""


class PiperpickupsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = [
        "https://piperpickups.wpcomstaging.com/",
        "https://piperpickups.com/",
    ]
    language = "en"
    excluded_categories = WPCategoryTemplate.excluded_categories | {
        "originals",
        "teasers",
    }

    # -- catalog ------------------------------------------------------- #

    def warm_catalog(self) -> int:
        return len(self._catalog(build=True))

    def _catalog(self, build: bool = False) -> dict[str, dict[str, Any]]:
        return cached_catalog(
            _CATALOG_KEY,
            self._build_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def _lookup(self, cat_slug: str) -> dict[str, Any]:
        try:
            return self._catalog().get(cat_slug, {})
        except LNException:
            return {}

    def _build_catalog(self) -> dict[str, dict[str, Any]]:
        home = self.home_url
        cats = self.get_json(
            f"{self.api}categories?per_page=100&hide_empty=true&_fields=slug"
        )
        slugs = {c["slug"] for c in cats if isinstance(c, dict) and c.get("slug")}
        if len(slugs) < _MIN_NOVELS:
            raise LNException("Piper Pickups category list is implausibly small")

        home_soup = self.get_soup(home)
        pages: list[str] = []
        for a in home_soup.select("a[href]"):
            href = str(a["href"])
            if not href.startswith(home):
                continue
            path = href[len(home) - 1 :]
            m = re.fullmatch(r"/([a-z0-9\-]+)/", path)
            if m and m.group(1) not in _NOT_NOVEL and path not in pages:
                pages.append(path)
        if len(pages) < _MIN_NOVELS:
            raise LNException("Piper Pickups home page lists too few novel pages")

        time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
        completed_soup = self.get_soup(f"{home}completed/")
        completed = {
            str(a["href"]).replace(home, "/").rstrip("/") + "/"
            for a in completed_soup.select(".entry-content a[href]")
            if str(a["href"]).startswith(home)
        }

        catalog: dict[str, dict[str, Any]] = {}
        for path in pages:
            time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            soup = self.get_soup(f"{home}{path.strip('/')}/")
            h1 = soup.select_one("h1")
            title = _text(h1)
            ec = soup.select_one(".entry-content")
            if not title or ec is None:
                logger.warning("No title or content on novel page %s", path)
                continue
            posts: dict[str, set[Any]] = {}
            for a in ec.select("a[href]"):
                if "/20" not in a["href"]:
                    continue
                slug = str(a["href"]).rstrip("/").split("/")[-1]
                m = _PREFIX_RE.match(slug)
                if m:
                    posts.setdefault(m.group(1).lower(), set()).add(slug)
            votes = {k: len(v) for k, v in posts.items() if len(v) >= _MIN_CHAPTERS}
            if not votes:
                logger.warning("No chapter links on novel page %s", path)
                continue
            key = max(votes, key=votes.get)
            catalog[key] = {
                "title": title,
                "page": path,
                "completed": path in completed,
                "category": key in slugs,
            }

        if len(catalog) < _MIN_NOVELS:
            raise LNException("Piper Pickups catalog too small; not stored")
        return catalog

    def read_novel_info(self) -> None:
        if "/category/" in self.novel_url:
            super().read_novel_info()
        else:
            self._read_uncategorized()
        for ch in self.chapters:
            ch.title = _ABBR_RE.sub("", ch.title)

    def _read_uncategorized(self) -> None:
        page = "/" + urlparse(self.novel_url).path.strip("/") + "/"
        found = [
            (k, r)
            for k, r in self._catalog().items()
            if r.get("page") == page and not r.get("category")
        ]
        if not found:
            raise LNException(f"Not a Piper Pickups novel: {self.novel_url}")
        key, rec = found[0]
        posts: list[Any] = []
        for n in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}posts?search={quote_plus(key)}&per_page=100&page={n}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break
        locked = 0
        seen = set()
        for p in posts:
            m = _PREFIX_RE.match(p.get("link", "").rstrip("/").split("/")[-1])
            if not m or m.group(1).lower() != key:
                continue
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
        self.novel_title = rec["title"]
        self.parse_novel_extras({"slug": key, "name": rec["title"]})

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html)
        body = soup.body
        if body is None:
            return html
        # Leading translator / proofreader credit lines, and a trailing "<< | >>" nav row.
        for p in body.find_all("p", recursive=False):
            t = _text(p)
            if not t:
                continue
            if len(t) < 120 and _CREDIT_RE.match(t):
                p.extract()
                continue
            break
        for p in reversed(body.find_all("p", recursive=False)):
            t = _text(p)
            if not t:
                continue
            if _NAV_RE.match(t):
                p.extract()
                continue
            break
        return self.cleaner.extract_contents(body)

    # -- listings ------------------------------------------------------ #

    def _cat_result(self, c: dict[str, Any]) -> SearchResult:
        rec = self._lookup(c.get("slug", ""))
        name = unescape(c.get("name", "")).strip()
        return SearchResult(
            title=rec.get("title") or name,
            url=c.get("link") or f"{self.home_url}category/{c['slug']}/",
            info=f"{c.get('count', 0)} chapters",
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        hits: list[SearchResult] = []
        try:
            catalog = self._catalog()
        except LNException:
            catalog: dict[str, Any] = {}
        for slug, rec in catalog.items():
            if q and q in rec.get("title", "").lower():
                hits.append(
                    SearchResult(
                        title=rec["title"],
                        url=self._novel_url(slug, rec),
                        info="completed" if rec.get("completed") else "",
                    )
                )
        if hits:
            return hits[:50]
        return super().search_novel(query)

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # Categories first (by post count), then the catalog novels with no category.
        results = super().browse_novels(0, offset + limit)
        try:
            catalog = self._catalog()
        except LNException:
            catalog: dict[str, Any] = {}
        for key, rec in catalog.items():
            if not rec.get("category"):
                results.append(
                    SearchResult(
                        title=rec["title"],
                        url=self._novel_url(key, rec),
                        info="completed" if rec.get("completed") else "",
                    )
                )
        return results[offset : offset + limit]

    def _novel_url(self, key: str, rec: dict[str, Any]) -> str:
        if rec.get("category"):
            return f"{self.home_url}category/{key}/"
        return f"{self.home_url}{rec['page'].strip('/')}/"

    # -- novel --------------------------------------------------------- #

    def _credit_translators(self) -> list[str]:
        # The credit sits in the chapter body, not on the novel page.
        for ch in self.chapters[:3]:
            try:
                html = super().download_chapter_body(ch)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning(
                    "Could not read the translator credit of %s: %s", ch.url, e
                )
                return []
            for p in self.make_soup(html).find_all("p"):
                t = _text(p)
                m = _TRANSLATOR_RE.match(t) if len(t) < 120 else None
                if m:
                    return [m.group(1).strip()]
        return []

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        self.novel_synopsis = ""  # the category description is empty here
        self.translators = self._credit_translators()
        rec = self._lookup(cat.get("slug", ""))
        if rec.get("title"):
            self.novel_title = rec["title"]
        self.status = (
            NovelStatus.completed if rec.get("completed") else NovelStatus.unknown
        )
        if not rec.get("page"):
            return

        soup = self.get_soup(f"{self.home_url}{rec['page'].strip('/')}/")
        ec = soup.select_one(".entry-content")
        if ec is None:
            logger.warning("No content on novel page %s", rec["page"])
            return

        img = ec.select_one("img")
        if img is not None:
            self.novel_cover = self.image_url(img)

        paras: list[str] = []
        in_langs = False
        # Headings ("Other Languages:", "Chapters:") are read too, since they delimit the blocks.
        for p in ec.find_all(["p", "h2", "h3", "h4"]):
            t = _text(p)
            if not t:
                continue
            if _STOP_RE.search(t):
                break
            if re.match(r"^other languages", t, re.IGNORECASE):
                in_langs = (
                    True  # the translation-list block that follows is not synopsis
                )
                continue
            if p.name != "p" or in_langs or _BOILERPLATE_RE.search(t):
                continue
            paras.append(t)
        if paras:
            self.novel_synopsis = "\n".join(paras)
