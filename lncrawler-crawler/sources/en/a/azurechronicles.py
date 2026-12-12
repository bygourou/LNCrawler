"""Azure Chronicles (azurechronicles.com).

WordPress with the azurechronicles plugin. Paywall is per novel and per chapter:
some novels are fully free, others are partly or fully coin-locked. Each chapter
in the plugin's chapter list carries ``access_reason`` (``free`` or
``login_required``) and ``is_released``; only free, released chapters are kept and
the rest are skipped and counted.

- catalog / novel info: ``/wp-json/azurechronicles/v2/novels`` (sort=views) and
  ``/wp-json/azurechronicles/v2/novels/<id>`` (cover, status, genres, tags);
- search / browse / permalinks: ``/wp-json/wp/v2/ac_novel`` (search, include=ids);
- chapters: ``/wp-json/azurechronicles/v2/novels/<id>/chapters`` (100 per page);
- bodies: ``/wp-json/wp/v2/ac_chapter/<id>`` ``content.rendered``.
"""

import ast
import logging
import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_V2 = "wp-json/azurechronicles/v2/"
_WP = "wp-json/wp/v2/"
_PAGE_CAP = 10
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(x) for x in value]
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            return [str(x) for x in ast.literal_eval(value)]
        except ValueError, SyntaxError:
            return []
    return []


class AzureChroniclesCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://azurechronicles.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- helpers ------------------------------------------------------- #

    def _novel_page(self, page: int, per_page: int = 50, sort: str = "") -> list[Any]:
        url = f"{self.home_url}{_V2}novels?per_page={per_page}&page={page}"
        if sort:
            url += f"&sort={sort}"
        data = self.get_json(url)
        return ((data or {}).get("data") or {}).get("items") or []

    def _permalinks(
        self, ids: list[int], post_type: str = "ac_novel"
    ) -> dict[int, str]:
        out: dict[int, str] = {}
        for i in range(0, len(ids), 100):
            batch = ",".join(str(x) for x in ids[i : i + 100])
            data = self.get_json(
                f"{self.home_url}{_WP}{post_type}?include={batch}&per_page=100&_fields=id,link"
            )
            for row in data or []:
                if row.get("link"):
                    out[int(row["id"])] = row["link"]
        return out

    # -- listings ------------------------------------------------------ #

    def search_novel(self, query: str) -> list[SearchResult]:
        data = self.get_json(
            f"{self.home_url}{_WP}ac_novel?search={quote_plus(query)}&per_page=50&_fields=id,link,title"
        )
        out: list[SearchResult] = []
        for row in data or []:
            if not row.get("link"):
                continue
            out.append(
                SearchResult(
                    title=unescape(
                        (row.get("title") or {}).get("rendered", "")
                    ).strip(),
                    url=row["link"],
                    info="",
                )
            )
        return out[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        per = 50
        first = offset // per + 1
        last = (offset + limit - 1) // per + 1
        items: list[Any] = []
        for page in range(first, last + 1):
            got = self._novel_page(page, per_page=per, sort="views")
            if not got:
                break
            items += got
            if len(got) < per:
                break
        window = items[offset - (first - 1) * per :][:limit]
        links = self._permalinks([int(i["id"]) for i in window])
        out: list[SearchResult] = []
        for i in window:
            nid = int(i["id"])
            if nid not in links:
                continue
            out.append(
                SearchResult(
                    title=unescape(i.get("title", "")).strip(),
                    url=links[nid],
                    info=f"{i.get('status', '')}, {i.get('chapter_count', '')} chapters".strip(
                        ", "
                    ),
                )
            )
        return out

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        slug = urlparse(self.novel_url).path.rstrip("/").split("/")[-1]
        wp = self.get_json(
            f"{self.home_url}{_WP}ac_novel?slug={quote_plus(slug)}&_fields=id,link,content,title"
        )
        if not wp:
            raise LNException(f"No novel found for {self.novel_url}")
        nid = int(wp[0]["id"])

        info = (
            (self.get_json(f"{self.home_url}{_V2}novels/{nid}") or {}).get("data")
        ) or {}
        self.novel_title = unescape(info.get("title") or "").strip()
        self.novel_cover = info.get("cover_url") or None
        self.novel_tags = []
        for raw in _as_list(info.get("genres")) + _as_list(info.get("tags")):
            tag = raw.lstrip("#").strip()
            if tag and tag not in self.novel_tags:
                self.novel_tags.append(tag)
        self.status = _STATUS.get(
            str(info.get("status", "")).lower(), NovelStatus.unknown
        )
        if info.get("title_ar"):
            self.alternative_titles = [unescape(str(info["title_ar"])).strip()]
        self.novel_author = str(info.get("author") or "").strip()
        team = str(info.get("team") or "").strip()
        self.translators = [team] if team else []

        desc = str(info.get("description") or "").strip()
        if not desc:
            html = (wp[0].get("content") or {}).get("rendered", "")
            soup = self.make_soup(html).body if html else None
            desc = (
                "\n".join(p.get_text(" ", strip=True) for p in soup.find_all("p"))
                if soup
                else ""
            )
        paras = [re.sub(r"\s+", " ", x).strip() for x in desc.split("\n")]
        self.novel_synopsis = "\n".join(x for x in paras if x)

        # Chapter list, free and released only.
        free: list[Any] = []
        skipped = 0
        total_pages = 1
        page = 1
        while page <= _PAGE_CAP:
            data = self.get_json(
                f"{self.home_url}{_V2}novels/{nid}/chapters?per_page=100&page={page}"
            )
            block = (data or {}).get("data") or {}
            items = block.get("items") or []
            total_pages = (block.get("meta") or {}).get("total_pages", 1)
            for c in items:
                if (
                    c.get("has_access")
                    and c.get("access_reason") == "free"
                    and c.get("is_released", True)
                ):
                    free.append(c)
                else:
                    skipped += 1
            if page >= total_pages or not items:
                break
            page += 1

        def order(c: Any) -> tuple[Any, ...]:
            try:
                return (0, float(c.get("chapter_number")), 0)
            except TypeError, ValueError:
                return (1, 0.0, str(c.get("created_at", "")))

        free.sort(key=order)
        links = self._permalinks([int(c["id"]) for c in free], post_type="ac_chapter")
        for c in free:
            cid = int(c["id"])
            if cid not in links:
                skipped += 1
                continue
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=unescape(c.get("title") or "").strip(),
                    url=links[cid],
                    volume=1,
                    extra={"post_id": cid},
                )
            )
        if skipped:
            logger.info("Skipped %d locked chapter(s) of %s", skipped, self.novel_url)
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        if not post_id:
            raise LNException(f"No post id for {chapter.url}")
        data = self.get_json(
            f"{self.home_url}{_WP}ac_chapter/{post_id}?_fields=content"
        )
        html = ((data or {}).get("content") or {}).get("rendered") or ""
        body = self.make_soup(html).body
        if body is None or not body.get_text(strip=True):
            raise LNException(f"Empty body for {chapter.url}")
        for tag in body.select("script, style, iframe, form, .ac-you-may-like__card"):
            tag.decompose()
        # The body opens with its own "Chapter N: title" line; the downloader adds
        # the chapter heading, so drop the duplicate.
        first = body.find("p")
        if first is not None and re.match(
            r"^\s*Chapter\s+[\d.]+", first.get_text(" ", strip=True), re.IGNORECASE
        ):
            first.decompose()
        return self.cleaner.extract_contents(body)
