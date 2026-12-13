"""wuxialover.wordpress.com (Wuxia Lovers), read from its HTML pages.

The blog has been dormant since 2018. Its menu links to a dead domain, so only
its on-site posts and pages are read.

Catalog: the works in the site menu. A work is a menu entry directly under a
top-level menu item (for example the translated or original groups). Teaser
groups, sponsor, donation, recruitment, reading-list and feed pages are not works.
A work with no chapter of its own on the blog is not listed.

Chapters: the same-host links in a work's own page, in page order. Links to
other sites, share and navigation links, uploaded files (PDFs), and archive
pages are not chapters. Off-site chapters are not read.

Translator, editor and proofreader credit lines are removed from the chapter
bodies and recorded, with the genre line, status and cover. Translator notes are
kept. Chapter links that return 404 are skipped. No paywall or password was
found; locked chapters are still skipped.
"""

import logging  # noqa: I001 -- see code
import re
from itertools import pairwise
from collections.abc import Sequence
from typing import Any, ClassVar
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, Volume
from lncrawl.templates.wpcom_html import WPComHTMLTemplate

logger = logging.getLogger(__name__)

_HOST = "wuxialover.wordpress.com"
_HOSTS = frozenset({_HOST})
# Pages that are not works or chapters, matched as whole slug words: sponsor and
# donation pages, recruitment, reading lists, feeds, and glossary or snippet pages.
_NOT_WORK_RE = re.compile(
    r"(?:^|[-/])(?:sponsors?|donations?|patreon|join|recruit\w*|reading-list|recomend\w*|feed|glossary|snippets?)(?=[-/]|$)",
    re.IGNORECASE,
)
# Menu groups of one-episode previews of works: not listed.
_TEASER_GROUP_RE = re.compile(r"\bteasers?\b", re.IGNORECASE)
# WordPress archive, feed and static pages, and uploaded files: not chapters.
_CHROME_RE = re.compile(
    r"^/(?:category|tag|author|page|feed|comments?|wp-|search|wp-content)(?:/|$)"
    r"|/wp-content/|\.(?:pdf|jpe?g|png|gif|zip)$"
    r"|^/(?:about-me|translated-novels|original-stories|original-poems|teasers)/?$"
)
# Share, like and navigation text in a chapter's link list.
_CHROME_TEXT_RE = re.compile(
    r"^\W*(share\b|like\b|like this|previous|next\b|prev\b|loading|older posts|newer posts)",
    re.IGNORECASE,
)
# Translator and editor credit lines: removed from the body and recorded.
_CREDIT_RE = re.compile(
    r"^\W*(?:fan[- ]?)?(?:translat(?:ed|or|ors|ion)|edit(?:ed|or|ors)|proof\s*read|original\s+(?:creation|author|work)|tl|raws?)\s*(?:by|of|:|-|–)",
    re.IGNORECASE,
)
# "Translated by: X" / "Edited by: Y" / "Proofread by: Z", possibly several in one line.
_CREDIT_NAME_RE = re.compile(
    r"(translat(?:ed|or|ors|ion)|edit(?:ed|or|ors)|proof\s*read(?:er)?s?)\s*(?:(?:by\b|:|-|–)\s*)+([^()\n]+?)(?=\s*(?:translat|edit|proof)\w*\s*(?:by|:)|\(|$)",
    re.IGNORECASE,
)
# A chapter number in a title or slug, e.g. "Chapter 12.1", "chapter-4".
_NUM_RE = re.compile(r"(?:chapter|ch|episode)?[\s\-_]*(\d+(?:\.\d+)?)", re.IGNORECASE)
_PROLOGUE_RE = re.compile(r"^\W*(prologue|prelude|intro)\b", re.IGNORECASE)
# Author line on a work's page ("Author : ...", "By <name>"); short, so a sentence is not taken for one.
_AUTHOR_RE = re.compile(
    r"^\W*(?:written\s+)?(?:by|author)\s*:?\s+([^.!?\n]{1,60})$", re.IGNORECASE
)
# Index and nav paragraphs at the foot of a chapter: "| Next ->", "<- Prev | Index".
_NAV_P_RE = re.compile(
    r"^[\W_]*(?:(?:index|table of contents|previous|next|prev)(?:\s+chapter)?\b[\W_]*)+$",
    re.IGNORECASE,
)
# Blog boilerplate paragraphs: share and related blocks, release schedules, donor thank-yous.
_BOILERPLATE_RE = re.compile(
    r"^(?:share this|like this|like loading|related|daily release|release schedule|schedule|donations? (?:for|will))\b"
    r"|^thank you\b[^!?]{0,80}?\bfor (?:your?|ur) (?:donations?|support|sponsor\w*)"
    r"|^(?:please support\b|raws?$|raw source$|table of contents$)",
    re.IGNORECASE,
)
# Genre line closing a synopsis: "(dark, action, romance)".
_GENRE_RE = re.compile(r"\s*\(([^()]+,[^()]+)\)\s*$")
# "Status : 192 Chapters (Complete)" on a work's page.
_STATUS_RE = re.compile(r"^\W*status\s*:\s*(.+)$", re.IGNORECASE)
# A cover hotlinked from NovelUpdates' CDN: that host is never requested.
_NU_URL_RE = re.compile(r"://(?:[^/]+\.)?novelupdates\.com(?:/|$)", re.IGNORECASE)
# The blog's own avatar, which a work without a cover carries as its og:image.
_AVATAR_RE = re.compile(r"://(?:secure\.)?gravatar\.com/", re.IGNORECASE)
# One item of a weekday release-schedule line: "(Mon, Thur, Sun)".
_DAY_RE = re.compile(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?$", re.IGNORECASE)


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


class WuxiaLoverCrawler(WPComHTMLTemplate):
    base_url: ClassVar[str | list[str]] = ["https://wuxialover.wordpress.com/"]
    language = "en"
    novel_index: ClassVar[list[str]] = ["https://wuxialover.wordpress.com/"]
    body_selector = "div.entry-content"
    chapter_link_re = r"/[^/]+/?$"
    title_selectors = ("h1.entry-title", "h1")
    max_pages = 1
    newest_first = False

    # -- URLs ---------------------------------------------------------- #

    def _canon(self, url: str) -> str:
        """Same-host URL without query or fragment, with a trailing slash."""
        p = urlparse(url)
        path = p.path.rstrip("/") + "/"
        return urlunparse(("https", _HOST, path, "", "", ""))

    def _on_blog(self, url: str) -> bool:
        return urlparse(url).netloc in _HOSTS

    def _slug(self, url: str) -> str:
        return (
            urlparse(url)
            .path.rstrip("/")
            .split("/")[-1]
            .replace("-", " ")
            .strip()
            .title()
        )

    def _chapter_href(
        self, href: str | Sequence[str] | None, page_url: str
    ) -> str | None:
        url = self.absolute_url(href or "", page_url)
        p = urlparse(url)
        if p.netloc not in _HOSTS or p.fragment or p.query or not p.path.strip("/"):
            return None
        if _CHROME_RE.search(p.path):
            return None
        return self._canon(url)

    # -- catalog ------------------------------------------------------- #

    def _menu_works(self, soup: BeautifulSoup) -> list[tuple[str, str]]:
        """Menu entries nested under a top-level menu item, excluding non-work pages."""
        works: list[tuple[str, str]] = []
        for top in soup.select("li"):
            if top.find_parent("li") is not None:
                continue  # only top-level items
            head = top.find("a", recursive=False)
            if _TEASER_GROUP_RE.search(_text(head) if head else ""):
                continue
            sub = top.find("ul", recursive=False)
            if sub is None:
                continue
            for li in sub.find_all("li", recursive=False):
                a = li.find("a", recursive=False)
                if a is None or li.find("ul", recursive=False) is not None:
                    continue
                url = self._canon(self.absolute_url(a.get("href", ""), self.home_url))
                if not self._on_blog(url) or urlparse(url).path in ("", "/"):
                    continue
                if _NOT_WORK_RE.search(urlparse(url).path) or _CHROME_RE.search(
                    urlparse(url).path
                ):
                    continue
                title = _text(a)
                if title:
                    works.append((url, title))
        return works

    def _story_chapters(
        self, soup: BeautifulSoup, page_url: str
    ) -> list[tuple[str, str]]:
        """Same-host chapter links of a work's page, in page order."""
        own = self._canon(page_url)
        areas = soup.select(self.body_selector) or soup.select("main") or [soup]
        found, seen = [], set()
        for area in areas:
            for a in area.select("a[href]"):
                text = _text(a)
                if _CHROME_TEXT_RE.search(text):
                    continue
                url = self._chapter_href(a["href"], page_url)
                if not url or url == own or url in seen:
                    continue
                if _NOT_WORK_RE.search(urlparse(url).path):
                    continue
                seen.add(url)
                found.append((url, text or self._slug(url)))
        return found

    def _crawl_novels(self) -> list[dict[str, Any]]:
        page = self.get_soup(self.novel_index[0])
        works = self._menu_works(page)
        if not works:
            raise LNException(f"No work menu on {self.novel_index[0]}")
        rows, titles = [], set()
        for url, title in works:
            key = _norm_title(title)
            if key in titles:
                continue
            try:
                soup = self.get_soup(url)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Could not read %s: %s", url, e)
                continue
            if not self._story_chapters(soup, url):
                logger.info("No chapters on the blog for %s; not listed", url)
                continue
            titles.add(key)
            rows.append({"title": title, "url": url})
        return rows

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        h1 = None
        for sel in self.title_selectors:
            h1 = soup.select_one(sel)
            if h1:
                break
        self.novel_title = _text(h1) if h1 else self._slug(self.novel_url)
        self.status = self._status(soup)
        self.novel_tags = self._genres(soup)
        self.translators, self.editors = self._credits(soup)
        authors = self._authors(soup)
        self.novel_author = ", ".join(authors)
        self.novel_cover = self._cover(soup)

        items = self._in_reading_order(self._story_chapters(soup, self.novel_url))
        if not items:
            raise LNException(f"No chapters on the blog for {self.novel_url}")
        self.novel_synopsis = self._synopsis(soup, items)
        self.chapters = [
            Chapter(id=i, url=u, title=t, volume=1) for i, (u, t) in enumerate(items, 1)
        ]
        self.volumes = [Volume(id=1)]

    def _in_reading_order(self, items: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Keep the page order, unless its chapter numbers run backwards somewhere.

        A page's table of contents can list chapters out of sequence. When every
        chapter has a number (a prologue goes first), sort by that number.
        """

        def num(url: str, text: str) -> float | None:
            m = _NUM_RE.search(text) or _NUM_RE.search(
                urlparse(url).path.rstrip("/").split("/")[-1]
            )
            return float(m.group(1)) if m else None

        keys: list[Any] = []
        for url, text in items:
            if _PROLOGUE_RE.match(text) or _PROLOGUE_RE.search(urlparse(url).path):
                keys.append(-1.0)
            else:
                keys.append(num(url, text))
        if any(k is None for k in keys):
            return items
        if all(a <= b for a, b in pairwise(keys)):
            return items
        return [it for _, it in sorted(zip(keys, items), key=lambda kv: kv[0])]

    def _credits(self, soup: BeautifulSoup) -> tuple[list[str], list[str]]:
        """Translator, editor and proofreader names from the work's page (\"Translated by: ...\")."""
        translators: list[str] = []
        editors: list[str] = []
        body = soup.select_one(self.body_selector) or soup
        for p in body.find_all(["p", "li"]):
            for m in _CREDIT_NAME_RE.finditer(_text(p)):
                names = (
                    editors
                    if m.group(1).lower().startswith(("edit", "proof"))
                    else translators
                )
                for n in re.split(r",|&|\band\b|/", m.group(2)):
                    n = n.strip(" .:-")
                    if n and n not in names and len(n) < 60:
                        names.append(n)
        return translators, editors

    def _cover(self, soup: BeautifulSoup) -> str | None:
        """The work's own cover: never the blog's avatar or a NovelUpdates CDN image.

        A work with no cover carries the blog avatar as its og:image. A few covers are
        hotlinked from NovelUpdates; WordPress' image proxy holds the same picture under
        the blog's own CDN, so that copy is used instead.
        """
        og_image = soup.select_one("meta[property='og:image']")
        cover = None
        if og_image and og_image.get("content"):
            cover = self.absolute_url(og_image["content"], self.novel_url)
        if cover and _AVATAR_RE.search(cover):
            return None
        if not cover or not _NU_URL_RE.search(cover):
            return cover
        body = soup.select_one(self.body_selector) or soup
        img = body.select_one("img")
        proxy = self.image_url(img, self.novel_url) if img is not None else None
        return proxy if proxy and not _NU_URL_RE.search(proxy) else None

    def _status(self, soup: BeautifulSoup) -> NovelStatus:
        body = soup.select_one(self.body_selector) or soup
        for p in body.find_all("p"):
            m = _STATUS_RE.match(_text(p))
            if not m:
                continue
            v = m.group(1).lower()
            if re.search(r"\bcompleted?\b", v):
                return NovelStatus.completed
            if re.search(r"\bon[- ]?going\b", v):
                return NovelStatus.ongoing
            if re.search(r"\bhiatus\b", v):
                return NovelStatus.hiatus
            if re.search(r"\bdropped\b|\bcancell?ed\b", v):
                return NovelStatus.cancelled
        return NovelStatus.unknown

    def _genres(self, soup: BeautifulSoup) -> list[str]:
        body = soup.select_one(self.body_selector) or soup
        for p in body.find_all("p"):
            m = _GENRE_RE.search(_text(p))
            if not m:
                continue
            items = [t.strip() for t in m.group(1).split(",") if t.strip()]
            if items:
                # "(Related genres: Action, ...)": the label is not a genre.
                items[0] = re.sub(
                    r"^\W*(?:related\s+)?(?:genres?|tags?)\s*:\s*",
                    "",
                    items[0],
                    flags=re.IGNORECASE,
                )
            # A weekday list is a release schedule and a long aside is prose, not genres.
            if (
                items
                and items[0]
                and len(m.group(1)) <= 120
                and not all(_DAY_RE.match(t) for t in items)
            ):
                return items
        return []

    def _authors(self, soup: BeautifulSoup) -> list[str]:
        body = soup.select_one(self.body_selector) or soup
        for p in body.find_all("p", limit=6):
            m = _AUTHOR_RE.match(_text(p))
            if m:
                return [
                    n.strip() for n in re.split(r",|&| and ", m.group(1)) if n.strip()
                ]
        return []

    def _synopsis(self, soup: BeautifulSoup, items: list[tuple[str, str]]) -> str:
        """Paragraphs of the work's page before its first chapter link, minus credit and boilerplate lines."""
        body = soup.select_one(self.body_selector)
        if body is None:
            return ""
        chapter_urls = {u for u, _ in items}
        out: list[str] = []
        started = False
        paras = body.find_all("p")
        # Start after a "Summary" / "Synopsis" label when the page has one (skips a release schedule).
        has_label = any(
            re.match(r"^\W*(summary|synopsis|description)\W*$", _text(p), re.IGNORECASE)
            for p in paras
        )
        for p in paras:
            if any(
                self._chapter_href(a["href"], self.novel_url) in chapter_urls
                for a in p.select("a[href]")
            ):
                break
            text = _GENRE_RE.sub("", _text(p)).strip()
            if has_label and not started:
                started = bool(
                    re.match(
                        r"^\W*(summary|synopsis|description)\W*$", text, re.IGNORECASE
                    )
                )
                continue
            if (
                not text
                or _norm_title(text) == _norm_title(self.novel_title or "")
                or _CREDIT_RE.match(text)
                or _AUTHOR_RE.match(text)
                or _STATUS_RE.match(text)
                or _BOILERPLATE_RE.match(text)
                or _CHROME_TEXT_RE.match(text)
            ):
                continue
            out.append(text)
        return "\n".join(out)

    # -- body ---------------------------------------------------------- #

    def _same_heading(self, text: str, chapter: Chapter) -> bool:
        """True when a body's first line is this chapter's title ("Chapter 4: The First Layer" for "Chapter 4")."""
        if len(text) > 120:
            return False
        if _norm_title(text) == _norm_title(chapter.title or ""):
            return True
        m = re.match(r"^\W*chapter\s+(\d+(?:\.\d+)?)\b", text, re.IGNORECASE)
        n = _NUM_RE.search(chapter.title or "")
        return bool(m and n and m.group(1) == n.group(1))

    def download_chapter_body(self, chapter: Chapter) -> str:
        try:
            soup = self.get_soup(chapter.url)
        except Exception as e:
            if getattr(getattr(e, "response", None), "status_code", None) in (404, 410):
                # Dead link in the work's list. The core drops LockedChapter chapters, so it is used here.
                raise LockedChapter(f"Chapter page not found: {chapter.url}") from e
            raise
        if soup.select_one("form.post-password-form"):
            raise LockedChapter(f"Locked chapter (password): {chapter.url}")
        body = soup.select_one(self.body_selector) or soup.select_one(
            "article .entry-content"
        )
        if body is None:
            raise LNException(f"No post body at {chapter.url}")
        self._strip_chrome(body)
        for p in body.find_all("p"):
            text = _text(p)
            if (
                _CREDIT_RE.match(text)
                or _BOILERPLATE_RE.match(text)
                or _NAV_P_RE.match(text)
            ):
                p.decompose()
        # The downloader adds the chapter title as a heading: drop a copy at the top of the body.
        first = next(
            (el for el in body.find_all(["p", "h1", "h2", "h3", "h4"]) if _text(el)),
            None,
        )
        if first is not None and self._same_heading(_text(first), chapter):
            first.decompose()
        elif first is not None:
            # Heading and text in one paragraph, split by a line break: drop the heading line only.
            line: list[Any] = []
            for node in first.children:
                if getattr(node, "name", None) == "br":
                    break
                line.append(node)
            head = " ".join(
                (
                    n.get_text(" ", strip=True)
                    if hasattr(n, "get_text")
                    else str(n).strip()
                )
                for n in line
            ).strip()
            if line and self._same_heading(head, chapter):
                for n in line:
                    n.extract()
                br = first.find("br")
                if br is not None:
                    br.extract()
        return self.cleaner.extract_contents(body)
