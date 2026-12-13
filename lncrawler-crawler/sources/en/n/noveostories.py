"""Noveo Stories (noveostories.com) - WordPress, one category per novel.

Chapters are posts from the public REST API. Side stories, extras and seasons
are grouped by arc name into volumes after the main story; a chapter that was
re-posted keeps its newest post. Locked chapters are served as a teaser body
ending in "This chapter is locked. Unlock it on the site to keep reading."; they
are skipped and counted, so a fully locked novel is listed with zero chapters.

Metadata comes from the series page (/series/<slug>/), which exists for most
novel categories. The category archive page carries none of it.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, NamedTuple
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)
_MAX_PAGES = 50

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
    "dropped": NovelStatus.cancelled,
}
# Site genre slugs that mark a novel as adult
_ADULT_GENRES = {"adult", "mature"}
# "Chapter 12", "Ch. 12.5", "Chapter 42 Part 2"
_CHAPTER_RE = re.compile(
    r"\b(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)(?:\s*(?:part|pt\.?)\s*(\d+))?",
    re.IGNORECASE,
)
# "FHAW 05" and "Dh – 05": a short code, then the number and optional part
_CODE_NUM_RE = re.compile(
    r"^\s*(?:[A-Z][A-Z0-9]{1,9}\s+|[A-Za-z][A-Za-z0-9]{1,9}\s*[-:|–—]\s*)"
    r"(\d+(?:\.\d+)?)(?:\s*(?i:part|pt\.?)\s*(\d+))?\b"
)
# "21" alone (the novel name and code were already removed)
_BARE_NUM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")
# Markers of a side arc: "Side Story 01", "Special ...", "Bonus ...", "SS 2 – CH 3", "Season 2"
_SIDE_RE = re.compile(
    r"\b(?:side\s*story|special|bonus|extra|omake|season)\b|\bs{1,2}n?\s*\d+\b|\bsn\b",
    re.IGNORECASE,
)
_SEASON_CODE_RE = re.compile(r"\bs{1,2}n?\s*(\d+)\b", re.IGNORECASE)
_ARC_NOISE_RE = re.compile(r"\b(?:chapter|chap|ch|part|pt)\b\.?", re.IGNORECASE)
# A site code in front of an arc name: "FWOEMETAPM Special Side Story", not "SS 1"
_SITE_CODE_RE = re.compile(r"^\s*[A-Z][A-Z0-9]{1,9}(?=\s+[A-Za-z])\s*")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
# The same code as a prefix before "Chapter", "Ch.", or a number
_CODE_PREFIX_RE = re.compile(
    r"^\s*(?:[A-Z][A-Z0-9]{1,9}\s+|[A-Za-z][A-Za-z0-9]{1,9}\s*[-:|–—]\s*)"
    r"(?=\d|(?i:ch(?:apter)?\.?\s*\d))"
)
# Typographic characters folded to ASCII (one character each, for position matching).
_FOLD = {"‘": "'", "’": "'", "“": '"', "”": '"', " ": " "}
_SEP_RE = re.compile(r"\s*[-:|–—]\s*")


def _name_key(name: str) -> str:
    """Category name as comparable words: case and punctuation ignored."""
    return " ".join(re.findall(r"\w+", unescape(name or "").lower()))


class _Item(NamedTuple):
    post: dict[str, Any]
    title: str
    arc: str  # "" for the main story
    label: str  # arc name as written in the title
    num: float | None  # None when the title has no number
    part: int


def _post_title(post: dict[str, Any]) -> str:
    return unescape((post.get("title") or {}).get("rendered", "")).strip()


def _newest(post: dict[str, Any]) -> tuple[str, int]:
    return post.get("date") or "", post.get("id") or 0


def _series(title: str) -> tuple[str, str, float | None, int]:
    """(arc key, arc label, number, part) of a cleaned title.

    A title with a side marker before its last number is in a side arc, numbered
    by that last number. Any other title is main: "Chapter N [Part M]", "CODE N".
    """
    nums = list(_NUM_RE.finditer(title))
    if nums:
        marker = _SIDE_RE.search(title) or (
            None
            if _CHAPTER_RE.search(title)
            else re.search(r"\bpart\s*\d", title, re.IGNORECASE)
        )
        if marker and marker.start() < nums[-1].start():
            prefix = _SITE_CODE_RE.sub("", title[: nums[-1].start()])
            prefix = _SEASON_CODE_RE.sub(r"Season \1", prefix)
            label = re.sub(
                r"\s+([:,])", r"\1", re.sub(r"\s+", " ", _ARC_NOISE_RE.sub(" ", prefix))
            )
            label = label.strip(" -–—:|·.,")
            arc = " ".join(re.findall(r"\w+", label.lower())) or "side"
            return arc, label, float(nums[-1].group()), 0
    m = _CHAPTER_RE.search(title)
    if m:
        return "", "", float(m.group(1)), int(m.group(2) or 0)
    m = _CODE_NUM_RE.match(title)
    if m:
        return "", "", float(m.group(1)), int(m.group(2) or 0)
    m = _BARE_NUM_RE.match(title)
    if m:
        return "", "", float(m.group(1)), 0
    return "", "", None, 0


def _sorted_in_slots(items: list[_Item]) -> list[_Item]:
    """Numbered items sorted by (number, part, date); unnumbered keep their slot."""
    slots = [i for i, it in enumerate(items) if it.num is not None]
    ordered = sorted(
        (it for it in items if it.num is not None),
        key=lambda it: (it.num, it.part, it.post.get("date") or ""),
    )
    out = list(items)
    for slot, it in zip(slots, ordered):
        out[slot] = it
    return out


def _fold(text: str) -> str:
    # One character in, one character out, so positions match the original.
    return "".join(_FOLD.get(ch, ch).lower()[:1] for ch in text)


def _chapter_title(title: str, novel: str) -> str:
    """Drop the novel name and the site's code prefix from a post title."""
    name = _fold(novel.strip())
    if name and _fold(title).startswith(name):
        rest = title[len(name) :]
        sep = _SEP_RE.match(rest)
        if sep and rest[sep.end() :].strip():
            title = rest[sep.end() :].strip()
    code = _CODE_PREFIX_RE.match(title)
    if code:
        rest = title[code.end() :]
        m = re.match(r"(?:(?i:ch(?:apter)?\.?)\s*)?0*(\d+(?:\.\d+)?)\b(.*)$", rest)
        title = f"Chapter {m.group(1)}{m.group(2)}" if m else rest
    title = title.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", title):
        title = f"Chapter {title}"
    return title


