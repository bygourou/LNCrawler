"""The Lady Loves Reading (theladylovesreading.com) - WordPress (Astra), REST API.

Novels are the ``series`` taxonomy (``/series/<slug>/``), not categories
(categories are genres). Each post belongs to one series; chapter titles
carry the series name as a prefix ("Series / ... / Chapter 106"), so the
prefix is stripped. Bodies are free; the site adds a Patreon footer
("early access") and a table-of-contents link, which are removed.
"""

import logging
import re
from html import escape, unescape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_MAX_PAGES = 50
_CHAPTER_RE = re.compile(r"(Chapter\s+\d+[^/]*)$", re.IGNORECASE)
_HEAD_RE = re.compile(
    r"This entry is part\s+\d+\s+of\s+\d+\s+in the series.*?Table of Content\s*",
    re.IGNORECASE | re.DOTALL,
)
_FOOT_RE = re.compile(
    r"(?:Patreon\s*)?Enjoyed the chapter\?.*$", re.IGNORECASE | re.DOTALL
)


class TheLadyLovesReadingCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://theladylovesreading.com/"]
    language = "en"
    has_mtl = False

    def _categories(self, query: str, pages: int) -> Any:
        out: list[Any] = []
        for page in range(1, pages + 1):
            data = self.get_json(
                f"{self.api}series?per_page=100&page={page}&hide_empty=true"
                f"&_fields=id,name,slug,link,count,description{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    def novel_category(self) -> dict[str, Any]:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        data = self.get_json(
            f"{self.api}series?slug={quote_plus(slug)}&_fields=id,name,slug,link,count,description"
        )
        if not data:
            raise LNException(f"No series for {self.novel_url}")
        return cast(dict[str, Any], data[0])

    def read_novel_info(self) -> None:
        ser = self.novel_category()
        self.novel_title = unescape(ser["name"]).strip()
        posts: list[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}posts?series={ser['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break
        seen = set()
        for p in posts:
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if (p.get("content") or {}).get("protected") or p["link"] in seen:
                continue
            seen.add(p["link"])
            m = _CHAPTER_RE.search(title)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=m.group(1).strip() if m else title,
                    url=p["link"],
                    volume=1,
                    extra={"post_id": p["id"]},
                )
            )
        self.volumes = [Volume(id=1)]
        if ser.get("description"):
            self.novel_synopsis = unescape(
                re.sub(r"<[^>]+>", " ", ser["description"])
            ).strip()

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
        soup = self.make_soup(data["content"]["rendered"])
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        assert soup is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        # The header ("This entry is part N of M ... Table of Content") and the
        # Patreon footer ("Enjoyed the chapter? ...") share paragraphs with the
        # text, so they are cut from the plain text, not by element.
        text = cast(Tag, soup.body).get_text("\n")
        text = _HEAD_RE.sub("", text, count=1)
        text = _FOOT_RE.sub("", text)
        paras = [line.strip() for line in text.split("\n") if line.strip()]
        html = "".join(f"<p>{escape(p)}</p>" for p in paras)
        return self.cleaner.extract_contents(self.make_soup(html).body)
