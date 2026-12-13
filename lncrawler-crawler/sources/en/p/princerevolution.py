"""princerevolution.org (Prince Revolution) — English fan translations, WordPress.

Uses ``lncrawl.templates.wp_categories.WPCategoryTemplate``: one category = one
novel, posts = chapters. The site must be addressed as ``www.princerevolution.org``
(the bare host answers with HTML, not the REST API).

Catalog: top-level categories with posts. Excluded: the site's non-novel
categories (blog, homepage, updates, chapter discussion) and every child category.
A child category is a sub-collection of a novel (side stories, prologues, a spin-off
inside another novel's category), so it is not listed as a novel of its own.

Novel info: each novel has a WordPress page "<novel>-main" whose title matches the
category name. Its "GENERAL INFO" line gives the original author and its "SERIES
SYNOPSIS" block (up to "DETAILS:") gives the synopsis. The page has no cover image,
so no cover is set. A novel without such a page keeps the category data only.

Chapters: the category's posts, oldest first. Index posts ("List of ... Chapters")
are not chapters; they are skipped by ``locked_title_re`` and counted in the same
skip log line as locked posts. Translator credit lines stay in the body text.
A post filed under two novel categories belongs to the smaller one (fewer posts,
the more specific), so it is dropped from the larger novel's chapter list.
"""

import logging
import re
import time
from html import unescape
from typing import Any, ClassVar, cast

from lncrawl.core.exeptions import LNException
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

#: site pages list, cached for the process (one scan per host)
_PAGE_CACHE_TTL = 12 * 3600
_PAGES_CACHE: dict[str, Any] = {}


def _key(text: str) -> str:
    """Comparison key: letters and digits only, lowercase ("Dominion’s End" = "Dominions End")."""
    return re.sub(r"[^a-z0-9]", "", unescape(text or "").lower())


class PrinceRevolutionCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://www.princerevolution.org/"]
    language = "en"

    excluded_categories = WPCategoryTemplate.excluded_categories | {
        "blog",
        "homepage",
        "chapter-discussion",
    }
    # Protected/private posts, and index posts that carry no chapter text.
    locked_title_re = re.compile(
        r"^\s*(Protected|Private):|^\s*List of\b", re.IGNORECASE
    )

    def _categories(self, query: str, pages: int) -> list[dict[str, Any]]:
        # child categories are side stories, prologues or spin-offs, not novels
        return [c for c in super()._categories(query, pages) if not c.get("parent")]

    def _site_pages(self) -> list[dict[str, Any]]:
        """Every WordPress page as {id, slug, title}, cached per host."""
        cached = _PAGES_CACHE.get(self.home_url)
        if cached and time.time() - cached["ts"] < _PAGE_CACHE_TTL:
            return cast(list[dict[str, Any]], cached["pages"])
        out: list[dict[str, Any]] = []
        for page_no in range(1, 21):
            data = self._json_or_none(
                f"{self.api}pages?per_page=20&page={page_no}&_fields=id,slug,title"
            )
            if not isinstance(data, list) or not data:
                break
            out += [
                {
                    "id": x["id"],
                    "slug": x["slug"],
                    "title": x.get("title", {}).get("rendered", ""),
                }
                for x in data
            ]
            if len(data) < 20:
                break
        _PAGES_CACHE[self.home_url] = {"pages": out, "ts": time.time()}
        return out

    def _json_or_none(self, url: str) -> Any:
        """get_json, retried once; None on an HTML error page instead of raising."""
        for _ in range(2):
            try:
                return self.get_json(url)
            except ValueError, LNException:
                time.sleep(2)
        logger.warning("No JSON from %s", url)
        return None

    def _owned_by_smaller(self, cat: dict[str, Any]) -> set[str]:
        """Links of the category's posts that also sit in a smaller novel category."""
        smaller = {
            c["id"]
            for c in self._categories("", 1)
            if c["id"] != cat["id"] and c.get("count", 0) < cat.get("count", 0)
        }
        links: set[str] = set()
        if not smaller:
            return links
        for page in range(1, 51):
            data = self._json_or_none(
                f"{self.api}posts?categories={cat['id']}&per_page=100&page={page}"
                "&_fields=link,categories"
            )
            if not isinstance(data, list) or not data:
                break
            links.update(
                p["link"] for p in data if smaller & set(p.get("categories") or [])
            )
            if len(data) < 100:
                break
        return links

    def read_novel_info(self) -> None:
        super().read_novel_info()
        taken = self._owned_by_smaller(self.novel_category())
        if taken:
            self.chapters = [c for c in self.chapters if c.url not in taken]
            for i, chapter in enumerate(self.chapters, 1):
                chapter.id = i
            logger.info(
                "Left %d post(s) to a smaller novel category in %s",
                len(taken),
                self.novel_url,
            )

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        want = _key(cat.get("name", ""))
        match = next(
            (
                p
                for p in self._site_pages()
                if p["slug"].endswith("-main") and _key(p["title"]) == want
            ),
            None,
        )
        if match is None:
            return
        data = self._json_or_none(f"{self.api}pages/{match['id']}?_fields=content")
        if not isinstance(data, dict):
            return
        soup = self.make_soup(data.get("content", {}).get("rendered", ""))
        lines = [
            x.strip() for x in soup.get_text("\n", strip=True).split("\n") if x.strip()
        ]

        for line in lines:
            m = re.match(r"^Author:\s*(.+?)\s*(?:;|$)", line)
            if m:
                self.novel_author = m.group(1).strip()
                break

        if "SERIES SYNOPSIS:" in lines:
            start = lines.index("SERIES SYNOPSIS:") + 1
            end = (
                lines.index("DETAILS:", start)
                if "DETAILS:" in lines[start:]
                else len(lines)
            )
            synopsis = "\n".join(lines[start:end])
            if synopsis:
                self.novel_synopsis = synopsis
