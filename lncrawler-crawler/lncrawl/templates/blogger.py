"""Blogger translation blogs where one label = one novel.

- Catalog: the label list of ``/feeds/posts/summary?alt=json&max-results=0``
  minus ``excluded_labels`` and ``excluded_label_re`` (genres, "oneshot").
  With ``require_novel_page`` only labels whose posts link to a ``/p/<slug>.html``
  page of the static-pages feed are kept.
- Title (``label_title``): the novel page's title (static-pages feed, matched by
  the label's slug or by the page the label's posts link to), else the most
  common prefix of the post titles, else the label. An opaque label ("IBTMOMV",
  "00001") gets its real title this way, with no code change.
- Novel URL: ``<home>search/label/<label>``.
- Chapters: ``/feeds/posts/summary/-/<label>?alt=json`` (150 per page,
  ``start-index``), oldest first; posts whose title matches
  ``skip_title_re`` are dropped (announcements, index pages).
- Body: the post page, ``body_selector``; a body matching ``locked_re``
  (Ko-fi / early-access teasers) is refused.

Subclasses set ``base_url`` and override the class attributes, or
``parse_novel_extras(label)`` to read a novel index page for cover,
synopsis and author.
"""

import logging
import re
import time
from collections import Counter
from typing import Any, ClassVar, cast
from urllib.parse import quote, unquote_plus

from bs4 import Tag
from slugify import slugify

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)
_MAX_PAGES = 40

#: a novel page link (``/p/<slug>.html``) inside a post body
_PAGE_LINK = re.compile(r"/p/([^\"'#?<>\s/]+\.html)")
_CHAPTER_PAGE_RE = re.compile(r"\b(?:chapter|ch\.?)\s*\d", re.IGNORECASE)
# Per-host caches: {home_url: {"pages", "slugs", "titles", "posts", "ts"}}
_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_TTL = 12 * 3600  # seconds


def _clean_title(text: str) -> str:
    """Strip separators and leading decoration ("❧ ", "• ") from a title."""
    text = re.sub(r"\s+", " ", text or "").strip(" -–—:|~")
    return re.sub(r"^[^\w\"'“‘「『(\[]+", "", text).strip()


def _publish_order(entry: dict[str, Any]) -> tuple[Any, float]:
    """Sort key: publish time, then the first number in the title (posts published together)."""
    m = re.search(r"\d+(?:\.\d+)?", entry.get("title", {}).get("$t", ""))
    return entry.get("published", {}).get("$t", ""), float(m.group()) if m else 0.0


