"""House of Hoeni (houseofhoeni.com) - WordPress, REST API.

Each novel is a WP category; its chapters are posts. The catalog is the category list.
A novel's metadata (author, tags, alternative title, table-of-contents volumes) is on its
``/novel/<slug>/`` page, which is matched to the category by name and confirmed by the
page's chapter links. Status comes from the site's group pages: ``/completed-novels/``,
``/ongoing-novels/`` and ``/be-shorts/``, each followed through its ``page/N/`` listing.
Every novel is ``is_adult``: the site's footer carries the 18 U.S.C. 2257 record-keeping
statement that adult sites post, and the site is adult (BL).
"""

import difflib
import logging
import re
from collections import Counter
from html import unescape
from typing import Any, ClassVar, cast

from bs4 import Tag
from slugify import slugify

from lncrawl.core.exeptions import RetryErrorGroup
from lncrawl.models import NovelStatus, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_GROUP_PAGES = {
    "completed-novels": NovelStatus.completed,
    "ongoing-novels": NovelStatus.ongoing,
    "be-shorts": NovelStatus.completed,
}
_NOVEL_LINK_RE = re.compile(r"^https://houseofhoeni\.com/novel/([^/]+)$")
_CHAPTER_LINK_RE = re.compile(r"^https://houseofhoeni\.com/([^/]+)/\d+/?$")
_CHAPTER_NUM_RE = re.compile(r"^Chapter\s+(\d+(?:\.\d+)?)", re.IGNORECASE)
assert _CHAPTER_NUM_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
assert _CHAPTER_NUM_RE is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
_LABEL_RE = re.compile(
    r"(Author|Artist|Tags|Alternative Title)\s*:\s*(.*)$", re.IGNORECASE
)
_NEAREST_NOVELS = (
    5  # novel pages tried, by name similarity, when the name's slug misses
)
_MAX_GROUP_PAGES = (
    20  # group listing pages followed per status group (stops early, see _groups)
)


class HouseOfHoeniCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://houseofhoeni.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._group_cache: dict[str, NovelStatus] | None = None
        self._novel_cache: list[str] | None = None
        # Site-wide translator boilerplate: Discord, Ko-fi and Paypal support notes, donation
        # asks and "check out" recommendations. Each rule is matched against one paragraph.
        # T/N lines are not matched: they carry the translator's notes.
        self.cleaner.bad_text_regex.update(
            [
                r"discord server",
                r"buy me (some )?kofi",
                r"support (me|the translator)\b.*(kofi|ko-fi|paypal)",
                r"paypal payments?",
                r"(?i:buy (from|for) \S+ because they support paypal)",
                r"(?i:\bko-?fi\b)",
                r"(?i:feel free to donate)",
                r"(?i:appreciate all (the|your) support|thank you for (all )?(the|your) support)",
                r"(?i:^\s*(if you (like|enjoy)\b|how about some\b|also,? )[^.]{0,200}\bcheck out\b)",
                r"(?i:^\s*(how|what) about [^?.]{0,200}\?\s*[^.?!]{1,120}\s*$)",
            ]
        )

    def _groups(self) -> dict[str, NovelStatus]:
        """Novel page slug -> status, from the site's group pages (read once per session).

        Each group's listing is followed through ``page/N/`` until a page adds no new novel
        link. Sidebar links are skipped: the sidebar repeats novels of other groups."""
        if self._group_cache is None:
            found: dict[str, NovelStatus] = {}
            for page, status in _GROUP_PAGES.items():
                for n in range(1, _MAX_GROUP_PAGES + 1):
                    url = (
                        f"{self.home_url}{page}/"
                        if n == 1
                        else f"{self.home_url}{page}/page/{n}/"
                    )
                    try:
                        soup = self.get_soup(url)
                    except (
                        RetryErrorGroup
                    ) as e:  # a missing group page only leaves status unknown
                        logger.info("Group page %s unavailable: %s", url, e)
                        break
                    new = 0
                    for a in soup.select("a[href]"):
                        if _in_sidebar(a):
                            continue
                        m = _NOVEL_LINK_RE.match(
                            str(a["href"]).split("#")[0].split("?")[0].rstrip("/")
                        )
                        if m and m.group(1) not in found:
                            found[m.group(1)] = status
                            new += 1
                    if not new:
                        break
            self._group_cache = found
        return self._group_cache

    def _novel_slugs(self) -> list[str]:
        """Slugs of the site's ``novel`` posts (one list request, read once per session)."""
        if self._novel_cache is None:
            data: Any
            try:
                data = self.get_json(f"{self.api}novel?per_page=100&_fields=slug")
            except (
                RetryErrorGroup
            ) as e:  # no list: candidates come from the group pages only
                logger.info("Novel list unavailable: %s", e)
                data = []
            self._novel_cache = [
                d["slug"]
                for d in (data if isinstance(data, list) else [])
                if isinstance(d, dict) and d.get("slug")
            ]
        return self._novel_cache

    def _check_novel(
        self, slugs: list[str], cat: dict[str, Any]
    ) -> tuple[str, Tag] | None:
        """The first of ``slugs`` that is this category's novel page, as (slug, body), or None."""
        for slug in slugs:
            try:
                soup = self.get_soup(f"{self.home_url}novel/{slug}/")
            except RetryErrorGroup as e:
                logger.debug("No novel page /novel/%s/: %s", slug, e)
                continue
            canonical = soup.find("link", rel="canonical")
            if canonical is not None and "/category/" in str(
                canonical.get("href") or ""
            ):
                continue  # /novel/<slug>/ redirected to the category archive
            body = soup.select_one(".entry-content")
            if body is None:
                continue
            # Confirm: the page's own chapters are the category's posts.
            prefixes = Counter(
                m.group(1)
                for a in body.select("a[href]")
                for m in [_CHAPTER_LINK_RE.match(str(a["href"]))]
                if m
            )
            if prefixes and prefixes.most_common(1)[0][0] == cat["slug"]:
                return slug, body
        return None

    def _novel_page(self, cat: dict[str, Any]) -> Any:
        """The ``/novel/<slug>/`` page of a category, or None. The category name's slug is
        tried first, then the novel slugs nearest to it by name. Each candidate must link this
        category's chapters, so no title is hard-coded."""
        base = slugify(unescape(cat.get("name", "")))
        first = list(dict.fromkeys([base, f"the-{base}"]))
        found = self._check_novel(first, cat)
        if found is None:
            pool = list(dict.fromkeys([*self._groups(), *self._novel_slugs()]))
            near = [
                s
                for s in difflib.get_close_matches(
                    base, pool, n=_NEAREST_NOVELS, cutoff=0.0
                )
                if s not in first
            ]
            found = self._check_novel(near, cat)
        return found

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        self.is_adult = True
        found = self._novel_page(cat)
        if found is None:
            logger.info(
                "No novel page for %s; metadata and status left unknown",
                cat.get("name"),
            )
            return
        slug, body = found
        self.status = self._groups().get(slug, NovelStatus.unknown)

        img = body.select_one("img[src*='wp-content/uploads']")
        if img is not None:
            self.novel_cover = self.image_url(img)

        lines = [
            x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()
        ]
        self.novel_author = ""
        authors: list[str] = []
        tags: list[str] = []
        alt: list[str] = []
        cur = None
        for i, line in enumerate(lines):
            m = _LABEL_RE.search(line)
            if m:
                cur = m.group(1).lower()
                value = m.group(2).strip()
                if value:
                    _add(cur, value, authors, tags, alt)
                continue
            # An unlabeled line right after a label is that label's value; only one line is taken.
            if cur in (
                "author",
                "tags",
                "alternative title",
            ) and not _CHAPTER_NUM_RE.match(line):
                _add(cur, line, authors, tags, alt)
            cur = None
        self.novel_author = ", ".join(dict.fromkeys(authors))
        self.novel_tags = list(dict.fromkeys(tags))
        self.alternative_titles = list(dict.fromkeys(alt))

        self.novel_synopsis = self._synopsis(lines)

        self._apply_volumes(lines)

    def _synopsis(self, lines: list[str]) -> str:
        """The text under "Begin Reading", up to the table of contents or the first chapter line."""
        for i, line in enumerate(lines):
            if "Begin Reading" not in line:
                continue
            out = [line.split("Begin Reading", 1)[1].strip()]
            for nxt in lines[i + 1 :]:
                if nxt == "Table of Contents" or _CHAPTER_NUM_RE.match(nxt):
                    break
                out.append(nxt)
            return "\n".join(x for x in out if x)
        return ""

    def _apply_volumes(self, lines: list[str]) -> None:
        """Table-of-contents headings (non-chapter lines followed by a chapter) are volumes."""
        if "Table of Contents" not in lines:
            return
        start = lines.index("Table of Contents") + 1
        vol_of_num: dict[str, str] = {}
        current = None
        for i in range(start, len(lines)):
            line = lines[i]
            if _CHAPTER_NUM_RE.match(line):
                num = cast("re.Match[str]", _CHAPTER_NUM_RE.match(line)).group(1)
                if current is not None:
                    vol_of_num.setdefault(num, current)
            elif (
                len(line) <= 60
                and i + 1 < len(lines)
                and _CHAPTER_NUM_RE.match(lines[i + 1])
            ):
                current = line
        if not vol_of_num:
            return
        names: dict[str, int] = {}
        for ch in self.chapters:
            m = _CHAPTER_NUM_RE.match(ch.title or "")
            name = vol_of_num.get(m.group(1)) if m else None
            if name is None:
                ch.volume = 1
                continue
            names.setdefault(name, len(names) + 1)
            ch.volume = names[name]
        self.volumes = [Volume(id=i, title=n) for n, i in names.items()] or [
            Volume(id=1)
        ]


def _in_sidebar(tag: Tag) -> bool:
    """True inside the theme's sidebar or a widget."""
    for p in tag.parents:
        cls = " ".join(p.get("class") or [])
        if p.name == "aside" or "sidebar" in cls or "widget" in cls:
            return True
    return False


def _add(
    label: str, value: str, authors: list[str], tags: list[str], alt: list[str]
) -> None:
    if label == "author":
        authors += [x.strip() for x in value.split("/") if x.strip()]
    elif label == "tags":
        tags += [x.strip() for x in re.split(r"[,/]", value) if x.strip()]
    elif label == "alternative title":
        alt.append(value)
