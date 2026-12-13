"""oasistranslations.wordpress.com — Spanish fan translations (WordPress.com).

The site is hosted on WordPress.com. Chapter posts have titles like
"<Serie> Volumen 7 Capítulo 2" or "<Serie> Parte 3"; the series name is the text
before the volume/chapter marker, so chapters are grouped by series title instead
of by WordPress category (a few series sit in "Uncategorized"). Non-chapter posts
(ePub/PDF releases, illustrations, short stories, prologues, epilogues) are
skipped.

Index, search and chapter ids come from the public WordPress.com REST API
(``public-api.wordpress.com/wp/v2``). Chapter bodies are read from the post page
(``.entry-content``) at the post's permalink. Author, synopsis, tags, alternative
titles, edition, status and cover come from the series page (``serie/<slug>``).
"""

import logging
import re
import unicodedata
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

API = (
    "https://public-api.wordpress.com/wp/v2/sites/oasistranslations.wordpress.com/posts"
)
# "<Serie> [Volumen N[.M]] Capítulo ..." or "<Serie> [Volumen N] Parte ...".
# Prólogo, Epílogo, Ilustraciones, Epub/PDF, Historia Corta, Interludio, Side Story
# etc. do not start with Capítulo/Parte and are skipped.
CHAPTER_RE = re.compile(
    r"^(?P<series>.+?)\s+(?:Volumen\s+(?P<vol>\d+(?:\.\d+)?)\s+)?"
    r"(?P<suffix>(?:Cap[ií]tulo|Parte)\b.*)$",
    re.IGNORECASE,
)
# Manga/manhwa adaptations share the site; this source is for prose novels.
NON_NOVEL_RE = re.compile(r"\b(manga|manhwa|manhua|c[oó]mic)\b", re.IGNORECASE)
MAX_PAGES = 20  # 100 posts per page; the site has ~600 posts
MAX_SEARCH_PAGES = 3  # 300 matching posts is enough for 50 series
MAX_RESULTS = 50  # core keeps at most this many search results per source
# Labels of the series page's block: <p><strong>Autor</strong>: ...<br/>...</p>
FIELD_LABEL_RE = re.compile(
    r"\b(Título Alternativo|Título Japonés|Autor|Ilustrador|Género|Tipo"
    r"|Fecha de Publicación|Número de Volúmenes|Sinopsis)\s*:"
)
EDITIONS = {"Novela Ligera": "Light Novel"}


