"""Akatsuki Translations (akatsukitranslations.com): WordPress, one category per novel.

Category names are short codes (``Dash``, ``Econ``). The title, author, synopsis and
cover come from the site's own novel page: the page (WP ``pages``) whose post links
include the category's first or last post. Categories with no novel page keep their name.
"""

import re
from typing import Any, ClassVar

from lncrawl.models import SearchResult
from lncrawl.templates.wp_categories import WPCategoryTemplate

_POST_LINK = re.compile(r"https://akatsukitranslations\.com/([a-z0-9-]+)/")


def _slugs(page: dict[str, Any]) -> set[Any]:
    return set(_POST_LINK.findall(page["content"]["rendered"]))


class AkatsukiCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://akatsukitranslations.com/"]
    language = "en"
    excluded_categories = WPCategoryTemplate.excluded_categories | {"update"}

    def initialize(self) -> None:
        super().initialize()
        self._pages: list[dict[str, Any]] | None = None
        self._by_cat: dict[int, dict[str, Any] | None] = {}
        self._catalog: list[SearchResult] | None = None

    def _novel_pages(self) -> list[dict[str, Any]]:
        if self._pages is None:
            data = self.get_json(
                f"{self.api}pages?per_page=100&_fields=slug,title,content.rendered"
            )
            self._pages = [p for p in data or [] if _slugs(p)]
        return self._pages

    def _novel_page(self, cat_id: int) -> dict[str, Any] | None:
        if cat_id not in self._by_cat:
            found = None
            for order in ("asc", "desc"):
                posts = (
                    self.get_json(
                        f"{self.api}posts?categories={cat_id}&per_page=1&orderby=date&order={order}&_fields=link"
                    )
                    or []
                )
                slug = posts[0]["link"].rstrip("/").split("/")[-1] if posts else None
                found = next(
                    (p for p in self._novel_pages() if slug and slug in _slugs(p)), None
                )
                if found:
                    break
            self._by_cat[cat_id] = found
        return self._by_cat[cat_id]

    def _named(self, cat: dict[str, Any]) -> dict[str, Any]:
        page = self._novel_page(cat["id"])
        if page:
            cat["name"] = page["title"]["rendered"]
        return cat

    def _results(self) -> list[SearchResult]:
        if self._catalog is None:
            cats = [self._named(c) for c in self._categories("", 1)]
            self._catalog = [self._cat_result(c) for c in cats]
        return self._catalog

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [r for r in self._results() if q in r.title.lower()][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._results()[offset : offset + limit]

    def novel_category(self) -> dict[str, Any]:
        return self._named(super().novel_category())

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        page = self._novel_page(cat["id"])
        if not page:
            return
        soup = self.make_soup(page["content"]["rendered"])
        for h in soup.find_all(["h3", "h5"]):
            label = h.get_text(strip=True)
            if label == "Author":
                link = h.find_next("a")
                if link:
                    self.novel_author = link.get_text(strip=True)
            elif label == "Summary":
                desc = h.find_next("p", class_="uagb-ifb-desc")
                if desc:
                    self.novel_synopsis = desc.get_text("\n", strip=True)
        for img in soup.find_all("img"):
            src = str(img.get("src", "") or "")
            if "uploads" in src and "LOGO" not in src:
                # The page links covers as http://, which the site serves only over https.
                self.novel_cover = self.absolute_url(src).replace(
                    "http://", "https://", 1
                )
                break
