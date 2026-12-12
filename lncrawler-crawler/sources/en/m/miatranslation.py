"""miatranslation.wordpress.com (Mia-translations) — human English translations.

WordPress.com theme without the REST API (wp-json and ?rest_route return 404).
Each series is a page (a menu slug) or, for some, a dated post (``/YYYY/MM/DD/slug/``);
the page lists its chapters as dated posts in ``.entry-content``. Chapter text is the post body.
The catalog is the WordPress.com categories with posts, each read from its series page linked on the home page.
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, Volume
from lncrawl.templates.wpcom_api import WordPressComCatalogMixin

logger = logging.getLogger(__name__)

_CHAPTER_RE = re.compile(r"/20\d\d/\d\d/\d\d/")
_DESC_LABEL_RE = re.compile(r"^description\W*$", re.IGNORECASE)
_NOTE_RE = re.compile(r"^translator'?s?\s+note", re.IGNORECASE)
_NAV_RE = re.compile(
    r"^\s*((index|content|contents|previous|prev|next|table of contents|back to top|[«»←→|])\s*)+$",
    re.IGNORECASE,
)


class MiaTranslationCrawler(WordPressComCatalogMixin, Crawler):
    base_url: ClassVar[str | list[str]] = ["https://miatranslation.wordpress.com/"]
    language = "en"
    non_novel_re = re.compile(r"^(no-category|uncategorized|title-and-status)$")

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- search / browse ----------------------------------------------- #

    # Search and browse come from WordPressComCatalogMixin (lncrawl/templates/wpcom_api.py).

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        content = soup.select_one("div.entry-content")
        if content is None:
            raise LNException(f"No novel content at {self.novel_url}")

        # <title> is "<Series> – <site name>"; the site name follows the dash.
        raw = soup.title.get_text(" ", strip=True) if soup.title else ""
        self.novel_title = re.split(r"\s+[|–]\s+", raw)[0].strip()
        if not self.novel_title:
            raise LNException(f"No title on {self.novel_url}")

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])

        # Blurb: paragraphs above the first chapter link, after a "Description" label
        # when the page has one (the translator's intro comes before it) and before a "Translator Note".
        blurb: list[Any] = []
        for p in content.find_all("p"):
            if p.find("a", href=_CHAPTER_RE):
                break
            text = p.get_text(" ", strip=True)
            if text:
                blurb.append(text)
        label = next((i for i, x in enumerate(blurb) if _DESC_LABEL_RE.match(x)), None)
        if label is not None:
            blurb = blurb[label + 1 :]
        stop = next((i for i, x in enumerate(blurb) if _NOTE_RE.match(x)), len(blurb))
        self.novel_synopsis = "\n".join(blurb[:stop])

        seen = set()
        for a in content.select("a[href]"):
            href = str(a["href"]).split("?")[0].split("#")[0]
            text = a.get_text(" ", strip=True)
            if (
                not _CHAPTER_RE.search(href)
                or href.rstrip("/") == self.novel_url.rstrip("/")
                or not text
            ):
                continue
            if "Opens in new window" in text or text.lower().startswith("share"):
                continue
            if href in seen:
                continue
            seen.add(href)
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=href, title=text, volume=1)
            )

        if self.chapters:
            self.volumes = [Volume(id=1)]
        else:
            logger.warning("No chapters found for %s", self.novel_url)

    # -- chapter ------------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LockedChapter(f"Password-protected chapter: {chapter.url}")
        body = soup.select_one("div.entry-content")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")

        for bad in body.select(
            "script, style, ins, iframe, form, .sharedaddy, .jp-relatedposts, .wpcom-remote-login"
        ):
            bad.extract()
        for p in body.find_all("p"):
            if len(p.get_text(" ", strip=True)) <= 60 and _NAV_RE.match(
                p.get_text(" ", strip=True)
            ):
                p.extract()

        return self.cleaner.extract_contents(body)
