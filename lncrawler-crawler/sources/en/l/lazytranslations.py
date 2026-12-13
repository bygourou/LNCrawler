"""Lazy Translations (lazytranslations.com) - WordPress, REST API.

Each novel is a WP category under a translation group (``tl``, ``og``); chapters are
posts. Patreon tiers are categories too (``tier``, ``tier-*``, ``<novel>-t1/-t2/-t3``):
their posts are membership-only, so posts in a tier category are skipped and counted.
Numbered top-level sections (``1-Announcement``, ``2-Translations``) and group parents
are not novels. The novel page (``/<slug>/``) gives author, genres, alternative names,
the summary and the status: the "Status:" genre label, else the menu group the novel sits in
(Ongoing / Finished / Hiatus / Dropped).
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, cast

from bs4 import Tag

from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_TIER_RE = re.compile(r"^tier|-t\d$")
_SECTION_NAME_RE = re.compile(r"^\d+-")
_LABEL_RE = re.compile(
    r"^(Author|Genre|Associated names|Other links|Summary|Chapters)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "finished": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}
_MAX_PAGES = 10
_VOLUME_RE = re.compile(r"^VOLUME\s+[IVXLCDM\d]+\b", re.IGNORECASE)
_CHAPTER_NUM_RE = re.compile(r"chapter\s+(\d+[a-z]?(?:\.\d+[a-z]?)?)", re.IGNORECASE)


def _chapter_key(text: str) -> tuple[Any, ...] | None:
    """The chapter number in a title or link label, leading zeros dropped: 'Chapter 01.1' and
    'Chapter 1.1: ...' both give ('1', '1'). The novel page's links use other permalinks than
    the API, so the number is the only key both sides share."""
    m = _CHAPTER_NUM_RE.search(text or "")
    if not m:
        return None
    return tuple(part.lstrip("0") or "0" for part in m.group(1).lower().split("."))


class LazyTranslationsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://lazytranslations.com/"]
    language = "en"
    locked_body_re = re.compile(
        r"Membership Required|You must be a member to access this content",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        # Site-wide boilerplate: credit lines, image-link text, nav, donation / patron blocks.
        self.cleaner.bad_text_regex.update(
            [
                r"lazytranslations\.com",
                r"Click\s+my image",
                r"Please follow the sites.? socials",
                r"Becoming a patron lets you",
                r"how about a donation",
                r"support me by (donating|becoming)",
                r"new Patron\b",
                r"rate,? (and )?review",
                r"donate through",
                r"^\s*Ko-fi\s*$",
                r"^\s*(Previous( Chapter)?\s*\|?\s*)?TOC\s*\|?\s*(Next( Chapter)?)?\s*$",
                r"^\s*(Previous|Next)( Chapter)?\s*$",
            ]
        )

    # -- catalog ------------------------------------------------------- #

    def _load_meta(self) -> None:
        """Tier and parent category ids, from the full catalog (read once per session)."""
        if getattr(self, "_parent_ids", None) is None:
            full = super()._categories("", _MAX_PAGES)
            self._parent_ids = {c.get("parent") for c in full}
            self._tier_ids = {
                c["id"] for c in full if _TIER_RE.search(c.get("slug", ""))
            }

    def _categories(self, query: str, pages: int) -> list[dict[str, Any]]:
        # Paging, search and browse sorting come from the template; this only drops
        # tiers, numbered section names and group parents.
        self._load_meta()
        return [c for c in super()._categories(query, pages) if self._is_novel(c)]

    def _is_novel(self, c: dict[str, Any]) -> bool:
        return (
            c["id"] not in self._parent_ids
            and c["id"] not in self._tier_ids
            and not _SECTION_NAME_RE.match(unescape(c.get("name", "")).strip())
            and c.get("count", 0) > 0
        )

    def _cat_result(self, c: dict[str, Any]) -> SearchResult:
        # No chapter count: the category count includes membership-only posts.
        return SearchResult(
            title=unescape(c.get("name", "")).strip(),
            url=f"{self.home_url}{c['slug']}/",
        )

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        cat = self.novel_category()
        self._load_meta()
        self.novel_title = unescape(cat["name"]).strip()
        posts: list[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.get_json(
                f"{self.api}posts?categories={cat['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected,categories"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break
        locked = 0
        seen = set()
        prefix = self.novel_title + " "
        for p in posts:
            if (p.get("content") or {}).get("protected") or set(
                p.get("categories") or []
            ) & self._tier_ids:
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if title.startswith(prefix):
                title = title[len(prefix) :].lstrip(" :-–|")
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=title,
                    url=p["link"],
                    volume=1,
                    extra={"post_id": p["id"]},
                )
            )
        if locked:
            logger.info(
                "Skipped %d membership-only chapter(s) of %s", locked, self.novel_url
            )
        self.parse_novel_extras(cat)

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        soup = self.get_soup(f"{self.home_url}{cat['slug']}/")
        body = soup.select_one(".entry-content")
        if body is None:
            logger.warning(
                "No .entry-content on %s; no metadata, one volume", self.novel_url
            )
            self.volumes = [Volume(id=1)]
            return

        img = body.select_one("img[src*='wp-content/uploads']")
        if img is not None:
            self.novel_cover = self.image_url(img)

        # The page lists "Label:" then its value, either on the same line or on the next one.
        sections: dict[str, Any] = {}
        cur = None
        for line in body.get_text("\n", strip=True).split("\n"):
            m = _LABEL_RE.match(line.strip())
            if m:
                cur = m.group(1).lower()
                sections.setdefault(cur, [])
                if m.group(2).strip():
                    sections[cur].append(m.group(2).strip())
            elif cur:
                sections[cur].append(line.strip())

        def items(key: str) -> list[str]:
            out: list[str] = []
            for line in sections.get(key, []):
                out += [x.strip() for x in line.split(",") if x.strip()]
            return list(dict.fromkeys(out))

        self.novel_author = ", ".join(items("author"))
        status_text = [
            t.split(":", 1)[1].strip().lower()
            for t in items("genre")
            if t.lower().startswith("status:")
        ]
        self.novel_tags = [
            t for t in items("genre") if not t.lower().startswith("status:")
        ]
        self.alternative_titles = items("associated names")
        self.novel_synopsis = "\n".join(sections.get("summary", []))

        link = soup.find(
            "a",
            href=lambda h: (
                h is not None and h.rstrip("/") == f"{self.home_url}{cat['slug']}"
            ),
        )
        group = link.find_parent("li") if link is not None else None
        group = (
            group.find_parent(
                "li",
                class_=lambda c: c is not None and "menu-item-has-children" in c,
            )
            if group
            else None
        )
        assert group is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        assert group is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        label = status_text[0] if status_text else None
        if label is None and group is not None and group.find("a") is not None:
            label = cast(Tag, group.find("a")).get_text(" ", strip=True).lower()
        self.status = _STATUS.get(str(label or ""), NovelStatus.unknown)
        self._apply_volumes(body)

    def _apply_volumes(self, body: Tag) -> None:
        """Volumes are the page's "VOLUME N: ..." headings; a chapter link belongs to the
        last heading above it, matched to a chapter by its number. Chapters the page does not
        link keep the previous volume."""
        vol_of: dict[tuple[Any, ...], str] = {}
        current = None
        for el in body.find_all(
            ["h1", "h2", "h3", "h4", "h5", "h6", "p", "strong", "li", "a"]
        ):
            if el.name == "a":
                key = _chapter_key(el.get_text(" ", strip=True))
                if current is not None and key is not None:
                    vol_of.setdefault(key, current)
                continue
            text = el.get_text(" ", strip=True)
            if len(text) < 120 and _VOLUME_RE.match(text):
                current = text
        ids: dict[str, int] = {}
        last = 1
        for ch in self.chapters:
            vol_key = _chapter_key(ch.title or "")
            name = vol_of.get(vol_key) if vol_key is not None else None
            if name is not None:
                ids.setdefault(name, len(ids) + 1)
                last = ids[name]
            ch.volume = last
        self.volumes = [Volume(id=i, title=n) for n, i in ids.items()] or [Volume(id=1)]
