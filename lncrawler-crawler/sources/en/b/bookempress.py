"""BookEmpress (bookempress.org). WordPress "novel" and "chapter" CPTs, vui theme.

Catalog: REST /wp-json/wp/v2/novel. Chapter list: admin-ajax
``vici_ui_chapters`` (novel id from the novel page). Locked rows
(li.vui-ch.is-locked, Patreon/early access) are skipped and counted.
Bodies: paragraphs of div.vi-container on the chapter page.

Some URLs answer 200 with a JS-only "Checking your browser" gate page: it is
passed once in headless Chromium (no clicks), then the cookies are reused.
"""

import logging  # noqa: I001 -- see code
import re
from html import unescape
from collections.abc import Sequence
from typing import Any, ClassVar, cast

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from bs4 import Tag

logger = logging.getLogger(__name__)


class BookEmpressCrawler(PassiveChallengeMixin, Crawler):
    base_url: ClassVar[str | list[str]] = ["https://bookempress.org/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        # Ad slots, Telegram/Discord boxes and the Patreon/stats footer sit
        # inside div.vi-container next to the paragraphs.
        self.cleaner.bad_css.update(
            {
                "[class*='be-slot']",
                "[class*='be-box']",
                "[class*='vi-micro']",
                "[class*='vi-action']",
                "[class*='vi-mini']",
                "[class*='vi-stats']",
                "[class*='vi-bar']",
                "[class*='vi-next']",
            }
        )

    def get_response(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> Any:
        response = super().get_response(url, *args, **kwargs)
        if "Checking your browser" in response.text[:2000] and self._pass_challenge(
            url if isinstance(url, str) else ""
        ):
            response = super().get_response(url, *args, **kwargs)
        return response

    def _novels(self, query: str = "") -> list[dict[str, Any]]:
        out: list[Any] = []
        for page in range(1, 6):
            data = self.get_json(
                f"{self.home_url}wp-json/wp/v2/novel?per_page=100&page={page}"
                f"&_fields=id,link,title{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(n["title"]["rendered"]).strip(), url=n["link"]
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        return [self._result(n) for n in self._novels(f"&search={query}")][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [self._result(n) for n in self._novels()][offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = cast(Tag, self.get_soup(self.novel_url))
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        self.novel_title = cast(Tag, soup.select_one("h1")).get_text(" ", strip=True)

        fields: dict[str, Any] = {}
        for dt in soup.select("dl dt"):
            dd = dt.find_next_sibling("dd")
            if dd:
                fields[dt.get_text(strip=True).lower()] = dd.get_text(" ", strip=True)
        author = fields.get("author(s)", "")
        self.novel_author = "" if author.upper() in ("", "N/A") else author
        status = fields.get("status", "").lower()
        if "complet" in status:
            self.status = NovelStatus.completed
        elif "ongoing" in status or "running" in status:
            self.status = NovelStatus.ongoing

        self.novel_tags = [a.get_text(strip=True) for a in soup.select(".vui-genres a")]
        og = soup.select_one("meta[property='og:image']")
        self.novel_cover = str(og.get("content") if og else None or "")
        summary = soup.select_one("section[aria-label=Summary]")
        if summary:
            self.novel_synopsis = "\n".join(
                p.get_text(" ", strip=True)
                for p in summary.select("p")
                if p.get_text(strip=True)
            )

        holder = soup.select_one("[data-novel]")
        novel_id = holder["data-novel"] if holder else None
        locked = 0
        seen = set()
        offset = 0
        # No [data-novel] list on the page: the novel has no chapters yet.
        # 100 rows per call; the cap allows lists of up to 10,000 chapters.
        for _ in range(100) if novel_id else []:
            res = self.get_json(
                f"{self.home_url}wp-admin/admin-ajax.php?action=vici_ui_chapters"
                f"&novel={novel_id}&order=asc&offset={offset}&limit=100",
                headers={"Referer": self.novel_url},
            )
            if not res.get("success"):
                raise LNException(f"Chapter list failed for {self.novel_url}")
            rows = self.make_soup(res["data"]["html"]).select("li.vui-ch")
            for li in rows:
                a = li.select_one("a.vui-ch-title")
                if "is-locked" in (li.get("class") or []):
                    locked += 1
                    continue
                if a is None or a["href"] in seen:
                    continue
                seen.add(a["href"])
                name = a.get_text(" ", strip=True)
                if name.lower().startswith(self.novel_title.lower()):
                    name = name[len(self.novel_title) :].strip()
                if re.fullmatch(r"\d+(\.\d+)?", name):
                    name = f"Chapter {name}"
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        volume=1,
                        url=str(a["href"]),
                        title=name,
                    )
                )
            nxt = res["data"].get("next")
            if not nxt or not rows:
                break
            offset = int(nxt)
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        self.volumes = [Volume(id=1)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        box = soup.select_one("div.vi-container")
        if box is None or not box.find_all("p"):
            raise LNException(f"No chapter body: {chapter.url}")
        return self.cleaner.extract_contents(box)