def _clean_title(raw: str) -> str:
    text = unescape(raw or "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _volume_id(label: str | None) -> int | None:
    """Order-preserving int id: "1" -> 100, "1.1" -> 101, "1.10" -> 110, "2" -> 200.

    The fraction takes two digits, so decimal volumes never collide with the next
    whole volume.
    """
    if not label:
        return None
    whole, _, frac = label.partition(".")
    return int(whole) * 100 + (int(frac) if frac else 0)


def _ficha(text: str) -> dict[str, str]:
    """Split 'Label: value Label2: value2' into {label: value}."""
    parts = FIELD_LABEL_RE.split(_clean_title(text))
    fields: dict[str, str] = {}
    for label, value in zip(parts[1::2], parts[2::2]):
        fields.setdefault(label, value.strip())
    return fields


def _slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


class OasisTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://oasistranslations.wordpress.com/",
    ]
    language = "es"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._series_index: dict[str, dict[str, Any]] | None = None

    # -- helpers ------------------------------------------------------- #

    def _series_url(self, slug: str) -> str:
        return f"{self.home_url}serie/{slug}/"

    def _fetch_posts(self, extra: str = "") -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        page = 1
        while page <= MAX_PAGES:
            resp = self.get_response(
                f"{API}?status=publish&order=asc&orderby=date&per_page=100"
                f"&page={page}&_fields=id,title,date,link{extra}"
            )
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            posts.extend(batch)
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if page >= total_pages:
                break
            page += 1
        return posts

    def _build_series(self, posts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        series: dict[str, dict[str, Any]] = {}
        for post in posts:
            title = _clean_title(post.get("title", {}).get("rendered", ""))
            m = CHAPTER_RE.match(title)
            if not m:
                continue
            name = m.group("series").strip()
            slug = _slugify(name)
            if not slug or NON_NOVEL_RE.search(name):
                continue
            entry = series.setdefault(
                slug, {"name": name, "slug": slug, "chapters": []}
            )
            vol = _volume_id(m.group("vol"))
            entry["chapters"].append(
                {
                    "url": post["link"],
                    "title": m.group("suffix").strip(),
                    "vol": vol,
                    "vol_label": m.group("vol"),
                    "date": post.get("date") or "",
                }
            )
        return series

    def _get_index(self) -> dict[str, dict[str, Any]]:
        if self._series_index is None:
            self._series_index = self._build_series(self._fetch_posts())
        return self._series_index

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        """Uses the site's own WordPress search; series are read from matching posts.

        The count of chapters is left out: matching posts only give a partial count.
        """
        posts: list[dict[str, Any]] = []
        series: dict[str, dict[str, Any]] = {}
        for page in range(1, MAX_SEARCH_PAGES + 1):
            resp = self.get_response(
                f"{API}?status=publish&per_page=100&page={page}"
                f"&_fields=id,title,date,link&search={quote_plus(query)}"
            )
            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break
            posts.extend(batch)
            series = self._build_series(posts)
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if len(series) >= MAX_RESULTS or page >= total_pages:
                break
        return [
            SearchResult(title=s["name"], url=self._series_url(slug))
            for slug, s in list(series.items())[:MAX_RESULTS]
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        index = self._get_index()
        names = sorted(index.values(), key=lambda s: s["name"].lower())
        results: list[SearchResult] = []
        for s in names[offset : offset + limit]:
            results.append(
                SearchResult(
                    title=s["name"],
                    url=self._series_url(s["slug"]),
                    info=f"{len(s['chapters'])} capítulos",
                )
            )
        return results

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = unquote(urlparse(self.novel_url).path.rstrip("/").split("/")[-1])
        entry = self._get_index().get(slug)
        if entry is None:
            raise LNException(f"No chapters found for series '{slug}'")

        self.novel_title = entry["name"]
        self._read_series_page(slug)

        # Post dates give the reading order; the title numbers are not reliable
        # across kinds ("Capítulo Uno", "Capítulo 2 Parte 1", "Capítulo Final").
        chapters = sorted(entry["chapters"], key=lambda c: c["date"])
        volume_titles: dict[int, str] = {}
        current_vol: int | None = None
        for idx, item in enumerate(chapters, start=1):
            if item["vol"] is not None:
                current_vol = item["vol"]
                volume_titles.setdefault(current_vol, f"Volumen {item['vol_label']}")
            self.chapters.append(
                Chapter(
                    id=idx,
                    url=item["url"],
                    title=item["title"],
                    volume=current_vol,
                )
            )

        for vol_id in sorted(volume_titles):
            self.volumes.append(Volume(id=vol_id, title=volume_titles[vol_id]))

    def _read_series_page(self, slug: str) -> None:
        """Author, synopsis, tags, alternative titles, edition, status and cover.

        Metadata is optional: if the series page is unavailable, the chapter list
        from the API is still used.
        """
        try:
            soup = self.get_soup(self._series_url(slug))
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning("Series page for '%s' unavailable: %s", slug, e)
            return
        entry = soup.select_one(".entry-content")
        if entry is None:
            return

        paras = entry.find_all("p", recursive=False)
        texts = [_clean_title(p.get_text(" ", strip=True)) for p in paras]
        ficha: dict[str, str] = {}
        for text in texts:
            if re.search(r"\b(Autor|Género|Tipo|Número de Volúmenes)\s*:", text):
                ficha = _ficha(text)
                break

        # Synopsis: the "Sinopsis" paragraph and the empty or text-only paragraphs
        # after it, up to the chapter list (which has links) or the next volume.
        synopsis: list[str] = []
        in_synopsis = False
        for p, text in zip(paras, texts):
            if not in_synopsis:
                m = re.match(r"Sinopsis\s*:?\s*(.*)$", text)
                if not m:
                    continue
                in_synopsis = True
                text = m.group(1)
            elif p.find("a") is not None or text.startswith("Volumen"):
                break
            if text:
                synopsis.append(text)
        if not ficha and not synopsis:
            # Not a series page: the serie URL of some series (e.g. Paladin of the End)
            # serves a chapter post. Its og:image is a chapter picture, and core would
            # take its meta description as the synopsis, so nothing is read from it.
            self.last_soup = None
            return
        self.novel_synopsis = "\n".join(synopsis)

        self.novel_author = ficha.get("Autor", "")
        self.novel_tags = [
            t.strip() for t in ficha.get("Género", "").split(",") if t.strip()
        ]
        self.alternative_titles = [
            ficha[k] for k in ("Título Alternativo", "Título Japonés") if ficha.get(k)
        ]
        if ficha.get("Tipo") in EDITIONS:
            self.novel_edition = EDITIONS[ficha["Tipo"]]

        volumes_field = ficha.get("Número de Volúmenes", "")
        if re.search(r"en progreso|en curso", volumes_field, re.IGNORECASE):
            self.status = NovelStatus.ongoing
        elif re.search(r"complet|finaliz", volumes_field, re.IGNORECASE):
            self.status = NovelStatus.completed
        elif re.search(r"en pausa", volumes_field, re.IGNORECASE):
            self.status = NovelStatus.hiatus

        og_image = soup.find("meta", property="og:image")
        if og_image is not None and og_image.get("content"):
            self.novel_cover = self.absolute_url(og_image["content"])

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = soup.select_one(".entry-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        return self.cleaner.extract_contents(body)
