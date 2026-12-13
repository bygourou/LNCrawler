"""tuziyiyis.blogspot.com: English translations of Chinese/Korean romance novels, Blogger.

One Blogger label per novel (31 labels, 161 posts, all with chapter posts). The
titles come from the novel's static page (``/p/<slug>.html``) when there is one,
else from the label's post titles. Chapter posts are full text, human-translated
(translator credits and chapter notes on the pages; no machine-translation
markers). Non-novel labels, if any appear, are dropped by the base template's
label filter.

The novel page carries the cover (first image) and a "Description" blurb.
Aggregator footer paragraphs (uploader sponsor links, Discord plug, Prev/TOC/Next
navigation, dash dividers) are site-level boilerplate and are dropped from
every body.
"""

import logging
import re
from typing import ClassVar

from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)
_SYNOPSIS_MAX_LEN = 2000
# Site-level footer paragraphs (matched on each paragraph's text).
_FOOTER_RE = re.compile(
    r"sponsor this uploader"
    r"|ko-fi\.com/|paypal\.me/"
    r"|discord\.gg/|join(?:ing)?\s+(?:us\s+in\s+|our\s+)?discord"
    r"|novelupdates\.com/user/"
    r"|\[\s*prev(?:ious)?\b|\[\s*next\s*\]|\bTOC\s*\|"
    r"|^[\s\-–—=*_~]*$",
    re.IGNORECASE,
)


class TuziyiyisCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://tuziyiyis.blogspot.com/"]
    language = "en"

    def parse_novel_extras(self, label: str) -> None:
        """Cover and synopsis from the novel page (``Description`` block)."""
        self.status = NovelStatus.unknown  # the site states no status
        slug = self.novel_page_slug(label)
        if not slug:
            logger.warning(
                "No novel page for label %s; cover and synopsis unavailable", label
            )
            return
        soup = self.get_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body")
        if body is None:
            return
        img = body.select_one("img")
        if img:
            self.novel_cover = self.image_url(img)
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n")]
        if "Description" in lines:
            lines = lines[lines.index("Description") + 1 :]
        keep = [ln for ln in lines if ln and not _FOOTER_RE.search(ln)]
        self.novel_synopsis = "\n".join(keep)[:_SYNOPSIS_MAX_LEN].strip() or None

    def download_chapter_body(self, chapter: Chapter) -> str:
        """The template's body without the footer paragraphs."""
        soup = self.make_soup(super().download_chapter_body(chapter))
        for p in list(soup.find_all("p")):
            if _FOOTER_RE.search(p.get_text(" ", strip=True)):
                p.decompose()
        return "".join(str(x) for x in (soup.body or soup).contents)
