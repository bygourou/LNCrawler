"""American Faux (americanfaux.com) - WordPress, REST API.

Each novel is a WP category; its posts are the chapters. Umbrella categories
are groups, not novels: the translation groups ("Translation", "ZCompleted
Translations") hold one child category per novel. A novel is a category with
posts whose parent is one of those group roots. Other top-level buckets
(e.g. "Classic Literature", "Original", "Uncategorized") hold several works
or are not translations and are not listed.
"""

import re
from functools import cached_property
from html import unescape
from typing import Any, ClassVar, cast

from lncrawl.models import Chapter, SearchResult
from lncrawl.templates.wp_categories import WPCategoryTemplate

_GROUP_ROOTS = {"translation", "zcompleted translations"}
# Nav lines: a short line that starts with "<" or ends with ">" ("<Previous Chapter",
# "<Character Introduction 2", "38. I was too slow—>"). The links to sibling posts are
# already unwrapped by the cleaner, so the text is what is left to match.
_NAV_LINE_RE = re.compile(r"^(<[^<>]{1,80}>?|[^<>]{1,80}>)$")


def _chapter_no(title: str) -> int | None:
    m = re.search(r"\[(\d+)\]\s*$|Chapter\s*(\d+)\b", title)
    if not m:
        return None
    return int(m.group(1) or m.group(2))


class AmericanFauxCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://americanfaux.com/"]
    language = "en"
    has_mtl = False

    def read_novel_info(self) -> None:
        super().read_novel_info()
        # Posts are ordered by date, but some chapters are posted late (e.g. "[1]" after "[2]"...).
        # Reading order = the chapter number in the title, when every title carries one.
        nums = [_chapter_no(c.title or "") for c in self.chapters]
        if self.chapters and all(n is not None for n in nums):
            self.chapters = [
                c
                for _, c in sorted(
                    zip(nums, self.chapters), key=lambda x: cast(int, x[0])
                )
            ]
            for i, chapter in enumerate(self.chapters, 1):
                chapter.id = i
        # Chapter titles repeat the novel name ("<novel> [2]"); keep the part after it.
        name = self.novel_title.strip()
        for chapter in self.chapters:
            title = (chapter.title or "").strip()
            if name and title.startswith(name):
                title = title[len(name) :].strip()
            m = re.fullmatch(r"\[(\d+)\]", title)
            if m:
                title = f"Chapter {m.group(1)}"
            chapter.title = title

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.make_soup(super().download_chapter_body(chapter))
        for p in soup.select("p"):
            if _NAV_LINE_RE.match(p.get_text(strip=True)):
                p.decompose()
        return self.cleaner.extract_contents(soup.body)

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower().strip()
        cats = [
            c
            for c in self._categories("", 1)
            if q in unescape(c.get("name", "")).lower()
        ]
        return [self._cat_result(c) for c in cats][:50]

    def _categories(self, query: str, pages: int) -> list[dict[str, Any]]:
        return list(self._novel_categories)

    @cached_property
    def _novel_categories(self) -> list[dict[str, Any]]:
        # Fetch the full category tree once per run, then keep only leaf novels under a group root.
        all_cats: list[dict[str, Any]] = []
        for page in range(1, 10):
            data = self.get_json(
                f"{self.api}categories?per_page=100&page={page}&hide_empty=true"
                "&_fields=id,name,slug,link,count,description,parent"
            )
            if not isinstance(data, list) or not data:
                break
            all_cats += data
            if len(data) < 100:
                break
        names = {c["id"]: c.get("name", "").strip().lower() for c in all_cats}
        parents = {c.get("parent") for c in all_cats if c.get("parent")}
        out: list[Any] = []
        for c in all_cats:
            if c["id"] in parents or c.get("count", 0) <= 0:
                continue
            if names.get(c.get("parent"), "") not in _GROUP_ROOTS:
                continue
            if c.get("slug", "").lower() in self.excluded_categories:
                continue
            out.append(c)
        return out