def _own_link_text(link: Tag) -> str:
    """Text belonging to this link, excluding any nested links."""
    parts: list[Any] = []
    for child in link.children:
        if getattr(child, "name", None) == "a":
            continue
        text = (
            child.get_text(" ", strip=True)
            if getattr(child, "get_text", None)
            else str(child)
        )
        if text.strip():
            parts.append(text.strip())
    return " ".join(parts)


class NoveoStoriesCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://noveostories.com/"]
    language = "en"
    has_mtl = False
    locked_body_re = re.compile(r"This chapter is locked\.", re.IGNORECASE)

    @staticmethod
    def _one_per_name(cats: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """One category per normalised name: the one with most posts (listed in place)."""
        best: dict[str, Any] = {}
        for c in cats:
            key = _name_key(c.get("name", ""))
            if key not in best or (c.get("count", 0), c["id"]) > (
                best[key].get("count", 0),
                best[key]["id"],
            ):
                best[key] = c
        keep = {c["id"] for c in best.values()}
        return [c for c in cats if c["id"] in keep]

    def search_novel(self, query: str) -> list[SearchResult]:
        cats = self._one_per_name(self._categories(f"&search={quote_plus(query)}", 1))
        return [self._cat_result(c) for c in cats][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        cats = self._one_per_name(
            self._categories("&orderby=count&order=desc", _MAX_PAGES)
        )
        return [self._cat_result(c) for c in cats][offset : offset + limit]

    def _same_name_cats(self, cat: dict[str, Any]) -> list[dict[str, Any]]:
        """All categories holding this novel (a re-created category keeps the name)."""
        key = _name_key(cat.get("name", ""))
        found = self._categories(f"&search={quote_plus(unescape(cat['name']))}", 1)
        out = [
            c
            for c in found
            if _name_key(c.get("name", "")) == key and c["id"] != cat["id"]
        ]
        return [cat] + out

    def read_novel_info(self) -> None:
        cat = self.novel_category()
        self.novel_title = unescape(cat["name"]).strip()
        if cat.get("description"):
            self.novel_synopsis = cat["description"].strip()

        posts: list[dict[str, Any]] = []
        for sib in self._same_name_cats(cat):
            for page in range(1, _MAX_PAGES + 1):
                data = self.get_json(
                    f"{self.api}posts?categories={sib['id']}&per_page=100&page={page}"
                    "&orderby=date&order=asc&_fields=id,link,date,title,content"
                )
                if not isinstance(data, list) or not data:
                    break
                posts += data
                if len(data) < 100:
                    break

        locked = 0
        seen = set()
        items: list[_Item] = []
        for p in posts:
            raw_title = _post_title(p)
            body = (p.get("content") or {}).get("rendered", "")
            if (
                self.locked_body_re is not None and self.locked_body_re.search(body)
            ) or (self.locked_title_re and self.locked_title_re.search(raw_title)):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            title = _chapter_title(raw_title, self.novel_title)
            items.append(_Item(p, title, *_series(title)))

        # A repost of the same (arc, number, part) keeps its newest post.
        newest: dict[Any, Any] = {}
        for it in items:
            if it.num is not None:
                key = (it.arc, it.num, it.part)
                if key not in newest or _newest(it.post) > _newest(newest[key].post):
                    newest[key] = it
        kept = [
            it
            for it in items
            if it.num is None or newest[(it.arc, it.num, it.part)] is it
        ]
        if len(kept) < len(items):
            logger.info(
                "%s: dropped %d repost(s)", self.novel_title, len(items) - len(kept)
            )

        # Main story first, then each side arc in order of first appearance.
        labels: dict[str, Any] = {}
        for it in kept:
            labels.setdefault(it.arc, it.label)
        self.volumes = []
        for vol_id, arc in enumerate(dict.fromkeys(["", *labels]), start=1):
            group = _sorted_in_slots([it for it in kept if it.arc == arc])
            if not group:
                continue
            label = labels[arc]
            self.volumes.append(Volume(id=vol_id, title=label))
            for it in group:
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=it.title,
                        url=it.post["link"],
                        volume=vol_id,
                        volume_title=label or None,
                        extra={"post_id": it.post["id"]},
                    )
                )
        if not self.volumes:
            self.volumes = [Volume(id=1)]

        logger.info(
            "%s: %d free chapter(s), skipped %d locked",
            self.novel_title,
            len(self.chapters),
            locked,
        )
        self.parse_novel_extras(cat)

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        # make_soup(get_response()) instead of get_soup(): last_soup stays unset,
        # so the core og:description fallback cannot copy a blurb from this page.
        url = f"{self.home_url}series/{cat['slug']}/"
        try:
            soup = self.make_soup(self.get_response(url))
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning("No series page for %s: %s", self.novel_title, e)
            return

        syn = soup.select_one("#synopsis")
        if syn:
            paras = [
                p.get_text(" ", strip=True) for p in syn.find_all("p", recursive=False)
            ]
            self.novel_synopsis = "\n".join(t for t in paras if t)

        tags = soup.select(".series-tags a[href]")
        genre_links = [a for a in tags if "/genre/" in a["href"]]
        genres = [_own_link_text(a) for a in genre_links]
        self.is_adult = any(
            str(a["href"]).rstrip("/").rsplit("/", 1)[-1] in _ADULT_GENRES
            for a in genre_links
        )
        labels: list[Any] = []
        for a in tags:
            if "/tag/" in a["href"]:
                labels += [
                    part.strip()
                    for part in _own_link_text(a).split("#")
                    if part.strip()
                ]
        self.novel_tags = list(dict.fromkeys(t for t in genres + labels if t))

        hero = soup.select_one(".series-hero-body")
        if hero:
            orig = hero.select_one(".series-orig")
            if orig:
                # "<original title> | <character or lead name>": keep the title.
                first = orig.get_text(" ", strip=True).split("|")[0].strip()
                if first:
                    self.alternative_titles = [first]
            by = hero.select_one(".series-by")
            if by:
                name = re.sub(
                    r"^by\s+", "", by.get_text(" ", strip=True), flags=re.IGNORECASE
                ).strip()
                if name:
                    self.novel_author = name
            date = hero.select_one(".series-date")
            m = (
                re.search(r"·\s*([A-Za-z]+)\s*$", date.get_text(" ", strip=True))
                if date
                else None
            )
            self.status = (
                _STATUS.get(m.group(1).lower(), NovelStatus.unknown)
                if m
                else NovelStatus.unknown
            )

        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            self.novel_cover = self.absolute_url(og["content"])
