"""fuyuneko.org (Fuyu Neko's Translations) — English translations of Chinese web novels.

Squarespace site. Chapters are blog items: ``?format=json`` on a collection
returns ``items`` (``fullUrl``, ``title``) and ``pagination`` (``nextPageUrl``,
three to five items per page). Several collections hold chapters, and one
novel's chapters can sit in more than one of them. Collections that return no
items (the per-novel TOC pages) are skipped. Collections are discovered from
the site navigation on ``/work``.

A novel is one TOC page. The TOC pages are the project cards on ``/work``
(``div.project[data-url]``) and the teaser pages in its navigation
(``li.page-collection``). A chapter linked from a TOC page belongs to that
novel. A chapter that no TOC links to is attached to the TOC whose novel name
matches its name (see ``_score``). A chapter that matches no TOC, or matches
two equally, is grouped by its title ("<Novel> - Ch N", "<Novel> Ch N",
"<Novel> - Extra N"). Other items (teasers, cast lists) are not chapters.

Metadata from the TOC page (or its ``/work`` card when the TOC page has none):
title, alternative name, translator (the "Translator:" field), cover (first
image on the TOC page, else the card image) and the summary as synopsis. The
site shows no author for these novels, so the author is left empty.

Catalog: built once by ``warm_catalog`` (see ``lncrawl.core.catalog_cache``);
search and browse read the cache only. The novel URL is its first chapter.

Translator: the first body line ("Title: ... Translator: <name>") is recorded as
the translator and removed from the body. Trailing navigation ("Previous |
Table of Contents | ...") is removed. Translator notes are kept.

No machine-translation disclosure was found, and sampled chapters read as
human translation. No paywall or locked chapter was seen in sampled chapters;
locked chapters are not detected. Chapters hosted off-site are not read.
"""

import html
import logging
import random
import re
import time
from datetime import timedelta
from typing import Any, ClassVar
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core.catalog_cache import cached_catalog
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_BASE = "https://www.fuyuneko.org"
_MAX_PAGES = 400  # item pages per collection
_MIN_ITEMS = 50  # a catalog with fewer items is treated as a failed build
_MAX_RESULTS = 50

# "<Novel> - Ch 232", "Wu Gate Ch 33.2", "OOC Villainess - Extra 12 (End)"
_CHAPTER_RE = re.compile(
    r"^(?P<name>.*?)\s*(?:-\s*)?\b(?P<kind>Ch(?:apter)?\.?|Extra)\s*(?P<num>\d+(?:\.\d+)?)\b\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
_TRANSLATOR_RE = re.compile(r"Translator:\s*(.+)$", re.IGNORECASE)
_FIELD_TRANSLATOR_RE = re.compile(
    r"Translator:\s*\|?\s*(.+?)\s*(?=\||Summary:|Alternative Name:|Click here|$)",
    re.IGNORECASE,
)
_FIELD_ALT_RE = re.compile(
    r"Alternative Name:\s*\|?\s*(.+?)\s*(?=\||Translator:|Summary:|Click here|$)",
    re.IGNORECASE,
)
_NAV_RE = re.compile(r"Table of Contents|Previous\s*\|", re.IGNORECASE)
_SLUG_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9-]*)/?$")
_NOT_COLLECTIONS = {"work", "search", "index"}


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def _slug(href: str) -> str:
    """Collection/TOC slug of a site-relative or absolute link, or ''."""
    href = str(href or "").split("?")[0].split("#")[0]
    href = href.removeprefix(_BASE)
    m = _SLUG_RE.match(href)
    if m and m.group(1) not in _NOT_COLLECTIONS:
        return m.group(1)
    return ""


def _norm(name: str) -> str:
    """Generic name key: casefolded, letters only, single spaces."""
    s = str(name or "").replace("’", "'").casefold()
    return re.sub(r"[\W\d_]+", " ", s).strip()


def _score(name: str, cand: str) -> int:
    """How well a chapter's name key matches one candidate name of a TOC."""
    if not name or not cand:
        return 0
    if name == cand:
        return 3
    n, c = name.split(), cand.split()
    if c[: len(n)] == n or n[: len(c)] == c:
        return 2  # shared leading words
    if len(name) >= 6 and f" {name} " in f" {cand} ":
        return 1  # the name is a run of words inside the TOC title
    return 0


