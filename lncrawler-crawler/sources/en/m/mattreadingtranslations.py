"""mattreadingtranslations.com (MattReading) - English translations, self-hosted WordPress.

One WordPress category per novel; its posts are the chapters. The category
name is a short label ("Merchant"), so the novel's title is taken from the
"<Title> - Chapter N" prefix of its posts and matched to the novel list on
/novels/, which also gives the status, cover and synopsis.

Patreon early-access chapters ("Unlock with Patreon") are skipped and counted
in the log. Patreon-only content off the site is not read. The Patreon,
Discord and ad-free promo lines are removed from the body.
"""

import re
from html import unescape
from typing import Any, ClassVar

from lncrawl.core.exeptions import LockedChapter
from lncrawl.models import Chapter, NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

#: "<Novel> - Chapter N": the novel name before the separator
_NAME_RE = re.compile(r"^(.+?)\s+[–—-]\s+(?=Chapter\b)")
#: a novel-list entry: "<Title> (Complete|Ongoing|Hiatus|Dropped)"
_LIST_RE = re.compile(r"^(.+?)\s*\((Complete|Ongoing|Hiatus|Dropped)\)$")
_STATUS = {
    "complete": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}
#: promo lines the site adds to its bodies
_PROMO_PATTERNS = [
    r"patreon\.com",
    r"discord\.gg",
    r"Join my Discord",
    r"support me on Patreon",
    r"Tired of (?:seeing )?Ads",
    r"Any tier of subscription",
]
_PROMO_RE = re.compile("|".join(_PROMO_PATTERNS), re.IGNORECASE)


def _key(text: str) -> str:
    """Comparable form of a title: lowercase letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", unescape(text).lower())


class MattReadingCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://mattreadingtranslations.com/"]
    language = "en"
    has_mtl = False
    excluded_categories = WPCategoryTemplate.excluded_categories | {"novels"}
    #: Patreon early-access posts show this wall in their body
    locked_body_re = re.compile(
        r"To view this content, you must be a member of|Unlock with Patreon",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        super().initialize()
        for pattern in _PROMO_PATTERNS:
            self.cleaner.bad_text_regex.add(pattern)

    def download_chapter_body(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        if not post_id:
            return super().download_chapter_body(chapter)
        data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
        html = data["content"]["rendered"]
        if self.locked_body_re is not None and self.locked_body_re.search(html[:3000]):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        body = self.make_soup(html).body
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        # the post repeats its chapter heading as the first paragraph
        paras = [p for p in body.find_all("p") if p.get_text(strip=True)]
        if paras and re.match(
            re.escape(chapter.title) + r"\b",
            paras[0].get_text(" ", strip=True),
            re.IGNORECASE,
        ):
            paras[0].decompose()
        # trailing Patreon / Discord promo paragraphs; translator notes above them stay
        for p in reversed([p for p in body.find_all("p") if p.get_text(strip=True)]):
            if not _PROMO_RE.search(p.get_text(" ", strip=True)):
                break
            p.decompose()
        return self.cleaner.extract_contents(body)

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        """Title, status, cover and synopsis; chapter titles lose the novel name."""
        name = None
        for ch in self.chapters:
            m = _NAME_RE.search(ch.title)
            if m:
                name = m.group(1).replace("\ufeff", "").strip()
                break
        for ch in self.chapters:
            ch.title = _NAME_RE.sub("", ch.title)
        if not name:
            return
        self.novel_title = name
        entry = self._list_entry(name)
        if not entry:
            return
        url, status = entry
        soup = self.get_soup(url)
        body = soup.select_one(".entry-content")
        if body is None:
            return
        self.status = _STATUS.get(status.lower(), NovelStatus.unknown)
        img = next(
            (
                i
                for i in body.find_all("img")
                if "/wp-content/uploads/" in (i.get("src") or "")
            ),
            None,
        )
        if img is not None:
            self.novel_cover = self.image_url(img)
        paras = [p.get_text(" ", strip=True) for p in body.find_all("p")]
        paras = [t for t in paras if t and not _PROMO_RE.search(t)]
        if paras:
            self.novel_synopsis = "\n".join(paras)

    def _list_entry(self, name: str) -> tuple[Any, ...] | None:
        """(novel page URL, status word) of the /novels/ entry titled ``name``."""
        wanted = _key(name)
        for a in self.get_soup(f"{self.home_url}novels/").select("a[href]"):
            m = _LIST_RE.match(a.get_text(" ", strip=True))
            if m and _key(m.group(1)) == wanted:
                return a["href"], m.group(2)
        return None
