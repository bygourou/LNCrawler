"""READ GON (readgon.com) - Fictioneer theme.

The catalog is the site's ``fcn_story`` REST collection (one request, all
stories); the home page card list is empty on this theme. The story-card
parser is kept for search results. The byline on every story is the site's
uploader account, not an author, so it is cleared. Scheduled (future) chapter
rows are skipped by the template and counted in the log.
"""

from typing import ClassVar

from bs4 import BeautifulSoup

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter
from lncrawl.templates.fictioneer import FictioneerTemplate

_UPLOADER = {"readgon"}


class ReadGonCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://readgon.com/"]
    language = "en"
    stories_path = ""
    rest_story_catalog = True

    def read_novel_info(self) -> None:
        super().read_novel_info()
        if (self.novel_author or "").strip().lower() in _UPLOADER:
            self.novel_author = ""
        # genres are the site's own pills in a section the template does not read
        soup = self.get_soup(self.novel_url)
        genres = [
            a.get_text(" ", strip=True)
            for a in soup.select(".wn-story-genres .wn-genre-pill")
        ]
        self.novel_tags = list(dict.fromkeys([*self.novel_tags, *genres]))

    def download_chapter_body(self, chapter: Chapter) -> str:
        # the chapter page's HTML carries no prose on this site; the chapter
        # record in the REST API carries the full body
        slug = chapter.url.rstrip("/").rsplit("/", 1)[-1]
        recs = self.get_json(
            f"{self.home_url}wp-json/wp/v2/fcn_chapter"
            f"?slug={slug}&_fields=id,status,password,content"
        )
        if not recs:
            raise LNException(f"No chapter record for {chapter.url}")
        rec = recs[0]
        if rec.get("password"):
            raise LockedChapter(f"Password-protected chapter: {chapter.url}")
        raw = (rec.get("content") or {}).get("rendered", "")
        body = BeautifulSoup(f"<div>{raw}</div>", "lxml").div
        text = body.get_text(" ", strip=True) if body is not None else ""
        if not text or text.lower().startswith("loading chapter"):
            # the site once returned its loading placeholder in place of the text
            raise LNException(f"Empty or placeholder chapter body at {chapter.url}")
        return self.cleaner.extract_contents(body)
