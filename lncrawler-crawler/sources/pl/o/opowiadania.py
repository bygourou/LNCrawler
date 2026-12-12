# -*- coding: utf-8 -*-
"""opowiadania.pl — Polish original short stories and serialized fiction.

Server-rendered Next.js app. The catalogue lives at ``/katalog``: ``?q=`` returns
the first 24 hits of a search, and ``?porcje=N`` returns the first N x 24 texts of
the ranking (cumulative: each step adds 24). Each text has a description page at
``/opowiadania/<slug>`` and a reader at ``/czytaj/<slug>``. Reader pages embed
the story metadata in JSON-LD and render the text inside ``.reader-copy``.

Access
------
Anonymous readers only get the first 50% of each text, so the source is
login-gated. Logged-in free accounts read texts up to about 3000 characters in
full. Longer texts draw from a small monthly pool of full reads; once the pool
is used up (or for texts that need a paid plan) the reader renders a paywall
(``aside.paywall`` / ``.reader-ending--preview``) instead of the full text.
Locked texts are skipped and counted in the log.

Login
-----
``GET /api/session/csrf`` returns ``{"csrfToken": ...}``; ``POST
/api/session/login`` (JSON ``{"email", "password"}``, header ``X-CSRF-Token``)
returns ``{"user": {...}}`` and sets the session cookie. Accounts do not need
email verification to log in. Credentials come from
``LNCRAWL_OPOWIADANIA_USERNAME`` (the account e-mail address) and
``LNCRAWL_OPOWIADANIA_PASSWORD``.
"""

import json
import logging
import os
from typing import List, Optional, Tuple
from urllib.parse import quote, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, SearchResult

logger = logging.getLogger(__name__)


