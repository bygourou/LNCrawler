# -*- coding: utf-8 -*-
"""Madara theme, translation-group flavour (coins / premium chapters).

Extends MadaraTemplate (search, body) with what translation-group Madara
sites need:

- every field of the ``.post-content_item`` block (Alternative, Author(s),
  Artist(s), Genre(s), Tag(s), Type, Status, Team(s)/Translator) mapped to
  its own attribute;
- placeholder covers (``dflazy``, svg data URIs) dropped;
- chapter rows from ``POST <novel>/ajax/chapters/`` (fallback admin-ajax),
  kept in reading order, volumes from ``li.parent`` groups;
- locked rows skipped and counted: a row is locked when the list marks
  free rows (``free-chap``) and this one is not, or when it carries
  ``premium`` / ``coin`` / a lock icon.
"""
import logging
import re
from typing import List, Optional

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.madara import MadaraTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "on going": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "end": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hold": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
    "canceled": NovelStatus.cancelled,
}
_EMPTY = {"", "updating", "n/a", "na", "-", "unknown", "none"}
_LOCK_RE = re.compile(r"(^|\s)(premium|premium-block|vip|locked)(\s|$)|coin", re.I)
_PLACEHOLDER_RE = re.compile(r"dflazy|(^|/)lazy[-.\w]*\.(png|jpe?g|gif|svg)|^data:|placeholder|no-?image", re.I)
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")


