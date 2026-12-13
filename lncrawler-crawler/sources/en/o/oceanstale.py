"""Ocean Tales (oceanstale.com) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

- Hosted behind an hcdn passive JS challenge: every request goes through
  PassiveChallengeMixin (headless browser pass on a 403, then curl_cffi again).
- Catalog and novel record: ``/wp-json/wp/v2/webnovel`` (about 127 pages of novels, 100 per page).
  Title, synopsis (``content``), status (``novel_status``), genres (``novel_genre``) and
  translator (``novel_translator``) are term ids resolved through the taxonomy endpoints.
  Cover: embedded featured media.
- Chapter list: the novel feed ``/novels/<slug>/feed/?paged=N`` (50 items per page; a page
  past the end answers 404). Feed order is newest first; it is reversed.
- Body: ``/wp-json/wp/v2/chapter?slug=<slug>`` (``content.rendered``). The novel page has no
  chapter list or author in its HTML, so the author stays empty.
"""

import re
from html import unescape
from typing import ClassVar, cast
from urllib.parse import quote_plus

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.DOTALL)


class OceanTalesCrawler(PassiveChallengeMixin, WPWebnovelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://oceanstale.com/"]
    language = "en"
    empty_info = None

    def read_novel_info(self) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        recs = self.get_json(
            f"{self.api}webnovel?slug={quote_plus(slug)}&_embed=wp:featuredmedia"
        )
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {self.novel_url}")
        rec = recs[0]

        self.novel_title = unescape(rec.get("title", {}).get("rendered", "")).strip()
        self.novel_cover = self._embedded_cover(rec)
        self.novel_synopsis = self._text_of(rec.get("content", {}).get("rendered", ""))
        self.novel_tags = self._names_of("novel_genre", rec.get("novel_genre"))
        self.translators = self._names_of(
            "novel_translator", rec.get("novel_translator")
        )
        self.status = self._status_of(rec.get("novel_status"))

        for item in self._feed_items(slug):
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=item[0], title=item[1])
            )
        if not self.chapters:
            raise LNException("No chapters in the novel feed")

    def _feed_items(self, slug: str) -> list[tuple[str, str]]:
        """(url, title) of every chapter, oldest first, from the paged novel feed."""
        items: list[tuple[str, str]] = []
        seen = set()
        for page in range(1, 41):  # 50 chapters per feed page
            url = f"{self.novel_url.rstrip('/')}/feed/" + (
                f"?paged={page}" if page > 1 else ""
            )
            try:
                xml = self.get_response(url).text
            except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                break  # a page past the end answers 404
            found = 0
            for block in _ITEM_RE.findall(xml):
                link = re.search(r"<link>\s*(.*?)\s*</link>", block, re.DOTALL)
                title = re.search(r"<title>\s*(.*?)\s*</title>", block, re.DOTALL)
                if not link or link.group(1) in seen:
                    continue
                seen.add(link.group(1))
                items.append(
                    (
                        link.group(1),
                        unescape(
                            re.sub(r"<!\[CDATA\[|\]\]>", "", title.group(1))
                            if title
                            else ""
                        ),
                    )
                )
                found += 1
            if found == 0:
                break
        items.reverse()
        return items

    def download_chapter_body(self, chapter: Chapter) -> str:
        slug = chapter.url.rstrip("/").split("/")[-1]
        recs = self.get_json(
            f"{self.api}chapter?slug={quote_plus(slug)}&_fields=content"
        )
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No chapter record for {chapter.url}")
        body = recs[0].get("content", {}).get("rendered", "")
        if not body.strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        return cast(str, body)
