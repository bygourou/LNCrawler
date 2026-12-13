"""dawn-translations.com (Dawn) — English human translations, SvelteKit.

Routes (GET, no login, Referer sent):
- Catalogue: ``/api/novels/catalog`` -> ``{"projects": [...]}``, one request for all novels.
  Carries title, author, synopsis, cover, genres, tags, ``chapters_translated``.
- Novel details: ``/api/novels/details?slug=<slug>`` -> ``{"project": {...}, ...}``.
  Gives the project id, ``completed`` and a full synopsis.
- Chapter list: ``/api/novels/chapters?projectId=<id>`` -> ``{"chapters": [...]}`` with
  ``index``, ``title``, ``free``.
- Chapter body: ``/novel/<slug>/<index>/__data.json``, a SvelteKit devalue payload. The
  chapter object is ``{"chapter": {"content": "<span>line</span>...", "free": ...}}``.

Paywall, per novel: each chapter has a ``free`` flag. Locked chapters (``free`` false)
are skipped from the table of contents and counted in the log. Their body is only a
~500-character teaser, so they are never fetched. Most novels are free in full, but a
few have a locked tail (the paid "early access" chapters).

Titles: many chapter titles carry a generated prefix such as ``0121 <novel> -121``. They
are reduced to ``Chapter 121``.

Not on the site: translators, alternative titles, original publisher, adult flag, volumes.
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult
from lncrawl.utils.devalue import devalue_loads

logger = logging.getLogger(__name__)

_GENERATED_TITLE = re.compile(
    r"^\d{4}\s+.*?\s*-\s*(?:Chapter\s*)?(\d+)\s*$", re.IGNORECASE
)
# "<novel title> Chapter 16": the site repeats the novel title in each chapter title.
_NOVEL_PREFIXED_TITLE = re.compile(r"^.+\s+Chapter\s*(\d+)\s*$", re.IGNORECASE)
# Markdown heading marker at the start of a paragraph.
_MD_HEADING = re.compile(r"^\s*(#{1,6})\s+")


def _devalue_chapter(payload: dict[str, Any]) -> dict[str, Any] | None:
    """The ``chapter`` object of a route's ``__data.json`` payload, or None."""
    for node in payload.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") != "data":
            continue
        arr = node.get("data") or []
        root = devalue_loads(arr)
        if isinstance(root, dict) and isinstance(root.get("chapter"), dict):
            return root
    return None


class DawnTranslationsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://dawn-translations.com/"]
    language = "en"

    _catalog_cache: list[dict[str, Any]] | None = None

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- API helpers ----------------------------------------------------- #

    def _api(self, path: str) -> Any:
        return self.get_json(
            self.absolute_url(path), headers={"Referer": self.home_url}
        )

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            data = self._api("/api/novels/catalog")
            self._catalog_cache = [
                p for p in (data.get("projects") or []) if p.get("slug")
            ]
        return self._catalog_cache

    def _novel_slug(self) -> str:
        parts = [p for p in self.novel_url.split("?")[0].split("/") if p]
        if "novel" in parts and parts.index("novel") + 1 < len(parts):
            return parts[parts.index("novel") + 1]
        raise LNException(f"No novel slug in {self.novel_url}")

    def _result(self, p: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=p.get("title", "").strip(),
            url=self.absolute_url(f"/novel/{p['slug']}"),
            info=f"{p.get('chapters_translated') or 0} chapters",
            cover=p.get("cover") or None,
        )

    # -- listings -------------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        """Title or author substring match against the catalogue (the site has no search API)."""
        q = query.strip().lower()
        hits = [
            p
            for p in self._catalog()
            if q in (p.get("title") or "").lower()
            or q in (p.get("author") or "").lower()
        ]
        return [self._result(p) for p in hits]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(p) for p in self._catalog()[offset : offset + limit]]

    # -- novel ----------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = self._novel_slug()
        details = self._api(f"/api/novels/details?slug={slug}").get("project") or {}
        project_id = details.get("id")
        if not project_id:
            raise LNException(f"No project id for {slug}")
        entry = next((p for p in self._catalog() if p.get("slug") == slug), {})

        self.novel_title = (details.get("title") or entry.get("title") or "").strip()
        self.novel_author = (details.get("author") or entry.get("author") or "").strip()
        self.novel_cover = details.get("cover") or entry.get("cover") or None
        self.novel_synopsis = (
            details.get("synopsis") or entry.get("synopsis") or ""
        ).strip()
        self.novel_tags = list(
            dict.fromkeys(
                t.strip()
                for t in (entry.get("genres") or []) + (entry.get("tags") or [])
                if t and t.strip()
            )
        )
        self.status = (
            NovelStatus.completed if details.get("completed") else NovelStatus.ongoing
        )

        chapters = (
            self._api(f"/api/novels/chapters?projectId={project_id}").get("chapters")
            or []
        )
        ordered = sorted(chapters, key=lambda c: c.get("index") or 0)
        locked = 0
        seen = set()
        for c in ordered:
            if not c.get("free"):
                locked += 1
                continue
            index = c.get("index")
            url = self.absolute_url(f"/novel/{slug}/{index}")
            if index is None or url in seen:
                continue
            seen.add(url)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=self._chapter_title(c.get("title") or ""),
                )
            )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", slug, locked)

    @staticmethod
    def _chapter_title(raw: str) -> str:
        title = " ".join(raw.split())
        m = _GENERATED_TITLE.match(title) or _NOVEL_PREFIXED_TITLE.match(title)
        if m:
            return f"Chapter {int(m.group(1))}"
        return title

    # -- chapter body ---------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        payload = self.get_json(
            chapter.url.rstrip("/") + "/__data.json",
            headers={"Referer": self.novel_url},
        )
        obj = _devalue_chapter(payload)
        if not obj:
            raise LNException(f"No chapter data: {chapter.url}")
        ch = obj["chapter"]
        if not ch.get("free"):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        html = ch.get("content") or ""
        if not html.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        soup = self.make_soup(html)
        # Each line is a <span>; one line per paragraph.
        for span in soup.select("span"):
            span.name = "p"
            span.attrs = {}
        # Markdown headings left in the text. A single "#" line repeats the novel title and is
        # dropped; "##" markers are removed and the text kept (duplicate chapter heading: C1).
        for p in list(soup.find_all("p")):
            first = p.find(string=True)
            m = _MD_HEADING.match(str(first)) if first is not None else None
            if not m:
                continue
            if len(m.group(1)) == 1:
                p.decompose()
            elif first is not None:
                first.replace_with(str(first)[m.end() :])
        return self.cleaner.extract_contents(soup.body or soup)