class OpowiadaniaCrawler(Crawler):
    base_url = "https://opowiadania.pl/"
    login_required = True

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._logged_in = False

    def _ensure_login(self) -> None:
        # Tools such as qc_source.py call the entry points without calling login(),
        # so log in lazily from the environment before the first request.
        if self._logged_in:
            return
        username, password = self.get_credentials()
        if not (username and password):
            raise LNException(
                "opowiadania.pl needs an account: set LNCRAWL_OPOWIADANIA_USERNAME "
                "and LNCRAWL_OPOWIADANIA_PASSWORD"
            )
        self.login(username, password)

    # -- auth ---------------------------------------------------------- #

    def get_credentials(self) -> Tuple[str, str]:
        return (
            os.getenv("LNCRAWL_OPOWIADANIA_USERNAME", ""),
            os.getenv("LNCRAWL_OPOWIADANIA_PASSWORD", ""),
        )

    def login(self, email: str, password: str) -> None:
        if not email or not password:
            raise LNException("Missing opowiadania.pl credentials")
        csrf = (self.get_json(f"{self.home_url}api/session/csrf") or {}).get(
            "csrfToken", ""
        )
        if not csrf:
            raise LNException("opowiadania.pl: no CSRF token from /api/session/csrf")
        response = self.post_response(
            f"{self.home_url}api/session/login",
            json={"email": email, "password": password},
            headers={"X-CSRF-Token": csrf, "Referer": f"{self.home_url}zaloguj"},
        )
        try:
            data = response.json()
        except ValueError, TypeError:
            data = {}
        user = data.get("user") if isinstance(data, dict) else None
        if response.status_code != 200 or not isinstance(user, dict):
            message = data.get("message") if isinstance(data, dict) else None
            raise LNException(
                f"opowiadania.pl login failed (HTTP {response.status_code}): {message or 'no session'}"
            )
        self._logged_in = True
        logger.info(
            "Logged in to opowiadania.pl as %s", user.get("displayName") or "user"
        )

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _slug(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("czytaj", "opowiadania"):
            return parts[1]
        return parts[-1] if parts else ""

    @staticmethod
    def _ld_json(soup: BeautifulSoup, kind: str) -> dict:
        for tag in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(tag.string or "")
            except TypeError, ValueError:
                continue
            if isinstance(data, dict) and data.get("@type") == kind:
                return data
        return {}

    @staticmethod
    def _is_locked(soup: BeautifulSoup) -> bool:
        return isinstance(soup.select_one("aside.paywall"), Tag) or isinstance(
            soup.select_one(".reader-ending--preview"), Tag
        )

    def _search_result(self, card: Tag) -> Optional[SearchResult]:
        link = card.select_one("h3.story-cover__title a[href]")
        if not isinstance(link, Tag) or not link.get("href"):
            return None
        author = card.select_one(".story-cover__author")
        meta = card.select_one(".story-cover__meta")
        info = " | ".join(
            part.get_text(" ", strip=True)
            for part in (author, meta)
            if isinstance(part, Tag)
        )
        return SearchResult(
            title=link.get("title") or link.get_text(" ", strip=True),
            url=self.absolute_url(link["href"]),
            info=info or None,
        )

    # -- search / browse ---------------------------------------------- #

    def search_novel(self, query: str) -> List[SearchResult]:
        # One page only: the search serves 24 hits, and the core keeps 50 per source.
        self._ensure_login()
        soup = self.get_soup(f"{self.home_url}katalog?q={quote(query)}")
        results = [self._search_result(c) for c in soup.select(".story-cover")]
        return [r for r in results if r is not None]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> List[SearchResult]:
        self._ensure_login()
        results: List[SearchResult] = []
        seen = set()
        page = 1
        while len(results) < offset + limit:
            soup = self.get_soup(f"{self.home_url}katalog?sort=ranking&porcje={page}")
            cards = soup.select(".story-cover")
            if not cards:
                break
            added = 0
            for card in cards:
                item = self._search_result(card)
                if item is None or item.url in seen:
                    continue
                seen.add(item.url)
                results.append(item)
                added += 1
            if added == 0:
                break
            page += 1
            if page > 500:
                break
        return results[offset : offset + limit]

    # -- novel info ---------------------------------------------------- #

    def read_novel_info(self) -> None:
        self._ensure_login()
        slug = self._slug(self.novel_url)
        if not slug:
            raise LNException(f"Cannot determine story slug from {self.novel_url!r}")
        reader_url = f"{self.home_url}czytaj/{slug}"
        soup = self.get_soup(reader_url)
        self.novel_url = reader_url

        if self._is_locked(soup):
            # One text is one chapter: a locked text leaves nothing to download.
            logger.warning(
                "Locked for this account (paid or monthly full-read pool used up): %s",
                slug,
            )
            raise LockedChapter(
                f"opowiadania.pl text {slug!r} is locked for this account"
            )

        article = self._ld_json(soup, "Article")
        self.novel_title = article.get("headline") or ""
        if not self.novel_title:
            heading = soup.select_one("article.reader-paper h1")
            if isinstance(heading, Tag):
                self.novel_title = heading.get_text(" ", strip=True)
        self.novel_synopsis = article.get("description") or ""

        author = article.get("author") or {}
        self.novel_author = author.get("name", "") if isinstance(author, dict) else ""
        if not self.novel_author:
            byline = soup.select_one(".reader-byline a[href^='/autorzy/']")
            if isinstance(byline, Tag):
                self.novel_author = byline.get_text(" ", strip=True)

        genres: List[str] = []
        breadcrumbs = self._ld_json(soup, "BreadcrumbList")
        for entry in breadcrumbs.get("itemListElement") or []:
            name = (entry.get("name") or "").strip()
            if entry.get("position") == 3 and name:
                genres.append(name)
        if not genres:
            eyebrow = soup.select_one(".reader-heading .eyebrow")
            if isinstance(eyebrow, Tag):
                # "Poezja · Filozofia · 1 min czytania": genres, then reading time
                parts = eyebrow.get_text(" ", strip=True).split("·")
                genres.extend(
                    part.strip()
                    for part in parts
                    if part.strip() and "czytania" not in part
                )
        self.novel_tags = genres

        self.chapters = [
            Chapter(
                id=1,
                title=self.novel_title or "Story",
                url=reader_url,
            )
        ]

    # -- chapter body -------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        self._ensure_login()
        soup = self.get_soup(chapter.url)
        # The monthly pool can run out after read_novel_info: the reader then shows
        # a preview, which must not be stored as the chapter text.
        if self._is_locked(soup):
            raise LNException(
                f"opowiadania.pl text {self._slug(chapter.url)!r} is locked for this account"
            )
        body = soup.select_one("article.reader-paper .reader-copy")
        if not isinstance(body, Tag):
            raise LNException(f"opowiadania.pl: no reader text at {chapter.url}")
        text = self.cleaner.extract_contents(body)
        if not text.strip():
            raise LNException(f"opowiadania.pl: empty reader text at {chapter.url}")
        return text
