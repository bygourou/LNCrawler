"""moonlittranslates.wordpress.com (Moonlit Translations) - human translations of Chinese BL novels.

WordPress.com blog. Each novel is a post category and its chapters are the posts
(``WPCategoryTemplate``). WordPress.com does not serve ``/wp-json`` on the blog
host, so the REST calls go to the public WordPress.com API for the site.

The novel page is a flat ``/<slug>/`` page (same slug as the category) whose
text is labelled plain text: ``Title``, ``Author``, ``Chapters``, ``Translator``,
``Status`` and ``Synopsis``. The labels give the author, status, translator,
alternative titles and synopsis. The first image on the page is the cover.

Chapter titles end with " – <novel title>"; that suffix is removed. Body: the
REST ``content.rendered`` with the "← Previous Chapter / Next Chapter →" button
rows and the "Table of Contents" list removed.
"""

import logging
import re
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_FIELD_NAMES = r"Title|English Title|Original Title|Author|Chapters|Translator|Status|Original raws? link|Raws? Link"
_FIELD_RE = re.compile(
    rf"({_FIELD_NAMES})\s*:\s*(.*?)(?=\s(?:{_FIELD_NAMES}|Synopsis)\s*:|\sSynopsis\b|$)",
    re.IGNORECASE,
)
_LABEL_LINE_RE = re.compile(rf"^(?:{_FIELD_NAMES}|Synopsis)\b", re.IGNORECASE)
# Button rows between chapters: "← Previous Chapter Next Chapter →"
_NAV_RE = re.compile(
    r"^(?:[←→«»\s|]|previous|next|chapter|toc|table of contents)+$", re.IGNORECASE
)
_TOC_HEAD_RE = re.compile(r"table of contents", re.IGNORECASE)
# Translator credit and support appeals (short paragraphs only)
_CREDIT_RE = re.compile(
    r"^Translated by Moonlit Translates$|Ko-?fi|early access chapters|Each tip helps keep this cozy translation corner",
    re.IGNORECASE,
)
_CHAPTER_NO = re.compile(r"Chapter\s+(\d+(?:\.\d+)*)", re.IGNORECASE)
# Post tags kept as novel tags (the other tags are site-wide: fiction, novel, translations...)
_NOVEL_TAGS = {"bl", "danmei", "romance"}
_TOC_COUNT_RE = re.compile(r"(\d+) Chapters? \+ (\d+) Extras?", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hiatus": NovelStatus.hiatus,
}


class MoonlitTranslatesCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://moonlittranslates.wordpress.com/"]
    language = "en"
    # Chapters + extras the novel page lists; the difference from the blog feed is not downloaded.
    _toc_total: int = 0

    @property
    def api(self) -> str:
        return "https://public-api.wordpress.com/wp/v2/sites/moonlittranslates.wordpress.com/"

    def read_novel_info(self) -> None:
        super().read_novel_info()
        if self._toc_total > len(self.chapters):
            logger.info(
                "%s: novel page lists %d chapters + extras, %d read from the blog; the rest is not posted on the blog and is not downloaded",
                self.novel_title,
                self._toc_total,
                len(self.chapters),
            )
        # Posts are listed by publish date, which is not reading order (chapters 1-9
        # were posted after 67-106): order by the chapter number in the title.
        keys: list[Any] = []
        for ch in self.chapters:
            m = _CHAPTER_NO.search(ch.title)
            keys.append(tuple(int(x) for x in m.group(1).split(".")) if m else None)
        if all(k is not None for k in keys):
            order = sorted(range(len(keys)), key=lambda i: keys[i])
            self.chapters = [self.chapters[i] for i in order]
            for n, ch in enumerate(self.chapters, 1):
                ch.id = n
        # Words are matched separately: titles may use a non-breaking space where the category name does not.
        name = r"\s+".join(re.escape(w) for w in self.novel_title.split())
        tail = re.compile(r"\s*[–—-]\s*" + name + r"$")
        for ch in self.chapters:
            ch.title = tail.sub("", ch.title).strip()

    # -- novel page metadata ------------------------------------------- #

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        self._parse_tags(cat["id"])
        data = self.get_json(
            f"{self.api}pages?slug={quote_plus(cat['slug'])}&_fields=content.rendered"
        )
        if not data:
            logger.warning("No novel page for %s", cat["slug"])
            return
        soup = self.make_soup(data[0]["content"]["rendered"])
        lines = [" ".join(x.split()) for x in soup.get_text("\n").split("\n")]
        lines = [x for x in lines if x]
        toc = next((m for m in map(_TOC_COUNT_RE.match, lines) if m), None)
        if toc:
            self._toc_total = int(toc.group(1)) + int(toc.group(2))
        self._parse_labels(lines)
        img = soup.select_one("img")
        if img is not None:
            url = self.image_url(img) or ""
            self.novel_cover = url.split("?")[0] or None

    def _parse_tags(self, cat_id: int) -> None:
        """Novel tags: the bl / danmei / romance tags carried by its posts."""
        ids: set[Any] = set()
        for page in range(1, 4):
            posts = self.get_json(
                f"{self.api}posts?categories={cat_id}&per_page=100&page={page}&_fields=tags"
            )
            if not isinstance(posts, list) or not posts:
                break
            ids.update(t for p in posts for t in p.get("tags", []))
            if len(posts) < 100:
                break
        if ids:
            tags = self.get_json(
                f"{self.api}tags?include={','.join(map(str, sorted(ids)))}&per_page=100&_fields=name,slug"
            )
            self.novel_tags = [t["name"] for t in tags if t.get("slug") in _NOVEL_TAGS]

    def _parse_labels(self, lines: list[str]) -> None:
        flat = " ".join(lines)
        fields: dict[str, Any] = {}
        for m in _FIELD_RE.finditer(flat):
            fields.setdefault(m.group(1).lower(), m.group(2).strip())

        if fields.get("author"):
            self.novel_author = fields["author"]
        if fields.get("translator"):
            self.translators = [fields["translator"]]
        status = _STATUS.get(fields.get("status", "").lower())
        if status:
            self.status = status
        # "Title: <name> / <name>" and the English / original title lines
        titles: list[str] = []
        for key in ("title", "english title", "original title"):
            titles += [t.strip() for t in fields.get(key, "").split(" / ")]
        own = self.novel_title.lower()
        self.alternative_titles = [
            t for t in dict.fromkeys(titles) if t and t.lower() != own
        ]

        # Synopsis: the lines after the "Synopsis" label, up to the table of contents.
        start = next(
            (i for i, x in enumerate(lines) if re.search(r"\bSynopsis\b", x)), None
        )
        if start is not None:
            synopsis: list[str] = []
            first = re.split(r"Synopsis", lines[start], maxsplit=1)[-1].strip()
            if first:
                synopsis.append(first)
            for line in lines[start + 1 :]:
                if _TOC_HEAD_RE.search(line) or _LABEL_LINE_RE.match(line):
                    break
                if line.lower() == "start reading":
                    continue
                synopsis.append(line)
            text = "\n".join(synopsis).strip()
            if text:
                self.novel_synopsis = text

    # -- chapter body -------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html)
        if soup.body is None:
            return html
        # The downloader adds the chapter title as a heading: drop the copy in the body.
        num = _CHAPTER_NO.search(chapter.title)
        for p in list(soup.body.find_all("p"))[:4]:
            text = " ".join(p.get_text(" ", strip=True).split())
            if (
                num
                and len(text) < 120
                and re.match(
                    rf"Chapter\s+{re.escape(num.group(1))}(?![\d.])",
                    text,
                    re.IGNORECASE,
                )
            ):
                p.extract()
        for p in list(soup.body.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and (
                text == self.novel_title
                or (len(text) < 250 and _CREDIT_RE.search(text))
            ):
                p.extract()
        for el in list(soup.body.find_all(["p", "div", "h1", "h2", "h3", "h4"])):
            if isinstance(el, Tag) and el.parent is not None:
                text = " ".join(el.get_text(" ", strip=True).split())
                if text and len(text) < 80 and _NAV_RE.match(text):
                    el.extract()
        return "".join(str(c) for c in soup.body.contents)
