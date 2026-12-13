"""Dragon's Heaven (dragonsheaven.com) — Phoenix LiveView site, Korean web novels in English.

- Catalog: ``/catalog`` and ``/catalog/page/N`` until a page has no new novel
  (the full list). ``/top`` repeats the same novels; ``/updates`` lists chapters.
- Novel: ``/novel/<slug>``. JSON-LD ``Book`` block carries title, alternate
  titles, author (Korean name), genres, description, cover and chapter count.
  Translator is the "Translated by" heading; status is the "Status" eyebrow.
- Chapters: ``a.group`` rows with ``href=/novel/<slug>/<n>``. The list is server
  rendered in pages via ``?from=<n>`` (LiveView "Show more" is a plain link).
- Paywall: early-access chapters show ``free in N`` or ``Early N`` in their row.
  Those rows are skipped before download and counted in the log. A body check
  backs this up: a locked chapter body is short and says "Early access".
"""

import json
import logging
import re
from typing import Any, cast

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_LOCK_ROW = re.compile(r"free in \d|\bEarly \d", re.IGNORECASE)
_LOCK_BODY = re.compile(r"early access", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_MAX_LIST_PAGES = 10
_MAX_CATALOG_PAGES = 10


class DragonsHeavenCrawler(Crawler):
    base_url = "https://dragonsheaven.com/"
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- listings ------------------------------------------------------ #

    def _novel_links(self, soup: BeautifulSoup) -> list[SearchResult]:
        results, seen = [], set()
        for a in soup.select('a[href^="/novel/"]'):
            href = a.get("href", "")
            m = re.fullmatch(r"/novel/([^/?#]+)", str(href or ""))
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            img = a.select_one("img")
            heading = a.select_one("h3")
            title = heading.get_text(" ", strip=True) if heading else ""
            title = str(
                title
                or (img.get("alt", "") if img else "")
                or m.group(1).replace("-", " ")
                or ""
            )
            info = " · ".join(
                el.get_text(" ", strip=True)
                for el in (
                    a.select_one(".poster-pill"),
                    a.select_one(".poster-chapters"),
                )
                if el is not None
            )
            results.append(
                SearchResult(
                    title=title.strip(),
                    url=self.absolute_url(href),
                    info=info,
                    cover=self.image_url(img) if img else None,
                )
            )
        return results

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}catalog?q={query.replace(' ', '+')}")
        return self._novel_links(soup)[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        found, seen = [], set()
        for page in range(1, _MAX_CATALOG_PAGES + 1):
            url = (
                f"{self.home_url}catalog"
                if page == 1
                else f"{self.home_url}catalog/page/{page}"
            )
            try:
                soup = self.get_soup(url)
            except Exception as e:
                if getattr(getattr(e, "response", None), "status_code", None) in (
                    404,
                    410,
                ):
                    break
                raise
            new = [r for r in self._novel_links(soup) if r.url not in seen]
            if not new:
                break
            for r in new:
                seen.add(r.url)
                found.append(r)
            if len(found) >= offset + limit:
                break
        return found[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        data = self._json_ld_book(soup)
        h1 = soup.select_one("h1")
        self.novel_title = (
            data.get("name") or (h1.get_text(" ", strip=True) if h1 else "")
        ).strip()
        if not self.novel_title:
            raise LNException(f"Not a Dragon's Heaven novel page: {self.novel_url}")

        self.novel_cover = data.get("image") or None
        # JSON-LD's description is cut to ~300 chars with "…" on some novels. The
        # page's Description block holds the full text; fall back to JSON-LD.
        blurb = None
        head = soup.find("h3", string=re.compile(r"^\s*Description\s*$"))
        prose = head.find_next("div", class_="prose") if head is not None else None
        if prose is not None:
            paras = [" ".join(p.stripped_strings) for p in prose.find_all("p")]
            paras = [x for x in paras if x]
            blurb = "\n\n".join(paras) or prose.get_text(" ", strip=True) or None
        self.novel_synopsis = blurb or data.get("description") or None
        self.novel_tags = list(dict.fromkeys(data.get("genre") or []))
        self.novel_tags += [
            a.get_text(" ", strip=True) for a in soup.select('a[href^="/catalog?tag="]')
        ]
        self.novel_tags = list(dict.fromkeys(self.novel_tags))

        author = data.get("author")
        if isinstance(author, dict) and author.get("name"):
            self.novel_author = author["name"]

        alt = data.get("alternateName")
        if isinstance(alt, str):
            alt = [alt]
        if alt:
            self.alternative_titles = list(dict.fromkeys(alt))

        for label in soup.find_all(string=re.compile(r"^\s*Translated by\s*$")):
            sib = cast(Tag, label.find_parent()).find_next_sibling()
            name = sib.get_text(" ", strip=True) if sib else ""
            if name:
                self.translators = [name]
                break

        status_label = cast(Tag, soup.find(string=re.compile(r"^\s*Status\s*$")))
        assert status_label is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if status_label is not None:
            link = cast(Tag, status_label.find_parent()).find_next_sibling()
            text = link.get_text(" ", strip=True).lower() if link else ""
            self.status = _STATUS.get(text, NovelStatus.unknown)

        age = soup.find(string=re.compile(r"^\s*Age rating\s*$"))
        if age is not None:
            nxt = next(
                (s.strip() for s in age.find_all_next(string=True) if s.strip()), ""
            )
            if nxt.startswith("18"):
                self.is_adult = True

        self._read_chapters()

    def _json_ld_book(self, soup: BeautifulSoup) -> dict[str, Any]:
        for sc in soup.select('script[type="application/ld+json"]'):
            raw = sc.string or sc.get_text() or ""
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict) and item.get("@type") == "Book":
                    return item
        return {}

    def _chapter_rows(self, soup: BeautifulSoup, slug_path: str) -> list[Tag]:
        rows: list[Any] = []
        for a in soup.select(f'a.group[href^="{slug_path}/"]'):
            if re.search(r"/\d+$", str(a.get("href", "") or "")):
                rows.append(a)
        return rows

    def _read_chapters(self) -> None:
        base = self.novel_url.split("?")[0].rstrip("/")
        slug_path = "/novel/" + base.rsplit("/novel/", 1)[-1]
        found: dict[int, Tag] = {}
        for page in range(_MAX_LIST_PAGES):
            url = base if page == 0 else f"{base}?from={page * 100}"
            rows = self._chapter_rows(self.get_soup(url), slug_path)
            new = 0
            for a in rows:
                number = int(str(a["href"]).rsplit("/", 1)[1])
                if number not in found:
                    found[number] = a
                    new += 1
            if new == 0:
                break

        locked = 0
        for number in sorted(found):
            a = found[number]
            text = a.get_text(" ", strip=True)
            if _LOCK_ROW.search(text):
                locked += 1
                continue
            title_el = a.select_one("span.block.truncate")
            title = (title_el.get_text(" ", strip=True) if title_el else "").strip()
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=self.absolute_url(a["href"]),
                    title=title or f"Chapter {number}",
                )
            )
        if locked:
            logger.info(
                "Skipped %d early-access (locked) chapter(s) of %s",
                locked,
                self.novel_url,
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        article = soup.select_one("div.reader article") or soup.select_one("article")
        if article is None:
            raise LNException(f"No chapter body at {chapter.url}")
        text = article.get_text(" ", strip=True)
        if len(text) < 1500 and _LOCK_BODY.search(text):
            raise LockedChapter(f"Early-access chapter is locked: {chapter.url}")
        # The article also holds the reactions, "Report this chapter" link and the
        # comments widget. Only #reader-body is the chapter text.
        body = article.select_one("#reader-body") or article
        # System-message lists (<ul><li>) sit between paragraphs; the cleaner wraps
        # them in a <p>, which leaves an empty <p> once reparsed. Make each item a
        # paragraph instead, then drop any <p> that is empty.
        for lst in body.find_all(["ul", "ol"]):
            for li in lst.find_all("li"):
                li.name = "p"
            lst.unwrap()
        for p in body.find_all("p"):
            if not p.get_text(strip=True) and not p.find("img"):
                p.decompose()
        return self.cleaner.extract_contents(body)
