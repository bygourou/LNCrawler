"""beereads.space (Bee Reads Translations) - WordPress (Kadence), REST API.

The site answers plain HTTP clients with a passive JS challenge (hcdn
"Checking your browser"), so requests go through ``PassiveChallengeMixin``.

Each novel is a WP category; chapters are its posts (``content.rendered``).
The novel page is ``/<slug>-toc/`` when it exists, else ``/<slug>/``: it
gives the cover (og:image), the author / status / tags grid when present,
and the synopsis: the block between the first two rule lines, only when it is
short (a blurb; longer blocks are story excerpts and are left empty).
Taxonomy categories (genre and status buckets) are excluded from the catalog.
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.models import NovelStatus
from lncrawl.templates.browser.challenge import PassiveChallengeMixin
from lncrawl.templates.wp_categories import WPCategoryTemplate

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
}
_RULE = re.compile(r"^[_\-—=\s]{5,}$")
_STOP = re.compile(
    r"^(Translator.s Note|Raw Source|Link to Original|Please support|Reading guide|Chapter\s*\d)",
    re.IGNORECASE,
)
_CHAPTER_TITLE = re.compile(r"(Chapter\s*\d+(?:\.\d+)?\b.*)$", re.IGNORECASE)
_SYNOPSIS_LABEL = re.compile(r"^Synopsis\s*\d*\s*:?$", re.IGNORECASE)
# A blurb is a few short paragraphs; anything longer is a chapter excerpt.
_MAX_SYNOPSIS_PARAS = 8
_MAX_SYNOPSIS_CHARS = 1200
logger = logging.getLogger(__name__)


def _playwright_importable() -> bool:
    try:
        import playwright.async_api  # noqa: F401
    except ImportError:
        return False
    return True


class BeeReadsCrawler(PassiveChallengeMixin, WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://beereads.space/"]
    language = "en"
    has_mtl = False
    is_adult = False
    challenge_wait = 30

    # Category slugs that are buckets, not novels (checked live; post counts in brackets):
    excluded_categories = WPCategoryTemplate.excluded_categories | {
        "esports",  # genre bucket, ESPORTS
        "abo",  # genre bucket, ABO (Alpha/Beta/Omega)
        "bl-yaoi",  # genre bucket, BL/YAOI [113]: shared listing, not one novel
        "bxg",  # genre bucket, BxG [18]
        "yuri",  # genre bucket, Yuri [3]
        "romance",  # genre bucket, ROMANCE [0]
        "reverse-harem",  # genre bucket, REVERSE HAREM [0]
        "transmigration",  # genre bucket, TRANSMIGRATION [0]
        "complete",  # status bucket, Complete [35]: groups finished novels
        "new-releases",  # status bucket, New Releases [5]
        "novel-library",  # site index, Novel Library [135]: groups all novels
        "website-forms",  # site page, Website Forms [2]: not a novel
        "uncategorized",  # WordPress default [2]
    }

    def read_novel_info(self) -> None:
        super().read_novel_info()
        for ch in self.chapters:
            m = _CHAPTER_TITLE.search(ch.title or "")
            if m:
                num = re.search(r"\d+(?:\.\d+)?", m.group(1))
                ch.title = f"Chapter {num.group(0)}" if num else m.group(1).strip()

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        self.status = NovelStatus.unknown
        slug = self.novel_url.rstrip("/").split("/")[-1]
        soup = None
        errors: list[Any] = []
        for path in (f"{slug}-toc/", f"{slug}/"):
            try:
                # make_soup, not get_soup: get_soup would set last_soup and let core's
                # meta-description fallback read this page into the synopsis.
                soup = self.make_soup(self.get_response(f"{self.home_url}{path}"))
                break
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                errors.append(f"{path}: {type(e).__name__}: {e}")
        if soup is None:
            toc_error = Exception("; ".join(errors))
            # No ToC page: keep the category description as synopsis. Log why, since
            # author/status/tags then stay empty. A missing playwright is the usual
            # cause of a failed challenge bootstrap; the mixin only logs that at debug.
            hint = (
                ""
                if _playwright_importable()
                else " Playwright is not installed: install it and its Chromium to pass the challenge."
            )
            logger.warning(
                "No ToC page for %s (%s: %s): author/status/tags left empty.%s",
                slug,
                type(toc_error).__name__,
                toc_error,
                hint,
            )
            return

        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")

        entry = soup.select_one(".entry-content")
        if entry is None:
            return

        grid = entry.select_one(".novel-info-grid")
        if grid:
            for label in grid.select(".novel-label"):
                key = label.get_text(strip=True).lower()
                if key == "tags":
                    tags = [
                        a.get_text(strip=True) for a in grid.select("a[href*='/tag/']")
                    ]
                    self.novel_tags = list(dict.fromkeys(t for t in tags if t))
                    continue
                value = label.find_next_sibling("span")
                text = value.get_text(strip=True) if value else ""
                if key == "author" and text:
                    self.novel_author = text
                elif key == "status":
                    self.status = _STATUS.get(text.lower(), NovelStatus.unknown)

        if not self.novel_cover:
            img = entry.select_one("img[src*='uploads']")
            if img and img.get("src"):
                self.novel_cover = self.absolute_url(img["src"])

        els = entry.find_all(recursive=False)
        rules = [
            i for i, el in enumerate(els) if _RULE.match(el.get_text(" ", strip=True))
        ]
        if len(rules) < 2:
            return
        lines: list[Any] = []
        for el in els[rules[0] + 1 : rules[1]]:
            text = el.get_text(" ", strip=True)
            if el.name == "details" or _STOP.match(text):
                break
            if text and not _SYNOPSIS_LABEL.match(text):
                lines.append(text)
        if (
            lines
            and len(lines) <= _MAX_SYNOPSIS_PARAS
            and sum(map(len, lines)) <= _MAX_SYNOPSIS_CHARS
        ):
            self.novel_synopsis = "\n".join(lines)