def _alt_link(entry: dict[str, Any]) -> str | None:
    """The entry's alternate (permalink) href, or None."""
    return next(
        (x["href"] for x in entry.get("link", []) if x.get("rel") == "alternate"),
        None,
    )


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _has_phrase(words: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return n > 0 and any(words[i : i + n] == phrase for i in range(len(words) - n + 1))


class BloggerLabelTemplate(Crawler):
    is_template = True
    _menu_pages: list[tuple[str, str]]

    #: labels that are never novels (compared lowercase)
    excluded_labels: ClassVar[set[str]] = {
        "announcement",
        "announcements",
        "news",
        "update",
        "updates",
        "latest chapters",
        "chapter",
        "chapters",
        "novel",
        "novels",
        "web novel",
        "light novel",
        "uncategorized",
        "ongoing",
        "completed",
    }
    #: site-level regex of non-novel labels (genres, "oneshot"), matched with .search
    excluded_label_re: re.Pattern[str] | None = None
    #: keep only labels whose posts link to a page of the static-pages feed
    require_novel_page: bool = False
    #: static pages that are never novel pages (slug without ".html", .search)
    excluded_page_re = re.compile(
        r"^(?:home|index|about|contact|privacy|disclaimer|terms|faq|donat|support|ko-?fi"
        r"|patreon|raw-provider|raws?|glossary|novel-list|novels|projects|series|toc"
        r"|table-of-contents)(?:-|$)",
        re.IGNORECASE,
    )
    #: an opaque label code ("IBTMOMV", "LABEL A", "00001", "P[EC]"): a single
    #: post-title prefix is then enough to title it
    code_label_re = re.compile(r"^(?:(?i:label)\s+\S.*|[A-Z0-9\[\]()&._-]{2,12})$")
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents)\b", re.IGNORECASE
    )
    #: drops " - Table of Contents" and " ~ subtitle" from page titles
    page_title_cut_re = re.compile(
        r"\s*[-–—|:~]+\s*(?:table of contents|toc|index|chapter list|chapters)\s*$|\s+~\s+.*$",
        re.IGNORECASE,
    )
    #: cuts a post title at its chapter marker, leaving the novel-title prefix
    post_title_chapter_re = re.compile(
        r"\s*(?:[-–—:|~]\s*)?\b(?:chapter|chap\.?|ch\.?|episode|ep\.?|part|prologue"
        r"|epilogue|extra|side story|bonus|book|bab|vol(?:ume)?\.?)\b.*$",
        re.IGNORECASE,
    )
    body_selector = "div.post-body.entry-content, div.post-body, .entry-content, .prose"
    locked_re: re.Pattern[str] | None = re.compile(
        r"Get instant access to all chapters|This chapter is locked", re.IGNORECASE
    )
    # Read the full-content feed and skip locked posts at read time (heavy: one
    # full body per entry). Off by default: locked posts then fail at body time.
    skip_locked_in_feed: bool = False
    #: home-menu link to a novel page, matched with .match on the href; group 1 is the
    #: page slug. Opt-in: only label_page_slug's menu evidence uses it (None = no menu)
    menu_page_re: re.Pattern[str] | None = None
    #: static pages whose title matches are chapters, not novel pages: dropped by pages()
    chapter_page_re: re.Pattern[str] | None = None

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _cache(self) -> dict[str, Any]:
        entry = _CACHE.get(self.home_url)
        if entry is None or time.time() - entry["ts"] > _CACHE_TTL:
            entry = _CACHE[self.home_url] = {
                "pages": None,
                "slugs": {},
                "titles": {},
                "posts": {},
                "ts": time.time(),
            }
        return entry

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        data = self.get_json(
            f"{self.home_url}feeds/posts/summary?alt=json&max-results=0"
        )
        terms = [c.get("term", "") for c in data.get("feed", {}).get("category", [])]
        labels = [
            t
            for t in terms
            if t
            and t.lower() not in self.excluded_labels
            and not (self.excluded_label_re and self.excluded_label_re.search(t))
        ]
        if self.require_novel_page:
            labels = [t for t in labels if self.novel_page_slug(t)]
        return labels

    def pages(self) -> dict[str, str]:
        """Static pages feed: novel page slug -> title (one request per host)."""
        cache = self._cache()
        if cache["pages"] is None:
            data = self.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
            )
            pages: dict[str, str] = {}
            for e in data.get("feed", {}).get("entry") or []:
                link = _alt_link(e) or ""
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    pages[slug] = e.get("title", {}).get("$t", "").strip()
            if self.chapter_page_re:
                pages = {
                    s: t
                    for s, t in pages.items()
                    if not self.chapter_page_re.search(t or "")
                }
            cache["pages"] = pages
        return cast(dict[str, str], cache["pages"])

    def label_posts(self, label: str) -> list[dict[str, Any]]:
        """The label's first 5 full-content entries (cached per label)."""
        posts = self._cache()["posts"]
        if label not in posts:
            data = self.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&max-results=5"
            )
            posts[label] = (data.get("feed", {}) or {}).get("entry") or []
        return cast(list[dict[str, Any]], posts[label])

    def novel_page_slug(
        self, label: str, entries: list[dict[str, Any]] | None = None
    ) -> str | None:
        """The novel page slug that the label's posts link to (the most linked
        page that is in ``pages()``), or None. Cached per label, misses included."""
        slugs = self._cache()["slugs"]
        if label in slugs:
            return cast("str | None", slugs[label])
        if entries is None:
            entries = self.label_posts(label)
        pages = self.pages()
        counts: Counter[str] = Counter()
        for e in entries:
            counts.update(_PAGE_LINK.findall(e.get("content", {}).get("$t", "")))
        candidates = [
            (n, s)
            for s, n in counts.items()
            if s in pages and not self.excluded_page_re.search(s[:-5])
        ]
        slugs[label] = max(candidates)[1] if candidates else None
        return cast("str | None", slugs[label])

    def menu_pages(self) -> list[tuple[str, str]]:
        """Static pages linked from the home menu, as (slug, link text), via menu_page_re."""
        if self.menu_page_re is None:
            return []
        cached = getattr(self, "_menu_pages", None)
        if cached is not None:
            return cast(list[tuple[str, str]], cached)
        soup = self.get_soup(self.home_url)
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            m = self.menu_page_re.match(str(a["href"]))
            text = _clean(a.get_text(" ", strip=True))
            if m and text and m.group(1) not in seen:
                seen.add(m.group(1))
                out.append((m.group(1), text))
        self._menu_pages = out
        return out

    def label_page_slug(self, label: str) -> str | None:
        """The novel page for the label, in order of evidence:
        1. a static page whose title holds the label's words in order (the
           shortest such title wins);
        2. a home-menu page whose link text is the label's words;
        3. a home-menu page whose link text is a phrase of the label's post titles;
        4. the page the label's posts link to (novel_page_slug)."""
        want = _words(label)
        best = None
        for slug, title in self.pages().items():
            words = _words(title)
            it = iter(words)
            if (
                want
                and all(any(w == x for x in it) for w in want)
                and (best is None or len(words) < best[0])
            ):
                best = (len(words), slug)
        if best is not None:
            return best[1]
        menu = self.menu_pages()
        for slug, text in menu:
            if _words(text) == want:
                return slug
        titles = [
            _words(e.get("title", {}).get("$t", "")) for e in self.label_posts(label)
        ]
        for slug, text in menu:
            if any(_has_phrase(t, _words(text)) for t in titles):
                return slug
        return self.novel_page_slug(label)

    def _clean_page_title(self, title: str | None) -> str:
        return _clean_title(self.page_title_cut_re.sub("", title or ""))

    def label_title(self, label: str) -> str:
        """Novel title. The first rule with a non-empty value wins:
        a. the page whose slug is the label's slug (or + "-table-of-contents",
           "-toc", "-index", or a whole-word prefix of it, 8+ characters, for
           Blogger's truncated page slugs); b. the page the label's posts link to;
        c. the most common post-title prefix (at least twice, with 2+ letters or
           digits); d. the label."""
        titles = self._cache()["titles"]
        if label in titles:
            return cast(str, titles[label])
        title = ""
        pages = self.pages()
        want = slugify(label)
        if want:
            by_key = {(s.removesuffix(".html")): s for s in pages}
            for key in (
                want,
                want + "-table-of-contents",
                want + "-toc",
                want + "-index",
            ):
                if key in by_key:
                    title = self._clean_page_title(pages[by_key[key]])
                    break
            if not title:
                for key in sorted(by_key, key=len, reverse=True):
                    if len(key) >= 8 and want.startswith(key + "-"):
                        title = self._clean_page_title(pages[by_key[key]])
                        break
        if not title:
            slug = self.novel_page_slug(label)
            if slug:
                title = self._clean_page_title(pages.get(slug))
        if not title:
            prefixes: Counter[str] = Counter()
            for e in self.label_posts(label):
                raw = e.get("title", {}).get("$t", "")
                prefix = _clean_title(self.post_title_chapter_re.sub("", raw))
                if (
                    sum(ch.isalnum() for ch in prefix) >= 2
                    and prefix.lower() != label.lower()
                ):
                    prefixes[prefix] += 1
            if prefixes:
                prefix, count = prefixes.most_common(1)[0]
                if count >= 2 or self.code_label_re.match(label.strip()):
                    title = prefix
        if not title:
            if self.code_label_re.match(label.strip()):
                logger.warning(
                    "No title found for label code %s; using the code", label
                )
            title = label
        titles[label] = title
        return title

    def label_url(self, label: str) -> str:
        return f"{self.home_url}search/label/{quote(label, safe='')}"

    def search_novel(self, query: str) -> list[SearchResult]:
        """No site search for labels: the label list is matched on the query."""
        words = query.lower().split()
        results = []
        for label in self.list_labels():
            text = f"{label} {self.label_title(label)}".lower()
            if all(w in text for w in words):
                results.append(
                    SearchResult(
                        title=self.label_title(label), url=self.label_url(label)
                    )
                )
        return results[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        labels = self.list_labels()[offset : offset + limit]
        return [
            SearchResult(title=self.label_title(x), url=self.label_url(x))
            for x in labels
        ]

    # -- novel --------------------------------------------------------- #

    def novel_label(self) -> str:
        m = re.search(r"/search/label/([^/?#]+)", self.novel_url)
        if not m:
            raise LNException(f"Expected a /search/label/<label> URL: {self.novel_url}")
        return unquote_plus(m.group(1))

    def _is_locked_entry(self, entry: dict[str, Any]) -> bool:
        """True when a full-content feed entry carries the locked text."""
        if not (self.skip_locked_in_feed and self.locked_re):
            return False
        content = entry.get("content", {}).get("$t", "")
        return bool(
            self.locked_re.search(self.make_soup(content).get_text(" ", strip=True))
        )

    def parse_novel_extras(self, label: str) -> None:
        """Hook: fill cover / synopsis / author from a novel index page."""

    def read_novel_info(self) -> None:
        label = self.novel_label()
        self.novel_title = self.label_title(label)
        # With skip_locked_in_feed the full-content feed is read, so locked posts
        # are skipped here instead of failing at body time.
        kind = "default" if self.skip_locked_in_feed else "summary"
        max_results = 50 if kind == "default" else 150
        entries: list[dict[str, Any]] = []
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.get_json(
                f"{self.home_url}feeds/posts/{kind}/-/{quote(label, safe='')}"
                f"?alt=json&max-results={max_results}&start-index={start}"
            )
            feed = data.get("feed", {})
            batch = feed.get("entry", []) or []
            entries.extend(batch)
            # Blogger may return fewer than max-results per page (often 50)
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            start += len(batch)
            if not batch or (total and start > total):
                break
        else:
            logger.warning(
                "Stopped after %d pages of label %s: later posts not read",
                _MAX_PAGES,
                label,
            )
        entries.sort(key=_publish_order)
        seen = set()
        locked_count = 0
        for e in entries:
            title = e.get("title", {}).get("$t", "").strip()
            link = _alt_link(e)
            if not link or link in seen or self.skip_title_re.search(title):
                continue
            seen.add(link)
            if self._is_locked_entry(e):
                locked_count += 1
                continue
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=title, url=link, volume=1)
            )
        if locked_count:
            logger.info("Skipped %d locked chapter(s) of %s", locked_count, label)
        if not self.chapters:
            raise LNException(f"No posts under label {label}")
        self.volumes = [Volume(id=1)]
        self.parse_novel_extras(label)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LockedChapter(f"Locked chapter (early access): {chapter.url}")
        return self.cleaner.extract_contents(body)


