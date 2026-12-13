"""Whimsical Stargazers (whimsical-stargazers.net): Next.js App Router site.

- Catalog: /novels, one page with every novel in the Next.js RSC payload ("novels" array):
  title, author, translator, description, genre, tags, status, volume names, cover.
  There is no site search, so search filters this catalog locally.
- Chapters: /novels/<slug>, RSC "chapters" array in reading order. Chapters with
  earlyAccess set are paywalled (Patreon-style tier): skipped, not fetched. Their page
  renders no article. Split chapters have a slug such as v2-ch-9-1-pt1.
- Bodies: plain <p> blocks inside the chapter page's <article>.
- Volumes: the catalog's "volumes" map (number -> name); chapters reference the number.
- "Web Novel" / "Light Novel" genres are the edition label, not tags.
"""

import logging
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_payload, rsc_value

logger = logging.getLogger(__name__)

_SITE = "https://www.whimsical-stargazers.net"
_EDITIONS = {"Web Novel", "Light Novel", "Raw", "Official translation"}
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _slug(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


class WhimsicalStargazersCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://www.whimsical-stargazers.net/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- catalog -----------------------------------------------------

    def _novels(self) -> list[dict[str, Any]]:
        page = self.get_response(f"{_SITE}/novels").text
        novels = rsc_value(rsc_payload(page), '"novels":[')
        if not isinstance(novels, list):
            raise LNException("Catalog payload not found on /novels")
        return [n for n in novels if isinstance(n, dict) and n.get("slug")]

    def _novel_url(self, slug: str) -> str:
        return f"{_SITE}/novels/{slug}"

    def _cover(self, novel: dict[str, Any]) -> str | None:
        path = novel.get("coverImage")
        return self.absolute_url(path, _SITE + "/") if path else None

    def _search_result(self, novel: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(novel.get("title") or "").strip(),
            url=self._novel_url(novel["slug"]),
            info=novel.get("status") or None,
            cover=self._cover(novel),
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._novels()
            if q in (n.get("title") or "").lower()
            or q in (n.get("author") or "").lower()
        ]
        return [self._search_result(n) for n in hits[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._search_result(n) for n in self._novels()[offset : offset + limit]]

    # ---- novel page --------------------------------------------------

    def read_novel_info(self) -> None:
        slug = _slug(self.novel_url)
        matches = [n for n in self._novels() if n.get("slug") == slug]
        if not matches:
            raise LNException(f"Novel not in catalog: {slug}")
        novel = matches[0]

        self.novel_title = (novel.get("title") or "").strip()
        self.novel_author = (novel.get("author") or "").strip()
        self.novel_cover = self._cover(novel)
        self.novel_synopsis = "\n".join(
            line.strip()
            for line in (novel.get("description") or "").splitlines()
            if line.strip()
        )
        self.status = _STATUS.get(
            (novel.get("status") or "").lower(), NovelStatus.unknown
        )

        raw_genre = novel.get("genre") or []
        if isinstance(raw_genre, str):
            raw_genre = [raw_genre]
        genres = [g.strip() for g in raw_genre if isinstance(g, str) and g.strip()]
        editions = [g for g in genres if g in _EDITIONS]
        if editions:
            self.novel_edition = editions[0]
        tags = [g for g in genres if g not in _EDITIONS] + list(novel.get("tags") or [])
        self.novel_tags = list(
            dict.fromkeys(t.strip() for t in tags if t and t.strip())
        )

        translator = (novel.get("translator") or "").strip()
        if translator:
            self.translators = [translator]

        chapters_raw = rsc_value(
            rsc_payload(self.get_response(self._novel_url(slug)).text), '"chapters":['
        )
        if not isinstance(chapters_raw, list):
            raise LNException(f"Chapter payload not found: {slug}")

        locked = [c for c in chapters_raw if c.get("earlyAccess")]
        open_chapters = [c for c in chapters_raw if not c.get("earlyAccess")]
        if locked:
            logger.info(
                "%s: skipped %d early-access chapters of %d",
                slug,
                len(locked),
                len(chapters_raw),
            )

        names = {
            int(k): v
            for k, v in (novel.get("volumes") or {}).items()
            if str(k).isdigit()
        }
        used: list[int] = []
        for c in open_chapters:
            vol = c.get("volume")
            if vol is not None and vol not in used:
                used.append(vol)
        for vol in sorted(used):
            title = (names.get(vol) or f"Volume {vol}").strip()
            self.volumes.append(Volume(id=vol, title=title))

        for c in open_chapters:
            vol = c.get("volume")
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{self._novel_url(slug)}/{c['slug']}",
                    title=(c.get("title") or "").strip(),
                    volume=vol,
                    volume_title=(names.get(vol) or f"Volume {vol}").strip()
                    if vol is not None
                    else None,
                )
            )
        logger.info(
            "%s: %d chapters in %d volumes", slug, len(self.chapters), len(self.volumes)
        )

    # ---- chapter body ------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        article = soup.find("article")
        if article is None:
            raise LNException(f"No article on chapter page: {chapter.url}")
        body = self.cleaner.extract_contents(article)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return body
