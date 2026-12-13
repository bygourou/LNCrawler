"""kinokura.wordpress.com (Kinokura Translation) - human translations of Japanese web novels.

WordPress.com blog. Each novel is a post category and its chapters are the posts
(``WPCategoryTemplate``), read through the public WordPress.com API
(``public-api.wordpress.com/wp/v2/sites/<host>/``) because the blog host itself
answers browsers with a checking challenge.

The novel page (same slug as the category, with a few spelling variants) carries
the cover, the alternative titles and the description. The description is often
offered twice ("From the raw" / "From Novel Update"); the first version is kept.
Chapter bodies end with a translator note about Discord and a "Table of Content"
button, which are dropped.
"""

import difflib
import logging
import re
from html import unescape
from typing import Any, ClassVar
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.models import Chapter
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_ALT_HEAD_RE = re.compile(r"^Alternative Titles?\s*:\s*(.*)$", re.IGNORECASE)
_DESC_HEAD_RE = re.compile(r"^Description\s*:?\s*(.*)$", re.IGNORECASE)
_AUTHOR_RE = re.compile(
    r"original author,?\s*([^,.;]+?)(?:-sensei)?\s*(?:,| if you|$)", re.IGNORECASE
)
_TOC_RE = re.compile(r"^table of contents?$", re.IGNORECASE)
_PROMO_RE = re.compile(r"discord|ko-?fi|patreon", re.IGNORECASE)
_SRC_HINT_RE = re.compile(
    r"^(?:description\s*)?\(?(?:from (?:the (?:raw|source)|novel ?update[^\n)]*)|from the ln)\)?\s*",
    re.IGNORECASE,
)
_STOP_RE = re.compile(
    r"^(?:credits to the original author|table of contents?|previous\s*next$|previous$|next$)",
    re.IGNORECASE,
)
_WP_UPLOADS_RE = re.compile(
    r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$"
)


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return clean
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unescape(text).lower())


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


class KinokuraCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://kinokura.wordpress.com/"]
    language = "en"
    excluded_categories: ClassVar[set[str]] = {
        "uncategorized",
        "announcements",
        "announcement",
        "news",
        "teasers",
        "teaser",
        "updates",
    }

    @property
    def api(self) -> str:
        return "https://public-api.wordpress.com/wp/v2/sites/kinokura.wordpress.com/"

    def read_novel_info(self) -> None:
        super().read_novel_info()
        # Chapter titles are "<novel> ch N" / "<novel> - <subtitle>": drop the novel prefix.
        name = r"\s+".join(re.escape(w) for w in self.novel_title.split())
        prefix = re.compile(
            rf"^{name}\s*(?:ch(?:apter)?\b\.?\s*|[-–—:]\s*)?", re.IGNORECASE
        )
        for ch in self.chapters:
            ch.title = prefix.sub("", ch.title).strip()

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        page = self._novel_page(cat)
        if page is None:
            return
        soup = self.make_soup(page)
        img = soup.select_one("img")
        if img is not None:
            orig = img.get("data-orig-file") or self.image_url(img)
            if orig:
                self.novel_cover = _photon(str(orig)) or None

        alt: list[str] = []
        synopsis: list[str] = []
        in_alt = False
        in_desc = False
        details = soup.select("details")
        first_details = details[0] if details else None
        for el in soup.find_all(["p", "h1", "h2", "h3"]):
            if first_details is not None and first_details in el.parents:
                continue
            text = _text(el)
            if not text:
                continue
            m_alt = _ALT_HEAD_RE.match(text)
            if m_alt:
                in_alt, in_desc = True, False
                if m_alt.group(1).strip():
                    alt.append(m_alt.group(1).strip())
                continue
            m_desc = _DESC_HEAD_RE.match(text)
            if m_desc:
                in_desc, in_alt = True, False
                rest = _SRC_HINT_RE.sub("", m_desc.group(1).strip())
                if rest:
                    synopsis.append(rest)
                continue
            if in_alt:
                if _DESC_HEAD_RE.match(text):
                    in_alt = False
                else:
                    alt.append(text)
                    continue
            if in_desc:
                if _STOP_RE.match(text):
                    in_desc = False
                    continue
                cleaned = _SRC_HINT_RE.sub("", text)
                if cleaned.strip():
                    synopsis.append(cleaned)

        if first_details is not None:
            parts = [_text(p) for p in first_details.find_all("p")]
            synopsis = [p for p in parts if p and not _STOP_RE.match(p)]

        if synopsis:
            self.novel_synopsis = "\n\n".join(synopsis).strip()
        titles = [t for t in alt if t.lower() != self.novel_title.lower()]
        if titles:
            self.alternative_titles = titles

        whole = " ".join(_text(p) for p in soup.find_all("p"))
        m = _AUTHOR_RE.search(whole)
        if m:
            author = m.group(1).strip()
            author = re.sub(r"-sensei$", "", author, flags=re.IGNORECASE).strip()
            if author and len(author) < 80:
                self.novel_author = author

    def _novel_page(self, cat: dict[str, Any]) -> str | None:
        data = self.get_json(
            f"{self.api}pages?slug={quote_plus(str(cat.get('slug', '')))}&_fields=content.rendered"
        )
        if isinstance(data, list) and data:
            return str((data[0].get("content") or {}).get("rendered") or "") or None
        # A few series pages slug their title differently ('...genjitsusugisha',
        # '...shoukougun-3'): take the closest page by slug / title.
        pages = self.get_json(
            f"{self.api}pages?per_page=100&_fields=slug,title,content.rendered"
        )
        if not isinstance(pages, list) or not pages:
            return None
        want_slug = str(cat.get("slug", ""))
        want_title = _norm(str(cat.get("name", "")))

        def common_prefix(a: str, b: str) -> int:
            return next(
                (i for i, (x, y) in enumerate(zip(a, b)) if x != y),
                min(len(a), len(b)),
            )

        def eligible(pg: dict[str, Any]) -> bool:
            # A fallback pick needs evidence beyond bare slug similarity:
            # an exact title match, one slug containing the other ('-3'),
            # or a shared slug prefix of at least 8 chars (spelling drift
            # like 'genjitsushugisha' vs 'genjitsusugisha').
            slug = str(pg.get("slug", ""))
            title = _norm(str((pg.get("title") or {}).get("rendered", "")))
            return bool(
                title == want_title
                or slug.startswith(want_slug)
                or want_slug.startswith(slug)
                or common_prefix(slug, want_slug) >= 8
            )

        def score(pg: dict[str, Any]) -> float:
            slug = str(pg.get("slug", ""))
            title = _norm(str((pg.get("title") or {}).get("rendered", "")))
            if slug == want_slug or title == want_title:
                return 1.0
            if slug.startswith(want_slug) or want_slug.startswith(slug):
                return 0.9
            return difflib.SequenceMatcher(None, slug, want_slug).ratio()

        candidates = [pg for pg in pages if eligible(pg)]
        if not candidates:
            return None
        best = max(candidates, key=score)
        if score(best) < 0.8:
            return None
        logger.info(
            "Novel page for category %s resolved by fallback to page slug %s",
            want_slug,
            best.get("slug", ""),
        )
        return str((best.get("content") or {}).get("rendered") or "") or None

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html)
        if soup.body is None:
            return html
        for el in list(soup.body.find_all(["p", "div", "figure"])):
            if not isinstance(el, Tag) or el.parent is None:
                continue
            text = _text(el)
            if el.name == "figure":
                src = " ".join(str(i.get("src") or "") for i in el.find_all("img"))
                if _PROMO_RE.search(src):
                    el.extract()
                continue
            if (
                text
                and len(text) < 200
                and (
                    _TOC_RE.match(text)
                    or (
                        el.name == "p"
                        and _PROMO_RE.search(text)
                        and re.match(r"^(tn|tl|t/n)\b", text, re.IGNORECASE)
                    )
                )
            ):
                el.extract()
        return self.cleaner.extract_contents(soup.body)
