"""estar.jp (エブリスタ / EveryStar) — Japanese user-submitted web novel site.

Route (live-verified 2026-12-13 on novels 56, 26606852 and 41):

- Chapter bodies are plain server-rendered HTML, no key, login or browser:
  ``/novels/<id>/viewer/?page=<N>`` carries the prose in ``.mainBody .content``
  (ruby ``<rt>``/``<rp>`` annotations are dropped, the base kanji kept).  The
  old "body is devalue-encoded" note was wrong about the body: it is the
  *listing* data (search/ranking) that exists only inside the ``__NUXT_DATA__``
  devalue payload, and that payload is decoded with the shared devalue helper.
- The TOC at ``/novels/<id>/episodes`` (30 entries per page, ``?page=N``) lists
  each episode with the viewer page it *starts* on (``.episodeList .item``:
  ``.label`` title, ``.meta`` start page).  An episode spans every viewer page
  from its start to the page before the next episode's start; the last
  episode ends at the work's total page count (「全Nエピソード Mページ」 on
  the novel page).  The start page itself is a title-only page
  (``h1.titleOnly.subject``), the following pages hold the prose, and pages
  past the end clamp to the last page.  One episode can therefore mean a
  dozen viewer GETs.
- Search (``/novels?keyword=``) and the general ranking
  (``/novels/ranking?ranking_type=all&ranking_axis_type=general_popular``,
  30 per page) render no work links server-side; both are read from the
  devalue payload's work records (``workId``/``title``/``coverImageName``).
- The TOC is flat — the site groups nothing into volumes, so every work is
  a single ``Volume 1``.  TOC entries with a lock marker or a non-numeric
  page number are locked and skipped (counted in the log); a chapter whose
  fetched pages carry no prose but a paywall notice raises ``LockedChapter``.
  The 3 novels measured live had 0 locked chapters.
- ``is_adult`` is per novel: set when the work carries the site's
  過激表現 restriction label (``span.-restricted`` / ``isRestricted``).

Politeness: each viewer page is ~600 KB and robots.txt asks for
``Crawl-delay: 3``, so the executor is rate-limited to 3 s between requests.
Never raise the rate; a full novel is hundreds of requests.
"""

import html as html_lib
import json
import logging
import re
from typing import Any, ClassVar

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.devalue import devalue_loads

logger = logging.getLogger(__name__)

_NOVEL_ID = re.compile(r"/novels/(\d+)")
_NUXT_DATA = re.compile(
    r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)
_PAGE_RE = re.compile(r"(\d+)\s*ページ")
_EP_COUNT_RE = re.compile(r"全\d+エピソード")
_STATUS = {
    "連載中": NovelStatus.ongoing,
    "完結": NovelStatus.completed,
    "休載中": NovelStatus.hiatus,
    "休載": NovelStatus.hiatus,
    "休止中": NovelStatus.hiatus,
    "終了": NovelStatus.completed,
}
_WRITING_STATUS = {
    "writing": "連載中",
    "finished": "完結",
    "paused": "休載中",
}
_ADULT_LABELS = {"過激表現", "R18", "18禁", "成人向け"}
_PAYWALL_MARKERS = ("有料", "購入", "課金", "EXコース")
_RANKING_PAGE_SIZE = 30
_MAX_SEARCH_PAGES = 2
_MAX_RANKING_PAGES = 10
_MAX_EPISODE_PAGES = 500
_MAX_CHAPTER_VIEWER_PAGES = 1000


def _collect_works(
    node: Any, out: list[dict[str, Any]], seen: set[str], visited: set[int]
) -> None:
    """Collect devalue work records (dicts with workId/title), order-unique."""
    if isinstance(node, dict):
        if id(node) in visited:
            return
        visited.add(id(node))
        work_id = node.get("workId")
        title = node.get("title")
        if work_id and title:
            key = str(work_id)
            if key not in seen:
                seen.add(key)
                out.append(node)
            return
        for value in node.values():
            _collect_works(value, out, seen, visited)
    elif isinstance(node, list):
        if id(node) in visited:
            return
        visited.add(id(node))
        for value in node:
            _collect_works(value, out, seen, visited)


class EstarCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://estar.jp/"]
    language = "ja"

    def initialize(self) -> None:
        self.init_executor(ratelimit=3)
        self._ranges: dict[int, int] | None = None

    # -- helpers ------------------------------------------------------- #

    def _novel_id(self, url: str) -> str:
        match = _NOVEL_ID.search(url or "")
        if not match:
            raise LNException(f"No estar novel id in {url!r}")
        return match.group(1)

    def _works(self, url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        text = self.get_response(url, params=params).text
        match = _NUXT_DATA.search(text)
        if not match:
            logger.warning("estar: no Nuxt payload at %s", url)
            return []
        try:
            data = devalue_loads(json.loads(match.group(1)))
        except (TypeError, ValueError) as exc:
            raise LNException("Cannot decode the site payload") from exc
        out: list[dict[str, Any]] = []
        _collect_works(data, out, set(), set())
        return [w for w in out if w.get("isPicture") is not True]

    def _result(self, work: dict[str, Any]) -> SearchResult | None:
        if work.get("isAiGenerated") is True:
            return None
        work_id = str(work.get("workId") or "")
        title = str(work.get("title") or "").strip()
        if not work_id or not title:
            return None
        info_parts: list[str] = []
        status = _WRITING_STATUS.get(str(work.get("writingStatus") or ""))
        if status:
            info_parts.append(status)
        catchphrase = str(work.get("catchphrase") or "").strip()
        if catchphrase:
            info_parts.append(catchphrase[:60])
        cover_name = str(work.get("coverImageName") or "").strip()
        preset_name = str(work.get("coverPresetImageName") or "").strip()
        cover = (
            f"https://img.estar.jp/public/user_upload/{cover_name}"
            if cover_name
            else f"https://img.estar.jp/public/novel_cover_preset/{preset_name}"
            if preset_name
            else None
        )
        return SearchResult(
            title=title,
            url=f"{self.home_url}novels/{work_id}",
            info=" | ".join(info_parts) or None,
            cover=cover,
        )

    def _episodes(self, novel_id: str) -> tuple[list[tuple[str, int]], int]:
        """(title, start viewer page) per episode, plus the locked count."""
        episodes: list[tuple[str, int]] = []
        seen_pages: set[int] = set()
        locked = 0
        for page in range(1, _MAX_EPISODE_PAGES + 1):
            url = f"{self.home_url}novels/{novel_id}/episodes"
            soup = (
                self.get_soup(url)
                if page == 1
                else self.get_soup(url, params={"page": page})
            )
            added = 0
            for item in soup.select(".episodeList .item"):
                label = item.select_one(".label")
                meta = item.select_one(".meta")
                title = (
                    label.get_text(" ", strip=True) if isinstance(label, Tag) else ""
                )
                meta_text = (
                    meta.get_text(" ", strip=True) if isinstance(meta, Tag) else ""
                )
                classes = " ".join(str(c) for c in (item.get("class") or [])).lower()
                if not title or not meta_text.isdigit() or "lock" in classes:
                    locked += 1
                    continue
                start = int(meta_text)
                if start in seen_pages:
                    continue
                seen_pages.add(start)
                episodes.append((title, start))
                added += 1
            if added == 0:
                break
        episodes.sort(key=lambda e: e[1])
        return episodes, locked

    def _total_pages(self, soup: BeautifulSoup) -> int | None:
        """Total viewer pages from the TOC header (「全Nエピソード Mページ」)."""
        for node in soup.find_all(string=_EP_COUNT_RE):
            parent = node.parent
            for _ in range(6):
                if parent is None:
                    break
                match = _PAGE_RE.search(parent.get_text(" ", strip=True))
                if match:
                    return int(match.group(1))
                parent = parent.parent
        return None

    def _build_ranges(
        self, episodes: list[tuple[str, int]], total_pages: int | None
    ) -> dict[int, int]:
        ranges: dict[int, int] = {}
        for index, (_, start) in enumerate(episodes):
            if index + 1 < len(episodes):
                ranges[start] = episodes[index + 1][1] - 1
            elif total_pages is not None and total_pages >= start:
                ranges[start] = total_pages
        return ranges

    def _paragraphs(self, content: Tag, chapter_url: str) -> list[str]:
        """``.content`` is pre-wrap raw text: one author line per ``<p>``.

        The shared cleaner would trap the newlines inside a single ``<p>``
        per viewer page, so lines are turned into paragraphs here (the
        akatsuki pattern); images stay in reading order.
        """
        paragraphs: list[str] = []
        for node in content.descendants:
            if isinstance(node, NavigableString):
                parent = node.parent
                if isinstance(parent, Tag) and parent.name in ("script", "style"):
                    continue
                for line in str(node).split("\n"):
                    line = line.strip()
                    if line:
                        paragraphs.append(f"<p>{html_lib.escape(line)}</p>")
            elif isinstance(node, Tag) and node.name == "img":
                src = node.get("src") or node.get("data-src")
                if src:
                    url = self.absolute_url(str(src), page_url=chapter_url)
                    paragraphs.append(
                        f'<p><img src="{html_lib.escape(url, quote=True)}" /></p>'
                    )
        return paragraphs

    def _ensure_ranges(self) -> dict[int, int] | None:
        if self._ranges is not None:
            return self._ranges
        novel_id = self._novel_id(self.novel_url)
        episodes, _ = self._episodes(novel_id)
        if not episodes:
            return None
        total = self._total_pages(self.get_soup(self.novel_url))
        self._ranges = self._build_ranges(episodes, total)
        return self._ranges

    # -- Crawler API --------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        results: list[SearchResult] = []
        seen: set[str] = set()
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            params: dict[str, Any] = {"keyword": query}
            if page > 1:
                params["page"] = page
            added = 0
            for work in self._works(f"{self.home_url}novels", params):
                result = self._result(work)
                if result is None or result.url in seen:
                    continue
                seen.add(result.url)
                results.append(result)
                added += 1
            if added == 0 or len(results) >= 50:
                break
        return results[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        skip = max(offset, 0)
        results: list[SearchResult] = []
        seen: set[str] = set()
        page = skip // _RANKING_PAGE_SIZE + 1
        to_skip = skip % _RANKING_PAGE_SIZE
        pages_fetched = 0
        while len(results) < limit and pages_fetched < _MAX_RANKING_PAGES:
            pages_fetched += 1
            works = self._works(
                f"{self.home_url}novels/ranking",
                {
                    "ranking_type": "all",
                    "ranking_axis_type": "general_popular",
                    "page": page,
                },
            )
            added = 0
            for work in works:
                result = self._result(work)
                if result is None or result.url in seen:
                    continue
                seen.add(result.url)
                added += 1
                if to_skip > 0:
                    to_skip -= 1
                    continue
                results.append(result)
                if len(results) >= limit:
                    break
            page += 1
            if added == 0:
                break
        return results

    def _payload_work(self, text: str, novel_id: str) -> dict[str, Any] | None:
        """This novel's devalue work record from a page's ``__NUXT_DATA__``."""
        match = _NUXT_DATA.search(text or "")
        if not match:
            return None
        try:
            data = devalue_loads(json.loads(match.group(1)))
        except TypeError, ValueError:
            return None
        works: list[dict[str, Any]] = []
        _collect_works(data, works, set(), set())
        for work in works:
            if str(work.get("workId") or "") == novel_id:
                return work
        return None

    def read_novel_info(self) -> None:
        self.novel_edition = "Web Novel"
        novel_id = self._novel_id(self.novel_url)
        response = self.get_response(self.novel_url)
        soup = self.make_soup(response.text)
        payload_work = self._payload_work(response.text, novel_id)
        if payload_work is not None and payload_work.get("isAiGenerated") is True:
            self.has_mtl = True
        is_restricted = (
            payload_work is not None and payload_work.get("isRestricted") is True
        )

        heading = soup.select_one(".novelData h1.title") or soup.select_one("h1")
        if not isinstance(heading, Tag):
            raise LNException(f"Cannot parse estar title at {self.novel_url!r}")
        self.novel_title = heading.get_text(" ", strip=True)

        author = soup.select_one(".novelData a.nickname")
        if isinstance(author, Tag) and author.get_text(" ", strip=True):
            self.novel_author = author.get_text(" ", strip=True)
        else:
            og_title = soup.select_one('meta[property="og:title"]')
            og_text = (
                str(og_title.get("content") or "") if isinstance(og_title, Tag) else ""
            )
            self.novel_author = (
                og_text.rsplit("／", 1)[-1].strip() if "／" in og_text else ""
            )

        cover_meta = soup.select_one(
            '.novelData .image meta[itemprop="url"]'
        ) or soup.select_one('meta[property="og:image"]')
        if isinstance(cover_meta, Tag) and cover_meta.get("content"):
            self.novel_cover = self.absolute_url(
                str(cover_meta["content"]), page_url=self.novel_url
            )

        description = soup.select_one('meta[name="description"]')
        if isinstance(description, Tag) and description.get("content"):
            self.novel_synopsis = str(description["content"]).strip()
        else:
            copy = soup.select_one(".novelData .copy")
            if isinstance(copy, Tag):
                self.novel_synopsis = copy.get_text("\n", strip=True)

        bar = soup.select_one(".novelInformationBar") or soup
        genres: list[str] = []
        status = NovelStatus.unknown
        is_adult = False
        for label in bar.select(".labels .label"):
            text = label.get_text(" ", strip=True)
            link = label.select_one("a.tag")
            if isinstance(link, Tag) and text:
                genres.append(text)
            elif text in _STATUS:
                status = _STATUS[text]
            if text in _ADULT_LABELS or "R18" in text:
                is_adult = True
        self.status = status

        tags: list[str] = []
        tags_box = soup.select_one(".tags")
        if isinstance(tags_box, Tag):
            for link in tags_box.select("a.tag"):
                text = link.get_text(" ", strip=True)
                if text and text not in genres and text not in tags:
                    if text in _ADULT_LABELS or "R18" in text:
                        is_adult = True
                    tags.append(text)
        self.is_adult = is_adult or is_restricted
        self.genres = list(dict.fromkeys(genres))
        self.tags = tags
        self.novel_tags = list(dict.fromkeys(self.genres + self.tags))

        episodes, locked = self._episodes(novel_id)
        self._ranges = self._build_ranges(episodes, self._total_pages(soup))
        if locked:
            logger.info("%s: skipped %d locked episode(s)", self.novel_url, locked)

        self.volumes.append(Volume(id=1))
        for title, start in episodes:
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=title,
                    url=f"{self.home_url}novels/{novel_id}/viewer/?page={start}",
                    volume=1,
                )
            )
        logger.info("Found %d chapters for %s", len(self.chapters), self.novel_title)

    def download_chapter_body(self, chapter: Chapter) -> str:
        novel_id = self._novel_id(chapter.url)
        match = re.search(r"[?&]page=(\d+)", chapter.url or "")
        if not match:
            raise LNException(f"No viewer page in {chapter.url}")
        start = int(match.group(1))
        ranges = self._ensure_ranges()
        end = ranges.get(start) if ranges else None

        parts: list[str] = []
        paywalled = False
        previous_html = ""
        page = start
        while page - start < _MAX_CHAPTER_VIEWER_PAGES:
            soup = self.get_soup(
                f"{self.home_url}novels/{novel_id}/viewer/",
                params={"page": page},
            )
            main = soup.select_one(".mainBody")
            content = soup.select_one(".mainBody .content")
            title_only = soup.select_one(".mainBody h1.titleOnly")
            if isinstance(main, Tag) and content is None and title_only is None:
                main_text = main.get_text(" ", strip=True)
                if main_text and any(m in main_text for m in _PAYWALL_MARKERS):
                    paywalled = True
            if isinstance(content, Tag):
                content_html = str(content)
                if end is None and page > start and content_html == previous_html:
                    break  # past the last page the site clamps to it
                previous_html = content_html
                for node in content.select("rt, rp"):
                    node.decompose()
                parts.extend(self._paragraphs(content, chapter.url))
            elif end is None and page > start and title_only is not None:
                break  # next episode's title page
            page += 1
            if end is not None and page > end:
                break

        body = "\n".join(parts)
        if not body and paywalled:
            raise LockedChapter(f"Chapter is locked: {chapter.url}")
        if not body.strip():
            raise LNException(f"No prose: {chapter.url}")
        return body
