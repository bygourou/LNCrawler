"""WordPress webnovel sites: jormuntl theme, CPTs ``webnovel`` and ``chapter``.

Public surface of ``WPWebnovelTemplate`` (subclass it, set ``base_url``/``language``):

Class attributes (override per site):
- ``catalog_embed``: query part of the catalog request (``_embed=wp:featuredmedia``).
- ``catalog_max_pages``: cap on catalog pages of 100 for browse (``None`` = no cap).
- ``empty_info``: ``SearchResult.info`` when a novel has no status term.
- ``credit_site``: site name used in the hidden-credit spans of bodies.
- ``extra_bad_css``: selectors added to the cleaner's ``bad_css``.
- ``toc_max_pages``: TOC pages of 50 rows read per novel.

Methods shared by the sites:
- ``api`` / ``ajax_url``: REST and admin-ajax URLs.
- ``_terms(taxonomy)`` / ``_names_of(taxonomy, ids)``: term id -> name, cached per run.
- ``_embedded_cover(rec)``: featured media from ``_embedded``, placeholders dropped.
- ``_result(rec)``, ``_webnovels(query, pages)``, ``search_novel``, ``browse_novels``.
- ``_book_ld(soup)``: JSON-LD ``Book`` item of a novel page.
- ``_text_of(html)``: synopsis paragraphs of a rendered HTML field.
- ``_status_of(ids)``: ``NovelStatus`` from the ``novel_status`` term ids.
- ``_strip_credits(root)``: removes hidden credit spans from a body.
- ``_get_nonce()`` / ``_ajax_headers()``: TOC nonce and ajax headers.
- ``_load_toc(novel_id)``: builds ``volumes`` and ``chapters`` from the TOC pages.
  Each TOC row goes to ``_row_chapter(row, href)``, which returns a ``Chapter`` or
  ``None`` to skip the row (counted as locked).
"""

