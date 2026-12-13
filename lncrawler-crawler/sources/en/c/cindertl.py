"""CinderTL (cindertl.com): English translations, Next.js front end over a JSON API.

- Catalog: ``/api/novels`` returns every novel with its metadata (author, cover,
  synopsis HTML, comma-separated tags, status, chapter counts). Slug and id come
  from there; no HTML scraping.
- Chapter list: ``/api/chapters/published/<id>``. ``is_premium`` marks paywalled
  chapters; ``freed_at`` set means the chapter was released for free.
- Locked: chapters with ``is_premium`` and no ``freed_at`` are skipped and counted
  in the log. Discord-only bonus chapters (``/api/discord/bonus-novels``) are not in
  the published list; they are counted in the log and never fetched.
- Body: ``/api/chapters/content/<chapter id>``. A locked chapter answers with a
  500-character preview and ``locked: true``; raised as LockedChapter (skipped and
  logged by the core), never returned as text. Credit and visit-site lines are
  watermarks and are stripped from bodies.
"""

import html
import logging
import re
import unicodedata
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_SITE = "https://www.cindertl.com"
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}
_SEPARATOR = re.compile(r"^[-_*\s]{3,}$")
_INVISIBLE = re.compile("[\u00ad\u200b\u200e\u200f\u2060\ufeff]")
_LOOKALIKES = str.maketrans(
    {
        "\u0421": "C",
        "\u0441": "c",
        "\u0456": "i",
        "\u0435": "e",
        "\u043e": "o",
        "\u0440": "p",
        "\u0422": "T",
        "\u0430": "a",
        "\u0443": "y",
        "\u0445": "x",
        "\u0455": "s",
    }
)
# A watermark paragraph names the site AND carries a credit or visit cue, so prose such as
# "Cinder translations of the old scrolls..." is kept. "(End of the Chapter)" is removed
# wherever it appears (it can prefix a translator note in the same paragraph).
_WATERMARK = re.compile(r"cinder\s*(?:tl|translations?)\b", re.IGNORECASE)
_WATERMARK_CUE = re.compile(
    r"\b(?:visit\b|support\b|patreon|ko-?fi|translator\s*:|https?://|www\."
    r"|read(?:ing)?\s+(?:at|on)\b|read\s+the\s+(?:latest|newest)\b)"
    r"|cinder\s*tl\s*(?:\.|\(\s*dot\s*\)|\bdot\b)\s*com\b",
    re.IGNORECASE,
)
_END_MARK = re.compile(r"\(\s*end of (?:the )?chapter\s*\)\s*", re.IGNORECASE)


def _is_watermark(text: str) -> bool:
    folded = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text)).translate(
        _LOOKALIKES
    )
    return (
        len(folded) <= 300
        and bool(_WATERMARK.search(folded))
        and bool(_WATERMARK_CUE.search(folded))
    )


def _slug_of(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


class CinderTLCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://www.cindertl.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- API helpers -------------------------------------------------

    def _novels(self) -> list[dict[str, Any]]:
        data = self.get_json(f"{_SITE}/api/novels")
        novels = data.get("novels") if isinstance(data, dict) else None
        if not isinstance(novels, list) or not novels:
            raise LNException("Novel catalog missing from /api/novels")
        return novels

    def _search_result(self, n: dict[str, Any]) -> SearchResult:
        info = (
            f"{n.get('status') or 'unknown'} · {n.get('chapter_count') or 0} chapters"
        )
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=f"{_SITE}/novel/{n['slug']}",
            info=info,
            cover=n.get("cover_image") or None,
        )

    # ---- listings ----------------------------------------------------

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._novels()
            if q in (n.get("title") or "").lower()
            or q in (n.get("raw_title") or "").lower()
        ]
        return [self._search_result(n) for n in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        novels = self._novels()
        return [self._search_result(n) for n in novels[offset : offset + limit]]

    # ---- novel page --------------------------------------------------

    def read_novel_info(self) -> None:
        slug = _slug_of(self.novel_url)
        meta = next((n for n in self._novels() if n.get("slug") == slug), None)
        if meta is None:
            raise LNException(f"Novel not in catalog: {slug}")

        self.novel_title = (meta.get("title") or "").strip()
        self.novel_author = (meta.get("author_name") or "").strip()
        self.novel_cover = meta.get("cover_image") or None
        self.status = _STATUS.get(
            (meta.get("status") or "").lower(), NovelStatus.unknown
        )

        raw_title = (meta.get("raw_title") or "").strip()
        self.alternative_titles = (
            [raw_title] if raw_title and raw_title != self.novel_title else []
        )

        tags = [t.strip() for t in (meta.get("tags") or "").split(",") if t.strip()]
        synopsis = self._synopsis(meta.get("synopsis") or "")
        self.novel_tags = tags
        self.novel_synopsis = synopsis

        self.volumes = [Volume(id=1)]
        novel_id = meta["id"]
        rows = self.get_json(f"{_SITE}/api/chapters/published/{novel_id}")
        rows = rows.get("chapters") if isinstance(rows, dict) else None
        if not isinstance(rows, list):
            raise LNException(f"Chapter list missing for novel {novel_id}")

        locked = 0
        for row in sorted(rows, key=lambda r: r.get("chapter_number") or 0):
            if row.get("is_premium") and not row.get("freed_at"):
                locked += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/api/chapters/content/{row['id']}",
                    title=(row.get("title") or "").strip(),
                    volume=1,
                )
            )

        bonus = self._discord_bonus_count(novel_id)
        logger.info(
            "%s: %d free chapters, skipped %d locked, %d Discord-only bonus chapters not fetched",
            slug,
            len(self.chapters),
            locked,
            bonus,
        )

    def _discord_bonus_count(self, novel_id: int) -> int:
        try:
            data = self.get_json(f"{_SITE}/api/discord/bonus-novels")
            counts = data.get("counts") if isinstance(data, dict) else None
            return int((counts or {}).get(str(novel_id), 0) or 0)
        except Exception as e:  # informational only  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.debug("Discord bonus count unavailable: %s", e)
            return 0

    def _synopsis(self, raw: str) -> str:
        """Blurb as plain paragraphs; the site's 'Synopsis:' heading paragraph is dropped."""
        soup = self.make_soup(raw)
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not any(paras) and soup.get_text(strip=True):
            paras = [soup.get_text(" ", strip=True)]
        paras = [t for t in paras if t and t.lower() != "synopsis:"]
        return "\n".join(paras)

    # ---- body --------------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        data = self.get_json(chapter.url, headers={"Referer": f"{_SITE}/"})
        if not isinstance(data, dict):
            raise LNException(f"Unexpected chapter payload: {chapter.url}")
        if data.get("locked") or data.get("access") == "locked":
            # Live API: 500-character preview with locked=true; never used as text.
            raise LockedChapter(f"Chapter is locked: {chapter.url}")
        content = data.get("content") or ""
        if not content.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return self._body_html(content)

    def _body_html(self, content: str) -> str:
        soup = self.make_soup(content)
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        if not any(paras):
            paras = [line.strip() for line in soup.get_text("\n").split("\n")]
        paras = [_END_MARK.sub("", _INVISIBLE.sub("", t)).strip() for t in paras]
        paras = [
            t for t in paras if t and not _SEPARATOR.match(t) and not _is_watermark(t)
        ]
        return "".join(f"<p>{html.escape(t, quote=False)}</p>" for t in paras)
