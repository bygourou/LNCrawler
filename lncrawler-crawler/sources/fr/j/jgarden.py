"""j-garden.fr — French fan translations (WordPress, Blocksy/Elementor).

Each light novel series is a WordPress category (``/category/<slug>/``); its
chapters and volumes are the posts of that category, read through the public
``/wp-json/wp/v2`` API. Chapter text is the post body (translator credits
included). Series pages (``/<page-slug>/``) carry the author, status, genres,
blurb and cover, read through the pages endpoint.

Manga series are not in the novel categories, so they are not listed.
Meta categories (Actualité, Non classé) are skipped.
"""

import logging
import re
from html import unescape
from typing import Any, cast
from urllib.parse import quote_plus, unquote, urlparse

from bs4 import BeautifulSoup

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

META_CATEGORIES = {"actualite", "non-classe"}

# Category slug -> series page slug, only where the slugs cannot be matched
# (see match_page_slug). Every other category is matched against the pages.
PAGE_SLUG_OVERRIDES = {
    "y2": "classroom-of-the-elite-year-2-ln",
    "y3": "classroom-of-the-elite-year-3-ln",
    "hyouka": "classics-club-series",
    # An exact match would pick the "orv" landing page, not the series.
    "orv": "orv-ln",
}

# Volume marker in a chapter title: "Makeine T2 CHAPITRE 4", "Hyouka T6,5 – CHAPITRE 1".
VOLUME_RE = re.compile(r"\b(?:T|V|Tome|Vol)\.?\s*(\d+(?:[.,]\d+)?)\b", re.IGNORECASE)
# Series name and volume marker before the chapter title.
TITLE_PREFIX_RE = re.compile(
    r"^.*?\b(?:T|V|Tome|Vol)\.?\s*\d+(?:[.,]\d+)?\s*[–—:\-]?\s*", re.IGNORECASE
)
# Lines that end the blurb: the cover links, or the table of contents.
BLURB_END_RE = re.compile(
    r"^(?:Cliquez sur la couverture|(?:Tome|Livre|Volume|Vol\.?)\s*\d+)", re.IGNORECASE
)


def _words(slug: str) -> list[str]:
    return [w for w in slug.lower().split("-") if w]


def match_page_slug(cat_slug: str, page_slugs: list[str]) -> str | None:
    """Series page of a category, found from the page slugs.

    Candidates are ranked in tiers, and the best tier wins if it has one best
    page. A tie yields None rather than a guess.

    0. the same slug;
    1. the category's words are a run of the page slug's words; fewest extra
       words wins ("violet" -> "violet-evergarden");
    2. the category is the initials of the page slug's words
       ("sotdh" -> "sword-of-the-demon-hunter");
    3. the category starts a run of the page slug's words, joined without
       hyphens ("keptman" -> "the-kept-man-of-the-princess-knight").
    """
    if cat_slug in PAGE_SLUG_OVERRIDES:
        target = PAGE_SLUG_OVERRIDES[cat_slug]
        return target if target in page_slugs else None

    cat_words = _words(cat_slug)
    if not cat_words:
        return None
    n = len(cat_words)
    joined = "".join(cat_words)

    scored: list[tuple[tuple[int, int], str]] = []
    for page in page_slugs:
        words = _words(page)
        if not words:
            continue
        if page == cat_slug:
            key = (0, 0)
        elif any(words[i : i + n] == cat_words for i in range(len(words) - n + 1)):
            key = (1, len(words) - n)
        elif len(joined) >= 3 and joined == "".join(w[0] for w in words):
            key = (2, len(words))
        elif any("".join(words[i:]).startswith(joined) for i in range(len(words))):
            key = (3, len(words))
        else:
            continue
        scored.append((key, page))

    if not scored:
        return None
    best = min(key for key, _ in scored)
    winners = [page for key, page in scored if key == best]
    return winners[0] if len(winners) == 1 else None


def _blurb(lines: list[str]) -> str:
    """Blurb under the "Adaptation Anime" value, before the cover links / TOC."""
    for i, line in enumerate(lines):
        if line.startswith("Adaptation Anime"):
            rest = lines[i + 1 :]
            if rest and len(rest[0]) < 40:  # the value line: "Oui", "Oui en 2018"
                rest = rest[1:]
            blurb: list[str] = []
            for text in rest:
                if BLURB_END_RE.match(text):
                    break
                if len(text) > 1:
                    blurb.append(text)
            return "\n".join(blurb)
    return ""


