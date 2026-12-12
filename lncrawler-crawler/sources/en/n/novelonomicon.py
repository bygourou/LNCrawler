"""Novelonomicon (novelonomicon.com) — English translations of web novels.

WordPress site. Each novel is a WordPress category and its chapters are the
posts inside it. The public ``/wp-json/wp/v2`` API gives the chapter list and
each chapter's ``content.rendered`` body. Novel metadata (author, status,
cover, synopsis, tags) comes from the novel page.

Patreon early access: the newest chapters of a novel are held back for
patrons. Their HTML page shows an ``aguq-paywall`` block ("This chapter isn't
unlocked yet"), and they are not in the public API. They are not listed, and
any locked body that still comes back is skipped and counted.

Side stories, extras and prologues are read. Idle-talk posts, illustration
galleries and other non-chapter posts are not.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

# Post slugs are prefixed per novel (e.g. "sna-chapter-12"), so match the
# keyword anywhere in the last path segment. The "chap" stem also catches
# misspellings (slug "sna-chapte-542-2", title "Chapte 542.2"). Illustrations
# and idle-talk posts are not chapters.
_CHAPTER_SLUG_RE = re.compile(r"chap|prologue|side-story|extra", re.IGNORECASE)
_SKIP_SLUG_RE = re.compile(r"illustration|idle-talk|gallery", re.IGNORECASE)
_CHAPTER_TITLE_RE = re.compile(r"chap|prologue|side story|extra", re.IGNORECASE)
# Theme-injected navigation and Patreon promo lines that sit inside chapter bodies.
_NAV_RE = re.compile(r"^(?:previous|next|toc|\s)+$", re.IGNORECASE)
_PATREON_NOTE_RE = re.compile(r"^read .{0,120}(?:on patreon|in advance)", re.IGNORECASE)
_SYNOPSIS_PROMO_RE = re.compile(r"~\s*read chapters?[^~]*~", re.IGNORECASE)
_PLACEHOLDER_COVER = "missingcover"
_LOCKED_RE = re.compile(r"isn.t unlocked yet", re.IGNORECASE)
_STATUS_MAP = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class NovelonomiconCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://novelonomicon.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _fetch_categories(self, query: str) -> list[dict[str, Any]]:
        cats: list[dict[str, Any]] = []
        page = 1
        while True:
            resp = self.get_response(
                f"{self.home_url}wp-json/wp/v2/categories?{query}"
                f"&per_page=100&page={page}&_fields=id,name,slug,count,parent"
            )
            batch = resp.json()
            cats.extend(batch)
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if not batch or page >= total_pages:
                break
            page += 1
        return cats

    def _fetch_posts(self, category_id: int) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        page = 1
        while True:
            resp = self.get_response(
                f"{self.home_url}wp-json/wp/v2/posts"
                f"?categories={category_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,title,link,content"
            )
            batch = resp.json()
            posts.extend(batch)
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if not batch or page >= total_pages:
                break
            page += 1
        return posts

    @staticmethod
    def _is_locked(content_html: str) -> bool:
        from bs4 import BeautifulSoup

        text = BeautifulSoup(content_html or "", "lxml").get_text(" ", strip=True)
        return bool(_LOCKED_RE.search(text)) and len(text) < 400

    @staticmethod
    def _chapter_label(link: str, raw_title: str) -> str | None:
        slug = urlparse(link).path.rstrip("/").rsplit("/", 1)[-1]
        title = unescape(raw_title).strip()
        if _SKIP_SLUG_RE.search(slug):
            return None
        # Some slugs and titles are misspelt ("sna-chapte-542-2", "Chapte 542.2").
        if not (_CHAPTER_SLUG_RE.search(slug) or _CHAPTER_TITLE_RE.match(title)):
            return None
        return title or slug.replace("-", " ").title()

    def _to_results(self, cats: list[dict[str, Any]]) -> list[SearchResult]:
        return [
            SearchResult(
                title=unescape(c["name"]).strip(),
                url=f"{self.home_url}novels/{c['slug']}/",
                info=f"{c.get('count', 0)} posts",
            )
            for c in cats
            if c.get("count", 0) > 0 and c.get("parent", 0) == 0
        ]

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        cats = self._fetch_categories(f"search={quote_plus(query)}")
        return self._to_results(cats)

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        cats = self._fetch_categories("orderby=count&order=desc")
        return self._to_results(cats)[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        cats = self._fetch_categories(f"slug={quote_plus(slug)}")
        if not cats:
            raise LNException(f"No novel category found for slug '{slug}'")
        category = cats[0]
        self.novel_title = unescape(category["name"]).strip()
        listed = self._read_novel_page()

        skipped = 0
        seen = set()
        for post in self._fetch_posts(category["id"]):
            link = post["link"]
            if link in seen:
                continue
            seen.add(link)

            label = self._chapter_label(link, post["title"]["rendered"])
            if label is None:
                continue
            if self._is_locked(post["content"]["rendered"]):
                skipped += 1
                continue

            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=link,
                    title=label,
                    post_id=post["id"],
                )
            )

        # Early-access chapters are missing from the public API, so they only
        # show up as cards on the novel page: listed but never returned.
        hidden = [url for url in listed if url not in seen]
        locked = skipped + len(hidden)
        if locked:
            logger.info(
                "Skipped %d locked chapter(s) of %s (Patreon early access: %d not in "
                "the public API, %d with a paywalled body); %d of %d listed readable",
                locked,
                self.novel_title,
                len(hidden),
                skipped,
                len(self.chapters),
                len(listed),
            )
        if not self.chapters:
            logger.warning("No readable chapters found for %s", self.novel_url)

    def _read_novel_page(self) -> list[str]:
        """Fill the novel metadata from the novel page; return the chapter links it lists."""
        try:
            soup = self.get_soup(self.novel_url)
        except (LNException, OSError) as e:
            # LNException: refused host. OSError: curl_cffi transport and HTTP errors.
            logger.warning("Could not load novel page %s: %s", self.novel_url, e)
            return []

        cover = soup.select_one(".ag-novel-home-cover img")
        cover_url = self.image_url(cover) if cover else None
        if cover_url and _PLACEHOLDER_COVER not in cover_url:
            self.novel_cover = cover_url

        for dt in soup.select("dt"):
            label = dt.get_text(strip=True)
            dd = dt.find_next_sibling("dd")
            if not dd:
                continue
            value = dd.get_text(" ", strip=True)
            if label == "Author":
                self.novel_author = value
            elif label == "Status":
                self.status = _STATUS_MAP.get(value.lower(), NovelStatus.unknown)

        synopsis = soup.select(".ag-novel-home-synopsis-body p")
        if synopsis:
            text = "\n".join(
                p.get_text(" ", strip=True) for p in synopsis if p.get_text(strip=True)
            )
            self.novel_synopsis = _SYNOPSIS_PROMO_RE.sub("", text).strip()

        tags = [a.get_text(" ", strip=True) for a in soup.select(".ag-novel-home-tag")]
        self.novel_tags = list(dict.fromkeys(t for t in tags if t))

        listed: list[Any] = []
        for card in soup.select("a.ag-novel-chapter-card[href]"):
            href = str(card["href"]).split("#")[0]
            if self._chapter_label(href, str(card.get("title") or "")) is not None:
                listed.append(href)
        return list(dict.fromkeys(listed))

    def download_chapter_body(self, chapter: Chapter) -> str:
        post = self.get_json(
            f"{self.home_url}wp-json/wp/v2/posts/{chapter.post_id}?_fields=content"
        )
        html = post["content"]["rendered"]
        if self._is_locked(html):
            raise LockedChapter(f"Chapter is locked: {chapter.url}")
        soup = self.make_soup(html)
        root = soup.body or soup
        for el in root.find_all(["p", "div", "span"]):
            text = el.get_text(" ", strip=True)
            if _NAV_RE.match(text) or (
                len(text) < 200 and _PATREON_NOTE_RE.match(text)
            ):
                el.decompose()
        return self.cleaner.extract_contents(root)
