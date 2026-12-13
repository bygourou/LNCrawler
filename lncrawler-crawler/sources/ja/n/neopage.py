"""Neopage (neopage.com) — Japanese web novels (originals, human-written;
``<html lang="ja">``, author credits, no translator/MTL labelling).

Route: native JSON APIs for the catalog and the chapter list, browser
for the bodies.

- Search: ``POST /v1/searching/search?page=1&size=40&query=<kw>`` (the
  keyword is a URL parameter, per the site's own JS bundle). Search
  uses the same *unfiltered* body as browse — no ``vip_status``
  free-only filter — so paid and mixed novels are not hidden from
  search (locked chapters are still skipped per book, below).
- Browse: the same endpoint without a query and without the free
  filter, paginated, so mixed free/paid books stay listed (locked
  chapters are skipped per book, below). ``/rankings/`` is a normal
  server-rendered page, but this JSON listing is the same catalog
  without HTML scraping.
- Novel metadata and chapter list: ``GET /v1/book/info/<bid>/0?check_pay=1``
  returns the whole book record (title, author, cover, intro, category,
  labels, ``finish_status``, ``sensitives``) plus ``volume_list`` with
  every chapter and its ``vip_flag``. That makes the ``目次`` click on a
  chapter page unnecessary.

Chapter bodies cannot be read natively: the server HTML of a chapter
page carries only a ~200-char preview, and the full text is fetched by
the page's JS from ``GET /v1/book/chapter/content?bid=..&cid=..&ts=..&sn=..``
as ``application/x-protobuf`` (public ``/protos/chapter.proto``,
``VipContentData``). The ``sn`` token is generated client-side per view;
reproducing that signature is not attempted — the page itself makes
the call, so the body pass is a browser visit plus a bounded poll of
``div.reading-content div.content`` until the rendered prose replaces
the preview (every body costs one full page load; ``init_executor(
ratelimit=1)`` wraps only ``Scraper`` calls, and the browser template
re-inits the executor without the limiter, so the browser pass paces
itself explicitly with ``time.sleep(1)`` before/after each visit, plus
a hard wait cap).

Free vs locked: a chapter is free when its content container carries
``pay-0`` (API: ``vip_flag == 0``) and locked when it carries ``pay-1``
(a ~120-160 char preview). Locked chapters are skipped and counted.
Verified live (2026-12-13): three fully-free novels (155, 70 and 618
chapters; last bodies 2,120 and 3,182 chars rendered) and one mixed
novel (16 free / 94 locked).

Volumes are real where the API groups chapters (e.g. ``序章`` /
``第一章 現在``; ``Chap.1`` … ``Epilogue``): they are modelled as
``Volume``s with the site's names, dropping groups left empty after
locked chapters are skipped (the unnamed placeholder volume and the
paid-only ``有料エピソード`` group). A single unnamed group stays one
flat volume.

``finish_status``: 1 = completed (``完結済`` on the book page),
0 = ongoing (``連載中``). ``is_adult`` is per novel, from the book's
``sensitives`` warnings (``性描写有り``) or an adult label — the site
has no R18 label in its label list, and many all-ages books carry only
violence/cruelty warnings, which do not count.
"""

import json
import logging
import re
import time
from collections.abc import MutableMapping
from typing import Any, ClassVar, cast
from urllib.parse import quote

from bs4 import Tag

from lncrawl.core.exeptions import FallbackToBrowser, LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.browser.basic import BasicBrowserTemplate

logger = logging.getLogger(__name__)

_BOOK_ID_RE = re.compile(r"/(?:book|chapter)/(\d+)")
_BODY_TIMEOUT = 30.0
_PAGE_SIZE = 40
_MAX_BROWSE_PAGES = 50
_STATUS_WORD = {0: "連載中", 1: "完結済"}
_ADULT_MARKERS = ("性描写", "成人", "R18", "18禁")
# The site's own search-filter payload, as sent by the search page
# JS — deliberately without the ``vip_status`` free-only filter
# (``{"0": "無料"}``), so search and browse both surface paid and
# mixed novels (locked chapters are skipped per book).
_SEARCH_BODY: dict[str, Any] = {
    "user_label": {"query_conditions": []},
    "book_status": {},
    "word_count": {},
    "day_since_last_update": {},
    "publish_date": {},
    "exclude_labels": [],
    "sort_index": None,
    "publication": "ALL",
    "sign_status": {},
    "vip_status": {},
}


