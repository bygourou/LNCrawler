"""Boba Tea Translations (bobateatranslations.com) - self-hosted WordPress, REST API.

Each novel is a WP category; chapters are its posts (oldest first). The novel
page is ``/projects/<slug>-<ABBR>/``, found through the site menu, whose groups
give the status: "In-progress" = ongoing, "Archived" = unknown (no such status).
Project pages hold Author and Summary/Synopsis (a bare number line starts a
footnote or excerpt, so the blurb stops there); the title is the tab title
without the site name and the series abbreviation; cover = og:image.
Chapter titles start with the series abbreviation, which is stripped.
Bodies end with a "Table of Contents" block and prev/next links: cut there.
"""

import re
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

_WATERMARK = re.compile(
    r"reading this elsewhere|this chapter has been stolen|original translation is from",
    re.IGNORECASE,
)

_ABBR_PREFIX = re.compile(r"^[A-Z]{2,8}\s+(?=Chapter\b)")
_ABBR_SUFFIX = re.compile(r"\s*\([A-Z0-9]{2,8}\)\s*$")
_SITE_SUFFIX = re.compile(r"\s*[–-]\s*Boba Tea Translations\s*$", re.IGNORECASE)
_FIELD = re.compile(
    r"^(Title|Author|Translator|Release Schedule|Summary|Synopsis|Synposis|Table of Contents?)\s*:?$",
    re.IGNORECASE,
)
_TOC = re.compile(r"^Table of Contents?\s*:?$", re.IGNORECASE)
_TOC_BODY = re.compile(r"Table of Contents?\b", re.IGNORECASE)
_BARE_NUM = re.compile(r"^\d+$")
_FOOT = re.compile(r"^(Share this|Like this|Loading|Reply|Related)\b", re.IGNORECASE)
_KEEP = {"author", "summary", "synopsis", "synposis"}
_BLURB = {"summary", "synopsis", "synposis"}
_NAV_STATUS = {"in-progress": NovelStatus.ongoing, "archived": NovelStatus.unknown}


class BobaTeaCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://bobateatranslations.com/"]
    language = "en"
    has_mtl = False

    def _cat_result(self, c: dict[str, Any]) -> Any:
        """Category name is the abbreviation; the site menu gives the full title."""
        res = super()._cat_result(c)
        title = self._menu_titles().get((c.get("slug") or "").lower())
        if title:
            res.title = title
        return res

    def _menu_titles(self) -> dict[str, Any]:
        """Map abbreviation (lowercase, = category slug) to full title, from the menu."""
        if getattr(self, "_menu_title_cache", None) is None:
            self._menu_title_cache: dict[str, str] = {}
            for a in self.get_soup(self.home_url).find_all("a", href=True):
                path = urlparse(str(a["href"])).path.strip("/").split("/")
                text = " ".join(a.get_text(" ", strip=True).split())
                m = re.search(r"\(([A-Z0-9]{2,8})\)\s*$", text)
                if len(path) == 2 and path[0] == "projects" and m:
                    self._menu_title_cache.setdefault(
                        m.group(1).lower(), _ABBR_SUFFIX.sub("", text).strip()
                    )
        return self._menu_title_cache

    def _project_url(self, slug: str) -> tuple[Any, ...]:
        """Return (project url, status) from the site menu (one request)."""
        soup = self.get_soup(self.home_url)
        found, status = "", NovelStatus.unknown
        for li in soup.select("li.menu-item-has-children"):
            head = li.find("a", href=True)
            group = (
                _NAV_STATUS.get(head.get_text(" ", strip=True).lower())
                if head
                else None
            )
            if group is None:
                continue
            for a in li.find_all("a", href=True):
                if self._is_project(str(a["href"]), slug):
                    return str(a["href"]).rstrip("/") + "/", group
        for a in soup.find_all("a", href=True):
            if self._is_project(str(a["href"]), slug):
                found = str(a["href"]).rstrip("/") + "/"
        return found, status

    @staticmethod
    def _is_project(href: str, slug: str) -> bool:
        path = urlparse(href).path.strip("/").split("/")
        return (
            len(path) == 2
            and path[0] == "projects"
            and (path[1] == slug or path[1].endswith("-" + slug))
        )

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        url, status = self._project_url(slug)
        self.status = status
        if not url:
            return
        soup = self.get_soup(url)
        if soup.title and soup.title.string:
            title = _SITE_SUFFIX.sub("", soup.title.string.strip())
            self.novel_title = _ABBR_SUFFIX.sub("", title).strip() or self.novel_title
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])
        self._parse_fields(soup)

    def _parse_fields(self, soup: BeautifulSoup) -> None:
        label = soup.find(string=re.compile(r"^\s*Author\s*:\s*$"))
        box = label.find_parent("div") if label else None
        if box is None:
            return
        lines = [ln.strip() for ln in box.get_text("\n").split("\n") if ln.strip()]
        fields: dict[str, list[str]] = {}
        key = None
        stop: set[str] = set()
        for ln in lines:
            m = _FIELD.match(ln)
            if _FOOT.match(ln):
                break
            if m:
                key = m.group(1).lower()
                if _TOC.match(ln):
                    break
                fields.setdefault(key, [])
                continue
            if key in _KEEP and key not in stop:
                if key in _BLURB and _BARE_NUM.match(ln):
                    stop.add(key)
                else:
                    fields[key].append(ln)
        if fields.get("author"):
            self.novel_author = ", ".join(fields["author"])
        blurb = (
            fields.get("summary") or fields.get("synopsis") or fields.get("synposis")
        )
        if blurb:
            self.novel_synopsis = "\n".join(blurb)

    def read_novel_info(self) -> None:
        super().read_novel_info()
        for ch in self.chapters:
            ch.title = _ABBR_PREFIX.sub("", ch.title or "").strip()

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        body = self.make_soup(html).body
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        toc = cast(Tag, body.find(string=_TOC_BODY))
        assert toc is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        if toc is not None:
            node = toc.parent
            while node is not None and node is not body:
                for sib in list(node.find_next_siblings()):
                    sib.decompose()
                node = node.parent
            if toc.parent is not None:
                toc.parent.decompose()
        for p in list(body.find_all("p")):
            if _WATERMARK.search(p.get_text(" ", strip=True)):
                p.decompose()
        return self.cleaner.extract_contents(body)
