"""Cherrymist Cafe (cherrymist.cafe) — English translations of Korean web
novels, human-translated (translator credited per series in the API; no MTL
tells found). The catalog is adult-heavy: of 2,348 series checked live,
827 carry age_rating "18+" and 847 carry the Smut tag, so ``is_adult`` is
set per novel from that rating/tag rather than site-wide.

Route: the site's JSON API, natively over curl_cffi.
- catalogue / search / browse: ``GET /api/series`` returns the whole
  catalog (~2,348 records, ~5 MB, no pagination parameters). Search is
  ``?q=<query>`` (small result set); browse is ``?sort=popular``
  (total_views descending — the only sort value the API honours).
- novel metadata: ``GET /api/series/<slug>``.
- chapter list: ``GET /api/chapters?series_id=<id>``; volumes are real
  where present (``GET /api/volumes?series_id=<id>``, chapters carry a
  ``volume_id``) and modelled as ``Volume``s; flat lists get one volume.

Chapter bodies cannot be read natively: ``GET /api/chapters/<id>``
returns glyph-ciphered HTML (private-use codepoints U+E000..U+F8FF,
per-chapter seed), and the deciphering ``POST /api/chapters/<id>/reveal``
answers 403 outside the page session. The chapter page's own JS performs
the reveal, so bodies go through the browser template:
``download_chapter_body_in_soup`` raises ``FallbackToBrowser`` and the
browser pass polls the rendered page until the prose appears.

Locked chapters: ``price_type == "locked"`` in the chapter list (the
``is_locked`` flag and ``coin_price`` are unreliable — fully free novels
carry both). Locked chapters are skipped and counted in the log; novels
with only a few free chapters stay listed with those few.

The revealed DOM carries an anti-copy watermark: U+FE00..U+FE0F
variation selectors after words and U+200B..U+200D / U+2060 / U+FEFF
runs between paragraphs. All of those characters are stripped from the
body; any remaining private-use character fails the chapter.

Verified live (2026): catalog size and ``q``/``sort=popular`` behaviour,
metadata and chapter/volume lists for several novels, free/locked counts
(e.g. the-mage-who-closed-the-door 4 free / 81 locked,
when-i-left-i 20 / 0, our-summer-isnt-over 9 / 0 with every chapter
flagged is_locked), and first/last free chapter bodies of two novels
rendered as real English prose in the browser with no PUA left.
"""

import logging
import re
import time
from typing import Any, ClassVar
from urllib.parse import quote_plus, urlparse

from bs4 import Tag

from lncrawl.core.exeptions import FallbackToBrowser, LNException
from lncrawl.core.statuses import parse_status
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.browser.basic import BasicBrowserTemplate

logger = logging.getLogger(__name__)

_WATERMARK_RE = re.compile("[\ufe00-\ufe0f\u200b-\u200d\u2060\ufeff]")
_PUA_RE = re.compile("[\ue000-\uf8ff]")
_FCNT_RE = re.compile(r"\[/?fcnt(?:\s+[^\]]*)?\]")
# Site status flags land in the tag list (e.g. "Completed Unlocked" on rgs);
# they are unlock/status markers, not tags (§4).
_STATUS_FLAG_RE = re.compile(
    r"(?:completed|complete)(?:\s+unlocked)?|(?:.+\s)?unlocked", re.IGNORECASE
)
_ABBR_STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "in",
    "on",
    "at",
    "to",
    "for",
    "with",
    "by",
    "is",
    "are",
    "was",
    "were",
    "isnt",
    "arent",
    "wasnt",
    "werent",
    "dont",
    "cant",
}
_SUPPORT_LINE = "Help us keep the site running"
_REVEAL_TIMEOUT = 15.0
_STATUS = {"dropped": NovelStatus.cancelled}


def _clean_title(title: str, abbr: str = "") -> str:
    # Chapter titles carry this series' abbreviation prefix: "MWCD | Chapter
    # 1.1", "WIL Chapter 1", "RGS Vol 8 Part 27 : End". Strip only the
    # current series' token (never any uppercase word), in the Chapter and
    # Vol…Part forms, keeping the |/•/: separators handled.
    cleaned = title.strip()
    if abbr:
        cleaned = re.sub(
            rf"^{re.escape(abbr)}(?:\s*[|•:]\s*|\s+)"
            r"(?=(?:Chapter|Ch\.?|Prologue|Epilogue|Vol\.?)(?![A-Za-z]))",
            "",
            cleaned,
        )
    return cleaned.strip()