# -- Blogger with a novel page and Ko-fi early access ------------------- #


def _locked_promo(root: Tag) -> bool:
    """True if a ``.chapter__promo`` sits outside the translator's footnotes aside.
    The aside can carry a Ko-fi footer promo on free chapters, so it is ignored."""
    return any(
        p.find_parent("aside", class_="chapter__footnotes") is None
        for p in root.select(".chapter__promo")
    )


_KOFI_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "complete": NovelStatus.completed,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class BloggerKofiTemplate(BloggerLabelTemplate):
    """Blogger blog with one novel per label, a ``/p/<slug>`` novel page and
    Ko-fi early access.

    - Novel page: the ``/p/<slug>`` link carried by the label's posts. Its title
      comes from the static-pages feed (``pages()``); a label without a page is
      titled by ``label_title``. Status, cover and synopsis come from its
      ``#novel-landing-page``.
    - Chapters: the full-content label feed, so a post whose body has the
      early-access footer (``.chapter__promo``) is detected without a page request.
      Locked posts are skipped and counted in the log.
    - Body: ``body_selector`` without the ``h2.chapter__title`` heading. The
      translator's notes (``aside.chapter__footnotes``) are kept, the footer is not.

    Subclasses set ``base_url`` and ``language``.
    """

    is_template = True

    body_selector = "div.chapter__body"
    #: entries per full-content feed request (Blogger returns about 50)
    feed_page_size = 50

    # -- novel --------------------------------------------------------- #

    def _label_entries(self, label: str) -> list[dict[str, Any]]:
        """Full-content feed walk (content carries the early-access footer)."""
        entries: list[dict[str, Any]] = []
        seen = set()
        total: int | None = None
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&max-results={self.feed_page_size}&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(e)
                    new += 1
            if not batch or new == 0 or (total and len(seen) >= total):
                break
            start += len(batch)
        return entries

    def _scan_entry(self, content: str) -> tuple[bool, str | None]:
        """(is early access, chapter heading from the body) for one feed entry."""
        soup = self.make_soup(content)
        locked = _locked_promo(soup)
        if not locked and self.locked_re:
            locked = bool(self.locked_re.search(soup.get_text(" ", strip=True)))
        heading = soup.select_one("h2.chapter__title")
        return locked, (heading.get_text(" ", strip=True) or None) if heading else None

    def read_novel_info(self) -> None:
        label = self.novel_label()
        entries = self._label_entries(label)
        slug = self.novel_page_slug(
            label, entries
        )  # caches the page slug from these posts
        page_title = self.pages().get(slug) if slug else None
        self.novel_title = page_title or self.label_title(label)
        entries.sort(key=_publish_order)

        prefix = re.compile(
            rf"^\s*(?:{re.escape(label)}|{re.escape(page_title or label)})\s*[-–:]\s*",
            re.IGNORECASE,
        )
        seen = set()
        locked_count = 0
        for e in entries:
            title = e.get("title", {}).get("$t", "").strip()
            link = _alt_link(e)
            if not link or link in seen or self.skip_title_re.search(title):
                continue
            seen.add(link)
            is_locked, heading = self._scan_entry(e.get("content", {}).get("$t", ""))
            if is_locked:
                locked_count += 1
                continue
            title = heading or re.sub(r"\s+", " ", prefix.sub("", title)).strip()
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, title=title, url=link, volume=1)
            )
        if locked_count:
            logger.info("Skipped %d locked chapter(s) of %s", locked_count, label)
        if not self.chapters:
            raise LNException(f"No free posts under label {label}")
        self.volumes = [Volume(id=1)]
        self.status = NovelStatus.unknown  # kept if the novel page is missing
        self.parse_novel_extras(label)

    def parse_novel_extras(self, label: str) -> None:
        """Title, status, cover and synopsis from the novel page's
        ``#novel-landing-page`` block."""
        slug = self.novel_page_slug(label)
        if not slug:
            logger.warning(
                "No novel page for label %s; title and cover unavailable", label
            )
            return
        soup = self.get_soup(f"{self.home_url}p/{slug}")
        root = soup.select_one("#novel-landing-page")
        if root is None:
            logger.warning("No novel landing block for %s", label)
            return

        h1 = root.select_one(".nlp__header h1")
        if h1:
            self.novel_title = h1.get_text(" ", strip=True)

        status = root.select_one(".nlp__status")
        if status:
            self.status = _KOFI_STATUS.get(
                status.get_text(" ", strip=True).lower(), NovelStatus.unknown
            )

        img = root.select_one("img.nlp__cover-img")
        if img:
            self.novel_cover = self.image_url(img)

        syn = root.select_one("section.nlp__synopsis")
        if syn:
            lines = [x.strip() for x in syn.get_text("\n", strip=True).split("\n")]
            if lines and lines[0].lower() == "synopsis":
                lines = lines[1:]
            self.novel_synopsis = "\n".join(x for x in lines if x)

    # -- chapter ------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if _locked_promo(body.find_parent(class_="post-body") or body):
            raise LockedChapter(f"Locked chapter (early access): {chapter.url}")

        for h in body.select("h2.chapter__title"):
            h.decompose()
        parts = [self.cleaner.extract_contents(body)]

        # Translator's notes (aside) are content; the Ko-fi footer is not.
        notes = soup.select_one("aside.chapter__footnotes")
        if notes is not None:
            for p in notes.select(".chapter__promo"):
                p.decompose()
            if notes.get_text(strip=True):
                parts.append(self.cleaner.extract_contents(notes))
        return "\n".join(parts)