class MadaraTLTemplate(MadaraTemplate):
    is_template = True

    #: body text that marks a locked chapter page
    locked_body_re = re.compile(r"This chapter is locked|Buy it\?|unlock this chapter", re.I)

    def initialize(self) -> None:
        super().initialize()
        self.init_executor(ratelimit=1)

    def parse_search_item(self, tag: Tag) -> SearchResult:
        a = tag.select_one(".post-title h3 a, .post-title a")
        latest = tag.select_one(".latest-chap .chapter a")
        return SearchResult(
            title=a.get_text(" ", strip=True),
            url=self.absolute_url(a["href"]),
            info=latest.get_text(" ", strip=True) if latest else "",
            cover=self.image_url(tag.select_one(".tab-thumb img, img")),
        )

    # -- metadata ------------------------------------------------------ #

    def _items(self, soup: BeautifulSoup) -> dict:
        items = {}
        for item in soup.select(".post-content_item, .post-content .post-status .summary-content"):
            head = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            if not head or not content:
                continue
            key = head.get_text(" ", strip=True).rstrip(":").strip().lower()
            items.setdefault(key, content)
        return items

    @staticmethod
    def _values(tag: Optional[Tag]) -> List[str]:
        if tag is None:
            return []
        links = tag.select("a")
        vals = (
            [a.get_text(" ", strip=True) for a in links]
            if links
            else re.split(r"\s*[,;/]\s*", tag.get_text(" ", strip=True))
        )
        return [v for v in dict.fromkeys(vals) if v and v.lower() not in _EMPTY]

    def _field(self, items: dict, *names: str) -> List[str]:
        for key, tag in items.items():
            if any(key.startswith(n) for n in names):
                return self._values(tag)
        return []

    def parse_cover(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(".summary_image img")
        url = self.image_url(tag) if tag else ""
        if not url or _PLACEHOLDER_RE.search(url):
            og = soup.select_one('meta[property="og:image"]')
            url = self.absolute_url(og["content"]) if og and og.get("content") else ""
        return "" if (not url or _PLACEHOLDER_RE.search(url)) else url

    def parse_summary(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, .manga-excerpt"
        )
        if not tag:
            return ""
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.extract()
        return self.cleaner.extract_contents(tag)

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        if not soup.select_one(".post-title h1, .post-title h3"):
            raise LNException(f"Not a Madara novel page: {self.novel_url}")
        self.novel_title = self.parse_title(soup)
        self.novel_cover = self.parse_cover(soup)
        self.novel_synopsis = self.parse_summary(soup)

        self.translators = []
        items = self._items(soup)
        authors = self._field(items, "author")
        if authors:
            self.novel_author = ", ".join(authors)
        alts = self._field(items, "alternative")
        if alts:
            self.alternative_titles = alts
        teams = self._field(items, "team", "translator", "translation")
        if teams:
            self.translators = teams
        tags = self._field(items, "genre") + self._field(items, "tag")
        tags += [a.get_text(" ", strip=True) for a in soup.select(".genres-content a, .tags-content a")]
        self.novel_tags = [t for t in dict.fromkeys(tags) if t]
        status = self._field(items, "status")
        if status:
            self.status = _STATUS.get(status[0].lower(), NovelStatus.unknown)
        if soup.select_one(".manga-title-badges.adult") or any(
            t.lower() in ("adult", "mature", "smut", "r18", "r-18", "r19") for t in self.novel_tags
        ):
            self.is_adult = True

        self.parse_madara_chapters(soup)

    # -- chapters ------------------------------------------------------ #

    def fetch_chapter_list_soup(self, soup: BeautifulSoup) -> BeautifulSoup:
        clean = self.novel_url.split("?")[0].rstrip("/")
        try:
            res = self.submit_form(f"{clean}/ajax/chapters/")
            ajax = self.make_soup(res)
            if ajax.select_one("li.wp-manga-chapter"):
                return ajax
        except Exception as e:
            logger.debug("ajax/chapters failed: %s", e)
        holder = soup.select_one("#manga-chapters-holder[data-id]")
        if holder:
            res = self.submit_form(
                f"{self.home_url}wp-admin/admin-ajax.php",
                data={"action": "manga_get_chapters", "manga": holder["data-id"]},
            )
            return self.make_soup(res)
        return soup

    def is_locked_row(self, li: Tag, marks_free: bool) -> bool:
        classes = " ".join(li.get("class") or [])
        if marks_free:
            return "free-chap" not in classes
        return bool(_LOCK_RE.search(classes) or li.select_one(".fa-lock, .icon-lock"))

    def parse_madara_chapters(self, soup: BeautifulSoup) -> None:
        lst = self.fetch_chapter_list_soup(soup)
        rows = lst.select("li.wp-manga-chapter")
        marks_free = any("free-chap" in (li.get("class") or []) for li in rows)
        entries = []  # (volume title, a)
        locked = 0
        for li in rows:
            a = li.select_one("a[href]")
            if not a:
                continue
            if self.is_locked_row(li, marks_free):
                locked += 1
                continue
            parent = li.find_parent("li", class_="parent")
            vol = ""
            if parent:
                head = parent.find("a", recursive=False)
                vol = head.get_text(" ", strip=True) if head else ""
            entries.append((vol, a))
        if self.list_is_newest_first(entries):
            entries.reverse()

        vol_ids = {}
        seen = set()
        for vol, a in entries:
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)
            if vol not in vol_ids:
                vol_ids[vol] = len(vol_ids) + 1
                self.volumes.append(Volume(id=vol_ids[vol], title=vol))
            for span in a.select("span, i"):
                span.extract()
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=a.get_text(" ", strip=True),
                    url=url,
                    volume=vol_ids[vol],
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    @staticmethod
    def list_is_newest_first(entries) -> bool:
        """Madara lists newest first; some sites list oldest first."""
        def num(a):
            m = _NUM_RE.search(a.get_text(" ", strip=True))
            return float(m.group(1)) if m else None
        nums = [n for n in (num(a) for _, a in entries) if n is not None]
        if len(nums) >= 2 and nums[0] != nums[-1]:
            return nums[0] > nums[-1]
        return True

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        body = self.select_chapter_body(soup)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_body_re.search(body.get_text(" ", strip=True)[:500]) and len(
            body.get_text(strip=True)
        ) < 1500:
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(body)