def _is_status_flag(tag: str) -> bool:
    return bool(_STATUS_FLAG_RE.fullmatch(tag.strip()))


def _strip_watermark(text: str) -> str:
    return _WATERMARK_RE.sub("", text)


def _slug_of(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    return parts[-1] if parts else ""


def _initials_abbr(text: str) -> str:
    parts = [p for p in re.split(r"[^a-z0-9]+", text.lower()) if p]
    if len(parts) == 1:
        only = parts[0]
        return only.upper() if only.isalpha() and 2 <= len(only) <= 10 else ""
    initials = "".join(p[0] for p in parts if p not in _ABBR_STOPWORDS)
    return initials.upper() if 2 <= len(initials) <= 10 else ""


def _abbr_from_chapter_slug(slug: str) -> str:
    # Chapter slugs encode the series abbreviation before the chapter/vol
    # marker: "wil-chapter-1" -> WIL, "mwcd-chapter-1-1" -> MWCD,
    # "rgs-vol-8-part-27-end" -> RGS. Title initials alone would miss
    # WIL (when-i-left-i) and OSO (our-summer-isnt-over).
    parts = [p for p in slug.split("-") if p]
    for idx, part in enumerate(parts):
        if part in {"chapter", "ch", "vol", "prologue", "epilogue", "part"} and idx:
            joined = "".join(parts[:idx])
            return joined.upper() if joined.isalpha() and 2 <= len(joined) <= 10 else ""
    return ""


def _derive_series_abbr(slug: str, title: str, chapter_slugs: list[str]) -> str:
    for cslug in chapter_slugs:
        abbr = _abbr_from_chapter_slug(cslug)
        if abbr:
            return abbr
    return _initials_abbr(slug) or _initials_abbr(title)


class CherrymistCrawler(BasicBrowserTemplate):
    base_url: ClassVar[str | list[str]] = ["https://cherrymist.cafe/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._popular_cache: list[dict[str, Any]] | None = None
        self._series_abbr = ""

    # -- catalogue (search / browse) ----------------------------------- #

    def _result(self, item: dict[str, Any]) -> SearchResult | None:
        slug = item.get("slug")
        if not slug:
            return None
        info_bits = [
            str(item["author_name"]).strip() if item.get("author_name") else "",
            f"{item['total_chapters']} chapters" if item.get("total_chapters") else "",
            str(item["story_status"]).capitalize() if item.get("story_status") else "",
        ]
        cover = item.get("cover_image_url")
        return SearchResult(
            title=str(item.get("title") or slug),
            url=f"{self.home_url}series/{slug}/",
            info=" · ".join(b for b in info_bits if b) or None,
            cover=self.absolute_url(str(cover)) if cover else None,
        )

    def search_novel_in_soup(self, query: str) -> list[SearchResult]:
        data = self.get_json(f"{self.home_url}api/series?q={quote_plus(query)}")
        if not isinstance(data, list):
            return []
        results = [r for r in (self._result(i) for i in data if isinstance(i, dict))]
        return [r for r in results if r is not None][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        # The API has no pagination: one full-catalog call (cached on this
        # instance), sorted by popularity server-side, then sliced.
        if self._popular_cache is None:
            data = self.get_json(f"{self.home_url}api/series?sort=popular")
            self._popular_cache = (
                [i for i in data if isinstance(i, dict)]
                if isinstance(data, list)
                else []
            )
        results = [r for r in (self._result(i) for i in self._popular_cache)]
        return [r for r in results if r is not None][offset : offset + limit]

    # -- novel info ----------------------------------------------------- #

    def read_novel_info_in_soup(self) -> None:
        self._read_info_from_api()

    def read_novel_info_in_browser(self) -> None:
        # The API is browser-independent; visit once so the browser earns
        # any session cookies, then read the same API.
        self.visit(self.novel_url)
        self._read_info_from_api()

    def _read_info_from_api(self) -> None:
        slug = _slug_of(self.novel_url)
        if not slug:
            raise LNException(f"No series slug in novel URL: {self.novel_url}")
        series = self.get_json(f"{self.home_url}api/series/{slug}")
        if not isinstance(series, dict) or not series.get("title"):
            raise LNException(f"Series not found: {self.novel_url}")

        self.novel_title = str(series["title"]).strip()
        author = series.get("author_name") or series.get("original_author")
        self.novel_author = str(author).strip() if author else ""
        cover = series.get("cover_image_url")
        self.novel_cover = self.absolute_url(str(cover)) if cover else None
        self.novel_synopsis = self._synopsis(series)
        alt = series.get("alternative_title")
        self.alternative_titles = (
            [str(alt).strip()] if alt and str(alt).strip() != self.novel_title else []
        )
        self.genres = [str(g) for g in series.get("genres") or [] if g]
        self.tags = [
            str(t)
            for t in series.get("tags") or []
            if t and not _is_status_flag(str(t))
        ]
        self.status = (
            _STATUS.get(str(series.get("story_status") or "").lower())
            or parse_status(series.get("story_status"))
            or NovelStatus.unknown
        )
        self.is_adult = str(series.get("age_rating") or "") == "18+" or any(
            t.lower() == "smut" for t in self.tags
        )

        translators: list[str] = []
        translator = series.get("translator")
        if isinstance(translator, dict) and translator.get("name"):
            translators.append(str(translator["name"]))
        elif series.get("translator_name"):
            translators.append(str(series["translator_name"]))
        for contrib in series.get("contributors") or []:
            if isinstance(contrib, dict):
                name = contrib.get("name") or contrib.get("username")
                if name and str(name) not in translators:
                    translators.append(str(name))
        self.translators = translators

        series_id = series.get("id")
        chapters_data = self.get_json(
            f"{self.home_url}api/chapters?series_id={series_id}"
        )
        if not isinstance(chapters_data, list):
            raise LNException(f"Chapter list failed for {self.novel_url}")

        def _order(c: dict[str, Any]) -> tuple[int, int, int, int]:
            pos = c.get("story_position")
            seq = c.get("post_seq") or 0
            return (
                1 if pos is None else 0,
                int(pos or 0),
                int(seq),
                int(c.get("id") or 0),
            )

        ordered = sorted((c for c in chapters_data if isinstance(c, dict)), key=_order)

        volumes_data: list[dict[str, Any]] = []
        if any(c.get("volume_id") is not None for c in ordered):
            raw = self.get_json(f"{self.home_url}api/volumes?series_id={series_id}")
            if isinstance(raw, list):
                volumes_data = [v for v in raw if isinstance(v, dict)]
                volumes_data.sort(key=lambda v: int(v.get("volume_number") or 0))

        locked = 0
        seen: set[str] = set()
        included: list[tuple[dict[str, Any], Any]] = []
        for c in ordered:
            if c.get("price_type") == "locked" or c.get("has_access_password"):
                locked += 1
                continue
            cslug = c.get("slug")
            if not cslug or cslug in seen:
                continue
            seen.add(cslug)
            included.append((c, c.get("volume_id")))

        self._series_abbr = _derive_series_abbr(
            slug,
            self.novel_title,
            [str(c.get("slug") or "") for c, _vid in included],
        )

        volume_ids = {vid for _, vid in included if vid is not None}
        volume_seq: dict[Any, int] = {}
        self.volumes = []
        for vol in volumes_data:
            vid = vol.get("id")
            if vid in volume_ids:
                volume_seq[vid] = len(self.volumes) + 1
                self.volumes.append(
                    Volume(
                        id=len(self.volumes) + 1,
                        title=str(vol.get("title") or "").strip(),
                    )
                )
        grouped = bool(volume_seq)
        if not grouped:
            self.volumes = [Volume(id=1)]

        for c, vid in included:
            if vid in volume_seq:
                chapter_volume: int | None = volume_seq[vid]
            elif grouped:
                chapter_volume = next(iter(volume_seq.values()))
            else:
                chapter_volume = 1
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    volume=chapter_volume,
                    url=f"{self.home_url}chapter/{c['slug']}/",
                    title=_clean_title(str(c.get("title") or ""), self._series_abbr),
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def _synopsis(self, series: dict[str, Any]) -> str:
        raw = str(series.get("synopsis") or "")
        lines: list[str] = []
        if raw.strip():
            # Plain-text synopses carry no <p> tags: their paragraphs are
            # separated by blank lines (\r\n\r\n), which a soup-text
            # fallback would collapse into one paragraph. Mixed synopses
            # exist too (rgs is plain text with one stray
            # <p>* * *</p> scene break, which a "<p> present" branch would
            # keep as the whole synopsis), so turn <p> boundaries into
            # blank lines first, then split uniformly on blank lines.
            with_breaks = re.sub(
                r"</p\s*>|<p\b[^>]*>", "\r\n\r\n", raw, flags=re.IGNORECASE
            )
            lines = [
                self.make_soup(part).get_text(" ", strip=True)
                if "<" in part
                else part.strip()
                for part in re.split(r"\r?\n\s*\r?\n", with_breaks)
                if part.strip()
            ]
            lines = [line for line in lines if line]
        if not lines and series.get("short_synopsis"):
            lines = [str(series["short_synopsis"]).strip()]
        cleaned = [
            re.sub(r"\s+", " ", _FCNT_RE.sub("", line)).strip() for line in lines
        ]
        return "\n".join(line for line in cleaned if line)

    # -- chapter body (browser only) ------------------------------------ #

    def download_chapter_body_in_soup(self, chapter: Chapter) -> str:
        # /api/chapters/<id> is glyph-ciphered PUA text; only the page's
        # own JS reveal (POST .../reveal, 403 outside the page session)
        # renders real prose, so bodies always take the browser pass.
        raise FallbackToBrowser("Chapter bodies are ciphered outside the browser")

    def download_chapter_body_in_browser(self, chapter: Chapter) -> str:
        self.visit(chapter.url)
        if not getattr(self, "_series_abbr", ""):
            self._series_abbr = _abbr_from_chapter_slug(
                _slug_of(chapter.url)
            ) or _derive_series_abbr(_slug_of(self.novel_url), "", [])
        deadline = time.monotonic() + _REVEAL_TIMEOUT
        container: Tag | None = None
        while True:
            soup = self.browser.soup
            try:
                container = self._body_container(soup, chapter.url)
            except LNException:
                # A candidate may appear as the page settles; keep polling
                # until the deadline, then surface "No chapter body".
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
                continue
            if self._body_ready(container):
                break
            if time.monotonic() >= deadline:
                if not container.find_all("p"):
                    raise LNException(f"No chapter body: {chapter.url}")
                raise LNException(
                    f"Chapter body did not reveal within {_REVEAL_TIMEOUT:.0f}s: {chapter.url}"
                )
            time.sleep(0.5)

        assert container is not None  # noqa: S101 -- narrowed by the loop exit above
        self._prune_container(container, chapter, self._series_abbr)
        body = _strip_watermark(self.cleaner.extract_contents(container))
        if _PUA_RE.search(body):
            raise LNException(f"Chapter body still ciphered: {chapter.url}")
        if len(body.strip()) < 100:
            raise LNException(f"Chapter body empty after reveal: {chapter.url}")
        return body

    @staticmethod
    def _body_container(soup: Any, chapter_url: str) -> Tag:
        # div.rich-content matches the series-level translator NOTE first
        # (small muted block) and the chapter only inside the reader body;
        # scope to the reader, else take the candidate holding the most
        # prose paragraphs. No page-wide "largest div" fallback.
        scoped = soup.select_one("div.cm-reader-body div.rich-content")
        if isinstance(scoped, Tag):
            # The reader container renders empty (spinner) before the
            # ciphered prose is inserted and revealed (~1-2 s live): return
            # it as-is so the poll waits, instead of falling back to the
            # translator note, which has plain text and would pass ready.
            return scoped
        candidates = [
            c
            for c in soup.select("div.rich-content")
            if isinstance(c, Tag)
            and c.find_all("p")
            # Excluding the muted series-note block: while the chapter is
            # not yet inserted it is the only candidate with <p>s.
            and "text-muted-foreground" not in (c.get("class") or [])
        ]
        if not candidates:
            raise LNException(f"No chapter body: {chapter_url}")
        return max(candidates, key=lambda c: len(c.find_all("p")))

    @staticmethod
    def _body_ready(container: Tag) -> bool:
        # PUA is the cipher signal: ready once the container has some text
        # and no PUA. A length/paragraph threshold here would reject
        # legitimately short chapters (epilogues, … Part 27 : End) at the
        # deadline; the <100 length floor still applies after the loop.
        text = container.get_text()
        if _PUA_RE.search(text):
            return False
        return bool(_strip_watermark(text).strip())

    @staticmethod
    def _prune_container(container: Tag, chapter: Chapter, abbr: str = "") -> None:
        for p in container.find_all("p"):
            text = _strip_watermark(p.get_text(" ", strip=True)).strip()
            if text.startswith(_SUPPORT_LINE):
                p.decompose()
        first_p = container.find("p")
        if isinstance(first_p, Tag):
            first_text = _clean_title(
                _strip_watermark(first_p.get_text(" ", strip=True)), abbr
            )
            if first_text and first_text.rstrip(".").lower() == _clean_title(
                chapter.title or "", abbr
            ).lower().rstrip("."):
                first_p.decompose()