def _status_of(book: dict[str, Any]) -> NovelStatus:
    finish = book.get("finish_status")
    if finish == 1 or book.get("finished") == 1:
        return NovelStatus.completed
    if finish == 0:
        return NovelStatus.ongoing
    return NovelStatus.unknown


def _is_adult(book: dict[str, Any]) -> bool:
    for item in book.get("sensitives") or []:
        desc = str(item.get("desc") or "") if isinstance(item, dict) else ""
        if any(marker in desc for marker in _ADULT_MARKERS):
            return True
    for label in book.get("labels") or []:
        name = str(label.get("label_name") or "") if isinstance(label, dict) else ""
        if any(marker in name for marker in _ADULT_MARKERS):
            return True
    return False


class NeopageCrawler(BasicBrowserTemplate):
    base_url: ClassVar[str | list[str]] = ["https://neopage.com/"]
    language = "ja"

    def initialize(self) -> None:
        # Every chapter body costs a full browser page load.
        self.init_executor(ratelimit=1)

    # -- catalogue (search / browse) ----------------------------------- #

    def _search_page(self, query: str, page: int, size: int) -> list[dict[str, Any]]:
        url = f"{self.home_url}v1/searching/search?page={page}&size={size}"
        if query:
            url += f"&query={quote(query)}"
        body = dict(_SEARCH_BODY)
        resp = self.post_json(
            url,
            data=cast("MutableMapping[str, Any]", json.dumps(body, ensure_ascii=False)),
            headers={
                "Content-Type": "application/json",
                "Referer": f"{self.home_url}search",
            },
        )
        data = resp.get("data") if isinstance(resp, dict) else None
        items = data.get("list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        return [b for b in items if isinstance(b, dict) and b.get("book_id")]

    def _result(self, book: dict[str, Any]) -> SearchResult:
        info_bits = [
            str(book["author"]["author_name"]).strip()
            if isinstance(book.get("author"), dict)
            and book["author"].get("author_name")
            else "",
            f"{book['total_chapter']} chapters" if book.get("total_chapter") else "",
            _STATUS_WORD.get(book.get("finish_status") or 0, ""),
        ]
        cover = None
        cover_image = book.get("book_cover_image") or {}
        if isinstance(cover_image, dict) and cover_image.get("cover_image"):
            cover = self.absolute_url(str(cover_image["cover_image"]))
        return SearchResult(
            title=str(book.get("name") or "").strip(),
            url=f"{self.home_url}book/{book['book_id']}",
            info=" · ".join(b for b in info_bits if b) or None,
            cover=cover,
        )

    def search_novel_in_soup(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        books = self._search_page(query, 1, _PAGE_SIZE)
        return [self._result(b) for b in books][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen: set[str] = set()
        page = offset // _PAGE_SIZE + 1
        base = (page - 1) * _PAGE_SIZE
        pages = 0
        while len(results) < offset - base + limit and pages < _MAX_BROWSE_PAGES:
            books = self._search_page("", page, _PAGE_SIZE)
            pages += 1
            fresh = [b for b in books if str(b["book_id"]) not in seen]
            if not fresh:
                break
            seen.update(str(b["book_id"]) for b in fresh)
            results.extend(self._result(b) for b in fresh)
            page += 1
        return results[offset - base : offset - base + limit]

    # -- novel info ----------------------------------------------------- #

    def read_novel_info_in_soup(self) -> None:
        self._read_info_from_api()

    def read_novel_info_in_browser(self) -> None:
        # The book-info API is browser-independent; visit once so the
        # browser earns any session cookies, then read the same API.
        self.visit(self.novel_url)
        self._read_info_from_api()

    def _read_info_from_api(self) -> None:
        match = _BOOK_ID_RE.search(self.novel_url or "")
        if not match:
            raise LNException(f"No book id in novel URL: {self.novel_url}")
        book_id = match.group(1)
        data = self.get_json(
            f"{self.home_url}v1/book/info/{book_id}/0?check_pay=1",
            headers={"Referer": f"{self.home_url}book/{book_id}"},
        )
        book = data.get("data") if isinstance(data, dict) else None
        if not isinstance(book, dict) or not book.get("name"):
            raise LNException(f"Book not found: {self.novel_url}")

        self.novel_title = str(book["name"]).strip()
        author = book.get("author") or {}
        self.novel_author = (
            str(author["author_name"]).strip()
            if isinstance(author, dict) and author.get("author_name")
            else ""
        )
        cover_image = book.get("book_cover_image") or {}
        self.novel_cover = (
            self.absolute_url(str(cover_image["cover_image"]))
            if isinstance(cover_image, dict) and cover_image.get("cover_image")
            else None
        )
        self.novel_synopsis = str(book.get("intro") or "").strip()
        self.alternative_titles = [
            str(t).strip()
            for t in (book.get("inner_title"), book.get("sub_title"))
            if t and str(t).strip() != self.novel_title
        ]
        genres: list[str] = []
        for key in ("category", "sub_category"):
            cat = book.get(key) or {}
            if isinstance(cat, dict) and cat.get("category_name"):
                name = str(cat["category_name"]).strip()
                if name and name not in genres:
                    genres.append(name)
        self.genres = genres
        self.tags = [
            str(label["label_name"]).strip()
            for label in book.get("labels") or []
            if isinstance(label, dict) and label.get("label_name")
        ]
        self.status = _status_of(book)
        self.is_adult = _is_adult(book)

        groups = book.get("volume_list") or []
        if not isinstance(groups, list) or not groups:
            first = book.get("firstVolumeOrDefault") or {}
            groups = [first] if isinstance(first, dict) else []

        locked = 0
        seen_urls: set[str] = set()
        for group in groups:
            if not isinstance(group, dict):
                continue
            free: list[tuple[str, str]] = []
            for chapter in group.get("chapters") or []:
                if not isinstance(chapter, dict):
                    continue
                if chapter.get("vip_flag"):
                    locked += 1
                    continue
                cid = str(chapter.get("chapter_id") or "")
                if not cid or cid == "0" or cid in seen_urls:
                    continue
                seen_urls.add(cid)
                free.append((cid, str(chapter.get("name") or "").strip()))
            if not free:
                continue
            volume = Volume(
                id=len(self.volumes) + 1,
                title=str(group.get("name") or "").strip(),
            )
            self.volumes.append(volume)
            for cid, title in free:
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        volume=volume.id,
                        url=f"{self.home_url}chapter/{book_id}/{cid}",
                        title=title,
                    )
                )
        if not self.volumes:
            self.volumes = [Volume(id=1)]
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    # -- chapter body (browser only) ------------------------------------ #

    def download_chapter_body_in_soup(self, chapter: Chapter) -> str:
        # The server HTML is only a ~200-char preview; the full text
        # comes from the signed protobuf endpoint that only the page's
        # own JS can call, so bodies always take the browser pass.
        raise FallbackToBrowser(
            "Chapter bodies are a signed protobuf fetch in the page JS"
        )

    def download_chapter_body_in_browser(self, chapter: Chapter) -> str:
        # init_executor(ratelimit=1) wraps Scraper calls only; the
        # browser template re-inits the executor without the limiter,
        # so pace browser visits explicitly here.
        time.sleep(1)
        self.visit(chapter.url)
        time.sleep(1)
        deadline = time.monotonic() + _BODY_TIMEOUT
        container: Tag | None = None
        while True:
            soup = self.browser.soup
            container = soup.select_one("div.reading-content div.content")
            if isinstance(container, Tag):
                classes: list[str] | str = container.get("class") or []
                if "pay-1" in classes:
                    raise LockedChapter(f"Chapter is locked: {chapter.url}")
                if "pay-0" in classes and self._body_ready(container):
                    break
            if time.monotonic() >= deadline:
                raise LNException(
                    f"Chapter body did not render within {_BODY_TIMEOUT:.0f}s: {chapter.url}"
                )
            time.sleep(0.5)

        assert container is not None  # noqa: S101 -- narrowed by the loop exit above
        self._prune_container(container)
        body = self.cleaner.extract_contents(container)
        if len(body.strip()) < 100:
            raise LNException(f"Chapter body empty after render: {chapter.url}")
        return body

    @staticmethod
    def _body_ready(container: Tag) -> bool:
        paras = [
            p
            for p in container.find_all("p")
            if "blank" not in (p.get("class") or []) and p.get_text(strip=True)
        ]
        return len(paras) > 3 and len(container.get_text()) > 200

    @staticmethod
    def _prune_container(container: Tag) -> None:
        for bad in container.find_all(
            ["script", "style", "iframe", "form", "button", "nav"]
        ):
            bad.decompose()
        for p in container.find_all("p"):
            if "blank" in (p.get("class") or []) or not p.get_text(strip=True):
                p.decompose()
