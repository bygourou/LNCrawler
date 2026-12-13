"""Bailiantales (bailiantales.com) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

- Catalog and novel record: ``/wp-json/wp/v2/webnovel`` (about 500 novels, 100 per page).
  Title, synopsis (``content``), cover (featured media), status (``novel_status`` term)
  and genres (``novel_genre`` terms) come from the record. Search and browse use it.
- Chapter list: ``admin-ajax.php`` action ``jormuntl_toc_page`` (POST, nonce from
  ``jormuntl_fresh_nonce``), 50 rows per page. Rows with a lock class are locked and
  skipped; they are counted in the log.
- Body: ``/wp-json/wp/v2/chapter?slug=...`` (``content.rendered``). The chapter and novel
  pages answer 403 behind a Cloudflare managed challenge that a browser pass does not
  carry over to the scraper, so the pages are not fetched for bodies. The author
  (JSON-LD on the novel page) is read through a headless browser when it can be
  reached; if not, the novel has no author.
- Locks come in two kinds. Rows with a lock class are marked in the TOC. Others are
  password-protected: the TOC shows them as normal rows, but the REST chapter record
  has ``content.protected`` set and an empty body. Both kinds are skipped and counted;
  the protected flag is checked per unmarked row when the chapter list is read.
- Measured on 30 random novels (2,053 chapters): 1,189 locked (57.9 percent; 456 of
  them marked in the TOC). 11 of 30 novels were at least 80 percent free, 8 had no
  locked chapter.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

logger = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)


class BailiantalesCrawler(WPWebnovelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://bailiantales.com/"]
    language = "en"
    credit_site = "bailiantales"

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        recs = self.get_json(
            f"{self.api}webnovel?slug={quote_plus(slug)}&_embed=wp:featuredmedia"
        )
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {self.novel_url}")
        rec = recs[0]
        novel_id = rec["id"]

        self.novel_title = self._title_of(rec)
        self.novel_tags = self._names_of("novel_genre", rec.get("novel_genre"))
        self.status = self._status_of(rec.get("novel_status"))
        self.novel_synopsis = self._text_of(rec.get("content", {}).get("rendered", ""))
        self.novel_author, self.alternative_titles, self.novel_cover = self._page_meta()

        self._load_toc(novel_id)
        if not self.chapters:
            raise LNException("No free chapters are available for this novel")

    @staticmethod
    def _title_of(rec: dict[str, Any]) -> str:
        return unescape(rec.get("title", {}).get("rendered", "")).strip()

    def _page_meta(self) -> tuple[Any, ...]:
        """Author and cover from the novel page, read in a browser.

        The novel page is behind a Cloudflare managed challenge that the scraper
        cannot pass, so this is best effort: the fields stay empty when it fails.
        The featured media of the REST record is not public (401), so the cover is
        the og:image of the page.
        """
        try:
            from lncrawl.core.browser import Browser

            browser = Browser(headless=True, timeout=60)
            try:
                browser.visit(self.novel_url)
                html = browser.html()
            finally:
                browser.close()
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.debug(
                "Novel page unavailable in browser for %s: %s", self.novel_url, e
            )
            return "", [], None

        soup = self.make_soup(html)
        author = ""
        book = self._book_ld(soup)
        auth = book.get("author")
        if isinstance(auth, dict):
            auth = [auth]
        if isinstance(auth, list):
            names = [a.get("name", "").strip() for a in auth if isinstance(a, dict)]
            author = ", ".join(n for n in names if n)
        meta = soup.select_one('meta[property="og:image"]')
        cover: str | None = (
            str(meta.get("content", "") or "").strip() if meta is not None else ""
        )
        if not cover or _PLACEHOLDER_RE.search(cover):
            cover = None
        return author, [], cover

    # -- chapter list -------------------------------------------------- #

    def _row_chapter(self, row: Any, href: str) -> Chapter | None:
        chapter_id = row.get("data-chapter")
        if self._is_locked(row) or self._is_protected(chapter_id):
            return None
        chapter = super()._row_chapter(row, href)
        if chapter is None:
            return None
        chapter.extra = {"chapter_id": chapter_id}
        return chapter

    def _is_protected(self, chapter_id: int) -> bool:
        """True when the chapter record is password-protected (no public body)."""
        if not chapter_id:
            return False
        rec = self.get_json(
            f"{self.api}chapter/{quote_plus(str(chapter_id))}?_fields=id,content"
        )
        return isinstance(rec, dict) and bool(
            (rec.get("content") or {}).get("protected")
        )

    # -- body ---------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        chapter_id = (getattr(chapter, "extra", None) or {}).get("chapter_id")
        if not chapter_id:
            raise LNException(f"No chapter id for {chapter.url}")
        rec = self.get_json(
            f"{self.api}chapter/{quote_plus(str(chapter_id))}?_fields=id,slug,content"
        )
        if not isinstance(rec, dict):
            raise LNException(f"No chapter record at {chapter.url}")
        html = (rec.get("content") or {}).get("rendered", "")
        if not html.strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        soup = self.make_soup(html)
        self._strip_credits(soup)
        return self.cleaner.extract_contents(soup)