import json
import logging
import re
from html import unescape
from typing import Any
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_LOCK_CLASS_RE = re.compile(
    r"(^|[-_])(lock|locked|padlock|premium|paid)($|[-_])", re.IGNORECASE
)
_PLACEHOLDER_RE = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class WPWebnovelTemplate(Crawler):
    is_template = True

    catalog_embed: str = "_embed=wp:featuredmedia"
    catalog_max_pages: int | None = 5
    empty_info: str | None = ""
    credit_site: str = ""
    extra_bad_css: frozenset[str] = frozenset()
    toc_max_pages: int = 40  # TOC pages per novel (50 rows each)
    _term_cache: dict[str, dict[Any, str]]
    _nonce: str | None = None
    _credit_re: re.Pattern[str]

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self.cleaner.bad_css.update(self.extra_bad_css)
        self._term_cache = {}
        self._nonce: str | None = None
        self._credit_re = re.compile(
            rf"^\W*(read on {re.escape(self.credit_site)}|visit our site|"
            r"stolen content|unauthorized copy)\W*$",
            re.IGNORECASE,
        )

    @property
    def api(self) -> str:
        return f"{self.home_url}wp-json/wp/v2/"

    @property
    def ajax_url(self) -> str:
        return f"{self.home_url}wp-admin/admin-ajax.php"

    # -- taxonomy helpers ---------------------------------------------- #

    def _terms(self, taxonomy: str) -> dict[Any, str]:
        if taxonomy not in self._term_cache:
            data = self.get_json(f"{self.api}{taxonomy}?per_page=100&_fields=id,name")
            self._term_cache[taxonomy] = (
                {
                    t["id"]: unescape(t.get("name", "")).strip()
                    for t in data
                    if isinstance(t, dict)
                }
                if isinstance(data, list)
                else {}
            )
        return self._term_cache[taxonomy]

    def _names_of(self, taxonomy: str, ids: Any) -> list[str]:
        names = self._terms(taxonomy)
        return [names[i] for i in ids or [] if i in names]

    def _status_of(self, ids: Any) -> NovelStatus:
        names = self._names_of("novel_status", ids)
        name = names[0].strip().lower() if names else ""
        return _STATUS.get(name, NovelStatus.unknown)

    # -- catalog ------------------------------------------------------- #

    @staticmethod
    def _embedded_cover(rec: dict[str, Any]) -> str | None:
        try:
            url = rec["_embedded"]["wp:featuredmedia"][0]["source_url"]
        except KeyError, IndexError, TypeError:
            return None
        return None if _PLACEHOLDER_RE.search(url) else url

    def _result(self, rec: dict[str, Any]) -> SearchResult:
        status = self._names_of("novel_status", rec.get("novel_status"))
        return SearchResult(
            title=unescape(rec.get("title", {}).get("rendered", "")).strip(),
            url=rec["link"],
            info=status[0] if status else self.empty_info,
            cover=self._embedded_cover(rec),
        )

    def _webnovels(self, query: str, pages: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, pages + 1):
            data = self.get_json(
                f"{self.api}webnovel?per_page=100&page={page}&{self.catalog_embed}{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        data = self._webnovels(f"&search={quote_plus(query)}", 1)
        return [self._result(w) for w in data][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        pages = (offset + limit) // 100 + 1
        if self.catalog_max_pages is not None:
            pages = min(self.catalog_max_pages, pages)
        data = self._webnovels("&orderby=date&order=desc", pages)
        return [self._result(w) for w in data][offset : offset + limit]

    # -- novel page ---------------------------------------------------- #

    @staticmethod
    def _book_ld(soup: BeautifulSoup) -> dict[str, Any]:
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.get_text())
            except ValueError:
                continue
            items = data.get("@graph", [data]) if isinstance(data, dict) else data
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict) and item.get("@type") == "Book":
                    return item
        return {}

    def _text_of(self, html: str) -> str:
        soup = self.make_soup(html)
        paras = [p.get_text(" ", strip=True) for p in soup.select("p")]
        return "\n".join(x for x in paras if x) or soup.get_text(" ", strip=True)

    # -- chapter list -------------------------------------------------- #

    def _get_nonce(self) -> str:
        if self._nonce is None:
            resp = self.post_response(
                self.ajax_url,
                data={"action": "jormuntl_fresh_nonce"},
                headers=self._ajax_headers(),
            ).json()
            self._nonce = resp["data"]["nonce"]
        return self._nonce

    def _ajax_headers(self) -> dict[str, str]:
        return {"Referer": self.novel_url, "X-Requested-With": "XMLHttpRequest"}

    @staticmethod
    def _is_locked(row: Tag) -> bool:
        for el in row.find_all(True):
            for cls in el.get("class") or []:
                if _LOCK_CLASS_RE.search(cls):
                    return True
        return False

    def _row_chapter(self, row: Tag, href: str) -> Chapter | None:
        if self._is_locked(row):
            return None
        h4 = row.select_one("h4.jt-toc-title")
        title = str(h4.get("title") or h4.get_text(" ", strip=True)) if h4 else ""
        return Chapter(id=0, url=href, title=unescape(title).strip(), volume=1)

    def _load_toc(self, novel_id: Any) -> None:
        self.volumes = [Volume(id=1)]
        for chapter in self._toc_chapters(novel_id):
            chapter.id = len(self.chapters) + 1
            self.chapters.append(chapter)

    def _toc_chapters(self, novel_id: Any) -> list[Chapter]:
        nonce = self._get_nonce()
        chapters: list[Chapter] = []
        seen: set[str] = set()
        locked = 0
        for page in range(1, self.toc_max_pages + 1):
            resp = self.post_response(
                self.ajax_url,
                data={
                    "action": "jormuntl_toc_page",
                    "nonce": nonce,
                    "novel_id": str(novel_id),
                    "order": "ASC",
                    "page": str(page),
                },
                headers=self._ajax_headers(),
            ).json()
            data = resp.get("data") or {}
            if not resp.get("success") or not data.get("html"):
                break
            soup = self.make_soup(data["html"])
            added = 0
            for row in soup.select("div.chapter-item-improved"):
                a = row.select_one("a[href]")
                if a is None or a["href"] in seen:
                    continue
                seen.add(str(a["href"]))
                chapter = self._row_chapter(row, str(a["href"]))
                if chapter is None:
                    locked += 1
                    continue
                chapters.append(chapter)
                added += 1
            if added == 0 or page >= int(data.get("max_pages") or 1):
                break
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        return chapters

    # -- body ---------------------------------------------------------- #

    def _strip_credits(self, root: Tag) -> None:
        for span in root.find_all("span"):
            text = span.get_text("", strip=True)
            hidden_credit = "sr-only" in (span.get("class") or []) and text.startswith(
                "["
            )
            if hidden_credit or self._credit_re.match(text):
                span.decompose()
