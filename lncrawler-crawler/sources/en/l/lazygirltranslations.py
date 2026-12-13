"""lazygirltranslations.com (Lazy Girl Translations) — human English translations of BL / danmei web novels.

WordPress site with a novel theme. All novels are "Web Novel" / "Chinese Novel" type; no manga or
non-novel categories are in the catalog.

- Discovery: the A–Z index ``/az-lists/?show=<letter>`` (paginated with ``/az-lists/page/N/``)
  lists every novel as an ``article.maindet`` linking to ``/series/<slug>/``. Nothing is
  hard-coded: the catalog is built from that index, cached on disk (``warm_catalog``), and
  search and browse read the cache only.
- Metadata: each ``/series/<slug>/`` page holds the author, type, status, genres, synopsis,
  cover and the chapter list (``.eplister``) in reading order. Lists labelled ``Vol. N Ch. M``
  are grouped into volumes; others are a single volume.
- Chapter bodies: the chapter post's ``.entry-content``, with ad slots, scripts and the
  site-wide support / Previous–Next chapter lines removed.
- Login: none. Chapters are public; no lock markers were found on the TOC or in bodies.
"""

import logging
import random
import re
import time
from datetime import timedelta
from html import unescape
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Comment, ResultSet, Tag

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_CATALOG_KEY = "lazygirltranslations_novels"
_LETTERS = ["0-9"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]
_MAX_LETTER_PAGES = 20
# The index held 122 novels when written; far fewer means it did not load fully.
_MIN_NOVELS = 60
_MAX_RESULTS = 50

_SERIES_RE = re.compile(r"/series/([^/?#]+)/?")
_CH_COUNT_RE = re.compile(r"\bCh\.\s*(\d+)\b")
_VOL_RE = re.compile(r"\bVol\.?\s*(\d+)\b", re.IGNORECASE)
# Site-wide support blocks added to chapter ends (Patreon / Ko-fi / PayPal calls to action).
_PROMO_RE = re.compile(
    r"patreon|ko-?fi|paypal|early access|support the translator|donat|"
    r"unlocks? up to \d+ chapters|show (?:your )?(?:support|appreciation)|"
    r"if you (?:enjoy|like) this (?:novel|story)",
    re.IGNORECASE,
)
# "< Previous Chapter < Table of Contents > Next Chapter >" lines.
_NAV_RE = re.compile(r"previous chapter|next chapter|table of contents", re.IGNORECASE)
_LOCK_SELECTOR = "[class*=lock], [class*=vip], [class*=premium]"
_REMOVE_CSS = (
    "script, style, iframe, form, ins, .sharedaddy, .sd-sharing, "
    "#jp-post-flair, .post-navigation, .wp-block-post-navigation, "
    ".comments-area, [id^=ezoic], [data-placement-location]"
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(text or "").replace("\xa0", " ")).strip()


def _trim_edges(body: Tag) -> None:
    """Drop empty paragraphs and rules left at the start or end of a body."""

    def empty(el: Tag) -> bool:
        return el.name == "hr" or (
            el.name == "p" and not el.get_text(strip=True) and el.find("img") is None
        )

    def pick_last(k: ResultSet[Tag]) -> list[Tag]:
        return list(k[-1:])

    def pick_first(k: ResultSet[Tag]) -> list[Tag]:
        return list(k[:1])

    for pick in (pick_last, pick_first):
        while True:
            kids = body.find_all(recursive=False)
            edge = pick(kids)
            if not edge or not empty(edge[0]):
                break
            edge[0].decompose()


class LazyGirlTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://lazygirltranslations.com/"]
    language = "en"

    # -- helpers ------------------------------------------------------- #

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}series/{slug}/"

    def _result(self, rec: dict[str, Any]) -> SearchResult:
        latest = rec.get("latest") or 0
        return SearchResult(
            title=rec["title"],
            url=self._novel_url(rec["slug"]),
            info=f"Latest: Ch. {latest}" if latest else None,
            cover=rec.get("cover"),
        )

    def _catalog_record(self, art: Tag) -> dict[str, Any] | None:
        link = art.select_one("a[href*='/series/']")
        if link is None:
            return None
        m = _SERIES_RE.search(str(link["href"]))
        heading = art.select_one("h2")
        title = _clean(
            str(heading.get_text(" ") if heading else link.get("title", "") or "")
        )
        if m is None or not title:
            return None
        counts = _CH_COUNT_RE.findall(art.get_text(" ", strip=True))
        img = art.select_one("img")
        return {
            "slug": m.group(1),
            "title": title,
            "cover": self.image_url(img) if img is not None else None,
            "latest": int(counts[-1]) if counts else 0,
        }

    def _download_catalog(self) -> list[dict[str, Any]]:
        novels: dict[str, Any] = {}
        first = True
        for letter in _LETTERS:
            for page in range(1, _MAX_LETTER_PAGES + 1):
                if not first:
                    time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
                first = False
                path = "" if page == 1 else f"page/{page}/"
                soup = self.get_soup(f"{self.home_url}az-lists/{path}?show={letter}")
                if soup.title and "Just a moment" in soup.title.get_text():
                    raise LNException(
                        f"A–Z index page {letter}/{page} is a challenge page"
                    )
                arts = soup.select("article.maindet")
                new = 0
                for art in arts:
                    rec = self._catalog_record(art)
                    if rec and rec["slug"] not in novels:
                        novels[rec["slug"]] = rec
                        new += 1
                if not arts or new == 0:
                    break
        if len(novels) < _MIN_NOVELS:
            raise LNException(
                f"A–Z index is incomplete: {len(novels)} novels found, expected at least {_MIN_NOVELS}"
            )
        return list(novels.values())

    def _fetch_catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            _CATALOG_KEY,
            self._download_catalog,
            ttl=timedelta(days=7),
            min_interval=timedelta(hours=1),
            build=build,
        )

    def warm_catalog(self) -> int:
        return len(self._fetch_catalog(build=True))

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: list[SearchResult] = []
        for rec in self._fetch_catalog():
            if all(t in rec["title"].lower() for t in terms):
                results.append(self._result(rec))
            if len(results) >= _MAX_RESULTS:
                break
        return results

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # No ranking on the site: most recent chapter number first, then by title.
        novels = sorted(
            self._fetch_catalog(),
            key=lambda r: (-(r.get("latest") or 0), r["title"].lower()),
        )
        return [self._result(r) for r in novels[offset : offset + limit]]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)

        title = soup.select_one("h1.entry-title") or soup.select_one("h1")
        self.novel_title = _clean(title.get_text(" ")) if title else ""
        if not self.novel_title:
            raise LNException(f"No novel title on {self.novel_url}")

        cover = soup.select_one(".sertothumb img")
        if cover is not None:
            self.novel_cover = self.image_url(cover)

        authors: list[str] = []
        for row in soup.select(".sertoauth .serl"):
            label = row.select_one(".sername")
            value = row.select_one(".serval")
            if label is None or value is None:
                continue
            name = _clean(label.get_text(" "))
            if name == "Author":
                names = [_clean(a.get_text(" ")) for a in value.select("a")]
                if not names:
                    names = [_clean(value.get_text(" "))]
                authors.extend(n for n in names if n)
            elif name == "Type":
                self.novel_edition = re.sub(r"\s+,", ",", _clean(value.get_text(" ")))
        self.novel_author = ", ".join(dict.fromkeys(authors))

        status = soup.select_one(".sertostat")
        if status is not None:
            self.status = (
                parse_status(_clean(status.get_text(" ")).lower())
                or NovelStatus.unknown
            )

        synopsis = soup.select_one(".sersys")
        if synopsis is not None:
            paragraphs = [_clean(p.get_text(" ")) for p in synopsis.find_all("p")]
            if not any(paragraphs):
                paragraphs = [_clean(synopsis.get_text(" "))]
            self.novel_synopsis = "\n".join(p for p in paragraphs if p)

        tags = [_clean(a.get_text(" ")) for a in soup.select(".sertogenre a")]
        self.novel_tags = list(dict.fromkeys(t for t in tags if t))

        self._read_chapters(soup)

    def _read_chapters(self, soup: BeautifulSoup) -> None:
        seen = set()
        locked = 0
        current_volume: int | None = None
        for item in soup.select(".eplister li"):
            link = item.select_one("a[href]")
            if link is None:
                continue
            url = _clean(str(link["href"]))
            if url in seen:
                continue
            seen.add(url)
            if item.select_one(_LOCK_SELECTOR) is not None:
                locked += 1
                continue

            num = item.select_one(".epl-num")
            num_text = _clean(num.get_text(" ")) if num else ""
            vol_match = _VOL_RE.search(num_text)
            if vol_match:
                current_volume = int(vol_match.group(1))
            title_tag = item.select_one(".epl-title")
            chapter_title = _clean(title_tag.get_text(" ")) if title_tag else ""
            if chapter_title.lower().startswith(self.novel_title.lower()):
                chapter_title = chapter_title[len(self.novel_title) :].strip()

            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=chapter_title,
                    volume=current_volume or 1,
                )
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_title)
        volume_ids = sorted({c.volume for c in self.chapters if c.volume is not None})
        self.volumes = [Volume(id=v, title=f"Volume {v}") for v in volume_ids]
        if not self.chapters:
            logger.warning("No chapters found for %s", self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one(".entry-content")
        if body is None:
            raise LNException(f"No chapter body on {chapter.url}")

        for bad in body.select(_REMOVE_CSS):
            bad.extract()
        # Empty ad placeholders left by the theme.
        for div in body.find_all("div"):
            if not div.get_text(strip=True) and div.find("img") is None:
                div.extract()
        for comment in body.find_all(string=lambda t: isinstance(t, Comment)):
            comment.extract()

        # Site-wide promo and navigation paragraphs. Long paragraphs are translator notes
        # and stay even when they mention Patreon or Ko-fi.
        for p in body.find_all("p"):
            text = _clean(p.get_text(" "))
            if (
                not text
                and p.find("img") is None
                or len(text) <= 500
                and _PROMO_RE.search(text)
                or len(text) <= 200
                and _NAV_RE.search(text)
            ):
                p.decompose()
        _trim_edges(body)

        return self.cleaner.extract_contents(body)