class JgardenCrawler(Crawler):
    base_url = "https://j-garden.fr/"
    language = "fr"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._page_slug_cache: list[str] | None = None

    # -- helpers ------------------------------------------------------- #

    def _novel_url(self, slug: str) -> str:
        return f"{self.home_url}category/{slug}/"

    def _api(self, path: str, **params: Any) -> Any:
        """Raw JSON of a WP REST endpoint: a list for collections, an object for a single one."""
        query = "&".join(f"{k}={quote_plus(str(v))}" for k, v in params.items())
        return self.get_json(f"{self.home_url}wp-json/wp/v2/{path}?{query}")

    def _series_page_slugs(self) -> list[str]:
        """Slugs of all pages, fetched once per crawler."""
        if self._page_slug_cache is None:
            slugs: list[str] = []
            page = 1
            while True:
                resp = self.get_response(
                    f"{self.home_url}wp-json/wp/v2/pages"
                    f"?per_page=100&page={page}&_fields=slug"
                )
                slugs.extend(unquote(p.get("slug") or "") for p in resp.json())
                if page >= int(resp.headers.get("X-WP-TotalPages") or 1):
                    break
                page += 1
            self._page_slug_cache = slugs
        return self._page_slug_cache

    def _clean_title(self, title: str) -> str:
        title = unescape(title).strip()
        stripped = TITLE_PREFIX_RE.sub("", title, count=1).strip()
        return stripped or title

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        cats = cast(
            list[dict[str, Any]],
            self._api(
                "categories", search=query, per_page=50, _fields="name,slug,count"
            ),
        )
        return [
            SearchResult(
                title=unescape(c["name"]).strip(),
                url=self._novel_url(c["slug"]),
            )
            for c in cats
            if c.get("count", 0) > 0 and c.get("slug") not in META_CATEGORIES
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        resp = self.get_response(
            f"{self.home_url}wp-json/wp/v2/categories"
            "?per_page=100&orderby=count&order=desc&_fields=name,slug,count"
        )
        for c in resp.json():
            if c.get("count", 0) <= 0 or c.get("slug") in META_CATEGORIES:
                continue
            results.append(
                SearchResult(
                    title=unescape(c["name"]).strip(),
                    url=self._novel_url(c["slug"]),
                )
            )
        return results[offset : offset + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        cats = cast(
            list[dict[str, Any]],
            self._api("categories", slug=slug, _fields="id,name,slug,description"),
        )
        if not cats:
            raise LNException(f"No novel category found for slug '{slug}'")
        cat = cats[0]
        cat_id = cat["id"]

        self.novel_title = unescape(cat["name"]).strip()
        self.novel_synopsis = self.make_soup(cat.get("description") or "").get_text(
            "\n", strip=True
        )

        page_slug = match_page_slug(cat["slug"], self._series_page_slugs())
        if page_slug:
            pages = cast(
                list[dict[str, Any]],
                self._api("pages", slug=page_slug, _fields="content"),
            )
            if pages:
                self._read_series_page(self.make_soup(pages[0]["content"]["rendered"]))
        else:
            logger.info("No series page found for category '%s'", cat["slug"])

        # Chapters: posts of the category, oldest first.
        posts: list[dict[str, Any]] = []
        page = 1
        while True:
            resp = self.get_response(
                f"{self.home_url}wp-json/wp/v2/posts"
                f"?categories={cat_id}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,slug,title,link"
            )
            posts.extend(resp.json())
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if page >= total_pages:
                break
            page += 1

        # Volume numbers can be decimal ("T6,5"): each distinct number is its
        # own volume, ordered by value. Posts without a marker stay in the
        # current volume, as before.
        entries: list[tuple[float, str, str]] = []  # (volume number, title, url)
        labels: dict[float, str] = {}
        vol_key, vol_label = 1.0, "1"
        seen_urls = set()
        for post in posts:
            url = post["link"]
            if url in seen_urls:
                continue
            seen_urls.add(url)
            raw_title = unescape(post["title"]["rendered"]).strip()
            m = VOLUME_RE.search(raw_title)
            if m:
                vol_label = m.group(1)
                vol_key = float(vol_label.replace(",", "."))
            labels.setdefault(vol_key, vol_label)
            entries.append((vol_key, raw_title, url))

        ordered = sorted(labels)
        vol_ids = {key: i for i, key in enumerate(ordered, start=1)}
        self.volumes = [
            Volume(id=vol_ids[k], title=f"Tome {labels[k]}") for k in ordered
        ]
        for i, (key, raw_title, url) in enumerate(entries, start=1):
            self.chapters.append(
                Chapter(
                    id=i,
                    volume=vol_ids[key],
                    title=self._clean_title(raw_title),
                    url=url,
                )
            )

    def _read_series_page(self, soup: BeautifulSoup) -> None:
        lines = [
            ln.strip()
            for ln in soup.get_text("\n", strip=True).split("\n")
            if ln.strip()
        ]
        flat = " ".join(lines)
        m = re.search(r"Auteur\s*:\s*(.+?)\s+(?:📖|Nombre)", flat)
        if m:
            self.novel_author = m.group(1).strip()
        m = re.search(r"Genres?\s*:\s*(.+?)\s+(?:🧠|Thèmes|📺|Adaptation)", flat)
        if m:
            self.novel_tags = [
                g.strip()
                for g in re.split(r"\s[–-]\s|\s[–-]$|,", m.group(1))
                if g.strip()
            ]
        blurb = _blurb(lines)
        if blurb:
            self.novel_synopsis = blurb
        # The first image of the page is the volume 1 book cover.
        cover = self.image_url(soup.select_one("img"))
        if cover:
            self.novel_cover = cover
        low = flat.lower()
        if "(terminé)" in low or "(termin" in low:
            self.status = NovelStatus.completed
        elif "(en pause)" in low or "hiatus" in low:
            self.status = NovelStatus.hiatus
        else:
            self.status = NovelStatus.ongoing

    def download_chapter_body(self, chapter: Chapter) -> str:
        slug = unquote(urlparse(chapter.url).path.rstrip("/").split("/")[-1])
        posts = cast(
            list[dict[str, Any]], self._api("posts", slug=slug, _fields="content")
        )
        if not posts:
            raise LNException(f"Chapter not found: {chapter.url}")
        soup = self.make_soup(posts[0]["content"]["rendered"])
        for tag in soup.select(
            "script, style, iframe, form, .sharedaddy, .wp-block-buttons"
        ):
            tag.decompose()
        return self.cleaner.extract_contents(soup.body or soup)
