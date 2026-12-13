"""wyrdtranslations.blogspot.com: Blogger translation blog, one novel per label.

Route: Blogger feeds (BloggerLabelTemplate). Each novel is a label; titles come from the
label's novel page or post titles. The novel page (``p/<slug>.html``) gives the author,
synopsis and cover. Status is read from the site's Ongoing/Completed index pages only when
the novel page states none, and a novel missing from those pages stays unknown (the index
lists only some novels). Genre and non-novel labels are excluded by a site-level regex
(BL is a genre, FYI and Amazon are not novels).
"""

import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

from slugify import slugify

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

# Labels of a novel page: "Label" on its own line, or "Label: value".
_INFO_LABELS = {
    "author",
    "authors",
    "synopsis",
    "summary",
    "description",
    "status",
    "original name",
    "original publisher",
    "publication date",
    "table of contents",
    "table of content",
}
_TOC_LABELS = {"table of contents", "table of content"}
_BLOCKS = ["p", "li", "div", "h1", "h2", "h3", "h4", "h5", "h6"]
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "complete": NovelStatus.completed,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_INDEX_RE = re.compile(r"(?<![a-z])(ongoing|completed)(?![a-z])", re.IGNORECASE)


def _info_fields(root: Any) -> dict[str, str]:
    """Label values of a novel page: a label's value is the text after "Label:" or the
    following lines up to the next label. The synopsis ends at a separator line or at the
    table of contents. Blank separator lines and undecorated text are ignored."""
    parsed: list[Any] = []
    for el in root.find_all(_BLOCKS):
        if (
            el.find(_BLOCKS) is not None
        ):  # a container: its leaf blocks are read instead
            continue
        text = el.get_text(" ", strip=True)
        if not text:
            continue
        head, sep, rest = text.partition(":")
        if sep and head.strip().lower() in _INFO_LABELS:
            parsed.append((head.strip().lower(), rest.strip()))
        elif text.strip().rstrip(":").strip().lower() in _INFO_LABELS:
            parsed.append((text.strip().rstrip(":").strip().lower(), ""))
        else:
            parsed.append((None, text))

    # Without a synopsis label, the text after the author line is the synopsis.
    after_author = None if any(key == "synopsis" for key, _ in parsed) else "synopsis"
    fields: dict[str, list[Any]] = {}
    current = None
    for key, value in parsed:
        if key is not None:
            if key in _TOC_LABELS:
                current = None
                continue
            current = key
            if value:
                fields.setdefault(key, []).append(value)
                if key == "author":
                    current = after_author
            continue
        if not re.search(r"\w", value):  # separator line
            current = None
            continue
        if current is None:
            continue
        fields.setdefault(current, []).append(value)
        if current == "author":  # the author is a single line
            current = after_author
    return {
        k: (", " if k in ("author", "authors") else "\n").join(v)
        for k, v in fields.items()
    }


class WyrdTranslationsCrawler(BloggerLabelTemplate):
    base_url: ClassVar[str | list[str]] = ["https://wyrdtranslations.blogspot.com/"]
    language = "en"
    excluded_label_re = re.compile(r"^(bl|fyi|amazon)$", re.IGNORECASE)
    # Chapter navigation line ("<Prev> / ToC / <Next>") and the Patreon promo line.
    # One rule for both the paragraph cleaner and the link/text removal in the body.
    # Scoped flag: cleaner.bad_text_regex is matched case-sensitively.
    _NAV = (
        r"(?i:^\W*(?:prev\w*|toc|next\w*)(?:\W+(?:prev\w*|toc|next\w*))*\W*$"
        r"|(?:advanced\s+)?chapters?\s+on\s+patreon)"
    )
    _NAV_RE = re.compile(_NAV)

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(self._NAV)

    def download_chapter_body(self, chapter: Chapter) -> str:
        # Prev / ToC / Next links sit inside the text, so they are removed as links.
        soup = self.get_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LockedChapter(f"Locked chapter (early access): {chapter.url}")
        for tag in body.find_all(True):
            text = tag.get_text(" ", strip=True)
            if 0 < len(text) <= 12 and self._NAV_RE.match(text):
                tag.decompose()
        for s in body.find_all(string=True):
            if self._NAV_RE.match(str(s).strip() or "x"):
                s.extract()
        return self.cleaner.extract_contents(body)

    def _novel_page_slug(self, label: str) -> str | None:
        """The novel page whose chapter list links the label's posts. The label feed has no
        bodies, so the posts' URLs are matched against the pages; pages titled like the
        label are tried first. Cached per label once found."""
        cache = self._cache()["slugs"]
        if cache.get(label):
            return cast(str | None, cache[label])
        paths: list[Any] = []
        for e in self.label_posts(label):
            href = next(
                (
                    l.get("href")
                    for l in e.get("link", [])
                    if l.get("rel") == "alternate"
                ),
                "",
            )
            if urlparse(href).path:
                paths.append(urlparse(href).path)
        if not paths:  # an empty feed is not a verdict: do not cache it
            return None
        pages = self.pages()
        candidates = [
            s
            for s in pages
            if not _INDEX_RE.search(pages[s] or "")
            and not self.excluded_page_re.search(s[:-5])
        ]
        candidates.sort(key=lambda s: slugify(pages[s] or "") != slugify(label))
        found = None
        for slug in candidates:
            if any(p in str(self.get_soup(f"{self.home_url}p/{slug}")) for p in paths):
                found = slug
                break
        if found:  # a miss may be a transient bad response: it is not cached
            cache[label] = found
        return found

    def parse_novel_extras(self, label: str) -> None:
        """Author, synopsis and cover from the novel page; status from the index pages
        only when the novel page does not state one."""
        slug = self._novel_page_slug(label)
        if not slug:
            logger.warning(
                "No novel page for label %s; author, synopsis and cover unavailable",
                label,
            )
            return
        soup = self.get_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one(self.body_selector)
        if body is None:
            logger.warning("No novel page body for label %s", label)
            return

        fields = _info_fields(body)
        self.novel_author = fields.get("author", "")
        self.novel_synopsis = fields.get("synopsis", "")
        img = body.find("img")
        if img is not None:
            self.novel_cover = self.image_url(img)
        if "status" in fields:
            self.status = _STATUS.get(
                fields["status"].strip().lower(), NovelStatus.unknown
            )
        else:
            self.status = self._index_status(slug)

    def _index_status(self, slug: str) -> NovelStatus:
        """Status from the static index pages whose titles say Ongoing or Completed. Used
        only as a fallback; unknown unless exactly one index lists the novel page."""
        found: list[Any] = []
        for page, title in self.pages().items():
            m = _INDEX_RE.search(title or "")
            if not m:
                continue
            status = (
                NovelStatus.ongoing
                if m.group(1).lower() == "ongoing"
                else NovelStatus.completed
            )
            soup = self.get_soup(f"{self.home_url}p/{page}")
            hrefs = (
                str(a.get("href", "") or "").split("?")[0]
                for a in soup.select("a[href]")
            )
            if any(h.endswith(f"/p/{slug}") for h in hrefs):
                found.append(status)
        return found[0] if len(found) == 1 else NovelStatus.unknown