def _fields(text: str) -> tuple[str, str]:
    """(translator, alternative name) from a "Field: value | ..." text."""
    tm = _FIELD_TRANSLATOR_RE.search(text)
    am = _FIELD_ALT_RE.search(text)
    tr = tm.group(1).strip() if tm else ""
    alt = am.group(1).strip() if am else ""
    if len(tr) > 40 or "http" in tr:
        tr = ""
    if len(alt) > 200 or "http" in alt:
        alt = ""
    return tr, alt


class FuyunekoCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://www.fuyuneko.org/",
        "https://fuyuneko.org/",
    ]
    language = "en"

    # -- catalog ------------------------------------------------------- #

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def warm_catalog(self) -> int:
        return len(self._catalog(build=True))

    def _catalog(self, build: bool = False) -> list[dict[str, Any]]:
        return cached_catalog(
            "fuyuneko_novels",
            self._download_catalog,
            ttl=timedelta(days=7),
            build=build,
        )

    def _collections(self, work: BeautifulSoup) -> list[str]:
        slugs: list[str] = []
        for a in work.select("a[href]"):
            slug = _slug(str(a["href"]))
            if slug and slug not in slugs:
                slugs.append(slug)
        if not slugs:
            raise LNException("No collections found in the site navigation")
        return slugs

    def _toc_cards(self, work: BeautifulSoup) -> list[dict[str, Any]]:
        """TOC pages named on /work: project cards and teaser pages."""
        tocs: dict[str, dict[str, Any]] = {}
        for card in work.select("div.project[data-url]"):
            slug = _slug(str(card.get("data-url") or ""))
            if not slug or slug in tocs:
                continue
            desc = card.select_one(".project-description")
            tocs[slug] = {
                "slug": slug,
                "card_text": " | ".join(desc.stripped_strings) if desc else "",
                "card_cover": self.image_url(card.select_one("img")),
            }
        for li in work.select("li.page-collection a[href]"):
            slug = _slug(str(li["href"]))
            if slug and slug not in tocs:
                tocs[slug] = {"slug": slug, "card_text": "", "card_cover": None}
        return list(tocs.values())

    def _walk(self, slug: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        path: str | None = f"/{slug}?format=json"
        for page in range(1, _MAX_PAGES + 1):
            if page > 1:
                time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            data = self.get_json(_BASE + (path or ""))
            batch = [x for x in (data.get("items") or []) if isinstance(x, dict)]
            items.extend(batch)
            pg = data.get("pagination") or {}
            nxt = pg.get("nextPageUrl")
            if not batch or not pg.get("nextPage") or not nxt:
                break
            path = nxt + ("&" if "?" in nxt else "?") + "format=json"
        else:
            logger.warning(
                "Collection %s exceeds %d pages; list truncated", slug, _MAX_PAGES
            )
        return items

    def _items(self, slugs: list[str]) -> tuple[int, list[dict[str, Any]]]:
        """Every chapter post: name, key, number, label, url."""
        out: list[dict[str, Any]] = []
        seen_urls = set()
        seen_keys = set()
        total = 0
        for slug in slugs:
            for item in self._walk(slug):
                total += 1
                title = str(item.get("title") or "").strip()
                full = str(item.get("fullUrl") or "")
                m = _CHAPTER_RE.match(title)
                if not m or not full:
                    continue
                url = self.absolute_url(full)
                name = re.sub(r"[‘’]", "'", m.group("name")).strip()
                if not name or url in seen_urls:
                    continue
                num = m.group("num")
                rest = m.group("rest").strip()
                key = name.casefold()
                if (key, num, rest) in seen_keys:
                    continue
                seen_urls.add(url)
                seen_keys.add((key, num, rest))
                word = "Extra" if m.group("kind").lower() == "extra" else "Chapter"
                label = f"{word} {num}" + (f" {rest}" if rest else "")
                out.append(
                    {
                        "name": name,
                        "key": _norm(name),
                        "num": float(num),
                        "label": label,
                        "url": url,
                        "path": _path(url),
                    }
                )
        return total, out

    def _load_tocs(
        self, cards: list[dict[str, Any]], items: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Fetch each TOC page: its title, metadata and the chapters it links."""
        by_path = {it["path"]: it for it in items}
        claimed = set()
        tocs: list[dict[str, Any]] = []
        for card in cards:
            slug = card["slug"]
            try:
                soup = self.get_soup(f"{_BASE}/{slug}")
            except Exception as e:  # a TOC that cannot be read is skipped  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.info("TOC page /%s unavailable: %s", slug, e)
                continue
            linked: list[Any] = []
            for a in soup.select("a[href]"):
                it = by_path.get(_path(self.absolute_url(a["href"])))
                if it and it["path"] not in claimed:
                    claimed.add(it["path"])
                    linked.append(it)
            og_t = soup.select_one('meta[property="og:title"]')
            title = str(og_t.get("content") or "") if og_t else ""
            title = re.split(r"\s+—\s+", title)[0]
            title = re.sub(r"\s+-\s+TOC$", "", title).replace("’", "'").strip()
            body_text = " | ".join(
                " | ".join(b.stripped_strings) for b in soup.select(".sqs-html-content")
            )
            tr, alt = _fields(body_text)
            if not tr or not alt:
                c_tr, c_alt = _fields(card["card_text"])
                tr = tr or c_tr
                alt = alt or c_alt
            cover_tag = soup.select_one(".sqs-block-image img")
            cover = self.image_url(cover_tag) or card["card_cover"]
            tocs.append(
                {
                    "slug": slug,
                    "title": title,
                    "translator": tr,
                    "alt": alt,
                    "cover": cover,
                    "synopsis": self._synopsis(soup) or self._synopsis_text(card),
                    "linked": linked,
                }
            )
        return tocs

    @staticmethod
    def _synopsis_text(card: dict[str, Any]) -> str:
        m = re.search(
            r"\bSummary:\s*\|?\s*(.+)$", card.get("card_text", ""), re.IGNORECASE
        )
        if not m:
            return ""
        text = m.group(1).strip()
        return f"<p>{html.escape(text)}</p>" if text else ""

    @staticmethod
    def _assign(key: str, tocs: list[dict[str, Any]]) -> int | None:
        """Index of the one TOC whose names best match a chapter key, else None."""
        best = 0
        winners: list[int] = []
        for i, toc in enumerate(tocs):
            names = {_norm(it["name"]) for it in toc["linked"]} | {_norm(toc["title"])}
            score = max((_score(key, c) for c in names), default=0)
            if score > best:
                best, winners = score, [i]
            elif score == best and score > 0:
                winners.append(i)
        return winners[0] if best > 0 and len(winners) == 1 else None

    def _download_catalog(self) -> list[dict[str, Any]]:
        work = self.get_soup(f"{_BASE}/work")
        total, items = self._items(self._collections(work))
        if total < _MIN_ITEMS:
            raise LNException(f"Catalog incomplete: only {total} items found")

        cards = self._toc_cards(work)
        tocs = self._load_tocs(cards, items)
        toc_of: dict[str, Any] = {}
        for i, toc in enumerate(tocs):
            for it in toc["linked"]:
                toc_of[it["path"]] = i

        groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for it in items:
            toc_idx = toc_of.get(it["path"])
            if toc_idx is None:
                toc_idx = self._assign(it["key"], tocs)
            if toc_idx is not None:
                gid, name = ("toc", toc_idx), tocs[toc_idx]["title"] or it["name"]
            else:
                gid, name = ("title", it["key"]), it["name"]
            group = groups.setdefault(gid, {"name": name, "chapters": []})
            group["chapters"].append(
                {"url": it["url"], "title": it["label"], "num": it["num"]}
            )

        novels: list[Any] = []
        for gid, group in groups.items():
            chapters = sorted(group["chapters"], key=lambda c: c["num"])
            group_toc = tocs[gid[1]] if gid[0] == "toc" else None
            novels.append(
                {
                    "title": group["name"],
                    "url": chapters[0]["url"],
                    "count": len(chapters),
                    "chapters": chapters,
                    "toc": group_toc["slug"] if group_toc else "",
                    "translators": [group_toc["translator"]]
                    if group_toc and group_toc["translator"]
                    else [],
                    "alt": [toc["alt"]] if toc and toc["alt"] else [],
                    "cover": toc["cover"] if toc else None,
                    "synopsis": toc["synopsis"] if toc else "",
                }
            )
        if len(novels) < 5:
            raise LNException(f"Catalog holds only {len(novels)} novels")
        return novels

    def _find(self, url: str) -> dict[str, Any] | None:
        for rec in self._catalog():
            if rec["url"] == url:
                return rec
        return None

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.casefold().strip()
        out = [
            SearchResult(title=r["title"], url=r["url"], info=f"{r['count']} chapters")
            for r in self._catalog()
            if q in r["title"].casefold()
        ]
        return out[:_MAX_RESULTS]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        recs = self._catalog()
        return [
            SearchResult(title=r["title"], url=r["url"], info=f"{r['count']} chapters")
            for r in recs[offset : offset + limit]
        ]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        rec = self._find(self.novel_url)
        if rec is None:
            raise LNException(f"Novel not in the catalog: {self.novel_url}")
        self.novel_title = rec["title"]
        self.novel_cover = rec.get("cover") or None
        self.novel_synopsis = rec.get("synopsis") or ""
        self.alternative_titles = list(rec.get("alt") or [])
        self.translators = []
        for name in rec.get("translators") or []:
            self._add_translator(name)
        self.status = NovelStatus.unknown
        self.chapters = [
            Chapter(id=i, title=c["title"], url=c["url"])
            for i, c in enumerate(rec["chapters"], 1)
        ]
        soup = self.get_soup(self.novel_url)
        # get_soup() just made this chapter page the fallback source for the
        # synopsis; its og:description is chapter 1's text, not the blurb.
        self.last_soup = None
        body = self._pick_body(soup)
        if body is not None:
            first = body.find("p")
            if first is not None:
                m = _TRANSLATOR_RE.search(first.get_text(" ", strip=True))
                if m:
                    self._add_translator(m.group(1).strip())

    # -- chapters ------------------------------------------------------ #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = self._pick_body(soup)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_credits_and_nav(body)
        first = next((p for p in body.find_all("p")), None)
        if first is not None:
            text = first.get_text(" ", strip=True)
            if len(text) < 200 and _CHAPTER_RE.match(text):
                first.decompose()
        return self.cleaner.extract_contents(body)

    @staticmethod
    def _synopsis(soup: BeautifulSoup) -> str:
        # The TOC page holds "Title: ... Translator: ... Summary: <blurb>".
        for block in soup.select(".sqs-html-content"):
            ps = block.find_all("p")
            for i, p in enumerate(ps):
                text = p.get_text(" ", strip=True)
                m = re.search(r"\bSummary:\s*", text, re.IGNORECASE)
                if not m:
                    continue
                parts = [text[m.end() :].strip()]
                for nxt in ps[i + 1 :]:
                    t = nxt.get_text(" ", strip=True)
                    if not t or _NAV_RE.search(t) or "Copyright" in t:
                        break
                    parts.append(t)
                parts = [x for x in parts if x]
                return "".join(f"<p>{html.escape(x)}</p>" for x in parts)
        return ""

    @staticmethod
    def _pick_body(soup: BeautifulSoup) -> Tag | None:
        blocks = soup.select(".sqs-html-content")
        if not blocks:
            return None
        return max(blocks, key=lambda t: len(t.get_text(strip=True)))

    def _strip_credits_and_nav(self, body: Tag) -> None:
        for p in body.find_all("p"):
            text = p.get_text(" ", strip=True)
            if text.lower().startswith("title:") and "translator" in text.lower():
                m = _TRANSLATOR_RE.search(text)
                if m:
                    self._add_translator(m.group(1).strip())
                p.decompose()
            elif len(text) < 200 and _NAV_RE.search(text):
                p.decompose()

    def _add_translator(self, name: str) -> None:
        # A credit is a short name; anything longer or with a link is not.
        if not name or len(name) > 40 or "http" in name:
            return
        if name not in self.translators:
            self.translators.append(name)
