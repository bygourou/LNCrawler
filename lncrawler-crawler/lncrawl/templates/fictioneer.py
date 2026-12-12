"""Fictioneer WordPress theme (many English translation-group sites).

Markers: ``fictioneer`` in the page, stories at ``/story/<slug>/``,
``h1.story__identity-title``, chapter rows ``li.chapter-group__list-item``.

- Story page: title, author (``.story__identity-meta a.author``), cover
  (``.story__thumbnail``), summary (``.story__summary``), tags (``.tag-group``),
  status (``.story__status``), rating label (``_adult``/``_mature`` -> is_adult).
- Chapter list: every chapter is in the story page HTML (folded rows are
  only hidden by CSS). Rows with ``_password`` / ``_premium`` / a lock icon
  are skipped and counted. Several ``.chapter-group`` blocks become volumes.
- Body: ``section.chapter__content .chapter-formatting``.
- Search: ``?s=<q>&post_type=fcn_story`` cards; browse: ``/stories/page/N/``.

Subclasses set ``base_url`` / ``language`` and can override the class
attributes below (``stories_path``, ``body_selector``) or the hooks.
"""

import copy
import html
import logging
import re
from typing import Any
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "oneshot": NovelStatus.completed,
    "one-shot": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hiatus": NovelStatus.hiatus,
}
_LOCKED_ROW = re.compile(r"(^|\s)_(password|premium|private)(\s|$)")
_UNRELEASED_ROW = re.compile(r"(^|\s)_(scheduled|future|draft)(\s|$)")
_AUTHOR_LINE = re.compile(
    r"^\s*(?:Original\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE | re.MULTILINE
)
_MAX_BROWSE_PAGES = 50


class FictioneerTemplate(Crawler):
    is_template = True

    #: listing page of all stories (Fictioneer default)
    stories_path: str = "stories/"
    #: chapter text container
    body_selector: str = (
        "section.chapter__content .chapter-formatting, "
        "#chapter-content .chapter-formatting, section.chapter__content"
    )
    #: opt-in (default off): the story list is the WP REST ``fcn_story``
    #: collection (one request, all stories) and listing cards are
    #: ``li[id^='story-card-']``; for sites whose listing pages repeat or are empty
    rest_story_catalog: bool = False
    summary_html: str = ""

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self.cleaner.bad_css.update(
            [
                ".chapter__actions",
                ".chapter-nav",
                ".eoc-chapter-groups",
                ".chapter__footnotes",
                ".paragraph-tools",
                ".sharedaddy",
                ".wp-block-buttons",
                ".hidden",
            ]
        )

    # -- listings ------------------------------------------------------ #

    def parse_card(self, card: Tag) -> SearchResult | None:
        a = card.select_one(".card__title a[href]")
        if not a:
            return None
        info = []
        chapters = card.select_one(".card__footer-chapters")
        if chapters:
            info.append(chapters.get_text(" ", strip=True) + " chapters")
        status = card.select("span.card__footer-status")
        if status:
            info.append(status[-1].get_text(" ", strip=True))
        img = card.select_one(".card__image img")
        return SearchResult(
            title=a.get_text(" ", strip=True),
            url=self.absolute_url(a["href"]),
            info=" | ".join(i for i in info if i),
            cover=self.image_url(img) if img else None,
        )

    def parse_cards(self, soup: BeautifulSoup | Tag) -> list[SearchResult]:
        selector = (
            "li[id^='story-card-']"
            if self.rest_story_catalog
            else "li.card, .card-list > li"
        )
        results: list[SearchResult] = []
        for card in soup.select(selector):
            label = None if self.rest_story_catalog else card.select_one(".card__label")
            if label and label.get_text(strip=True).lower() not in (
                "story",
                "stories",
                "novel",
                "novels",
            ):
                continue
            res = self.parse_card(card)
            if res:
                results.append(res)
        return results

    def search_novel(self, query: str) -> list[SearchResult]:
        soup = self.get_soup(
            f"{self.home_url}?s={quote_plus(query)}&post_type=fcn_story"
        )
        return self._browse_cards(soup)[:50]

    def _browse_url(self, page: int) -> str:
        url = f"{self.home_url}{self.stories_path}"
        if page > 1:
            url += f"page/{page}/"
        return url

    def _browse_cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        # sidebars (featured stories) reuse the card markup: read the main column first
        for scope in soup.select("main, #main, .main__content"):
            cards = self.parse_cards(scope)
            if cards:
                return cards
        return self.parse_cards(soup)

    def _browse_rest_catalog(self, offset: int, limit: int) -> list[SearchResult]:
        recs: list[dict[str, Any]] = []
        for page in range(1, _MAX_BROWSE_PAGES + 1):
            batch = self.get_json(
                f"{self.home_url}wp-json/wp/v2/fcn_story"
                f"?per_page=100&page={page}&orderby=date&order=desc&_fields=id,link,title,status"
            )
            recs += batch or []
            if len(batch or []) < 100 or offset + limit <= len(recs):
                break
        results: list[SearchResult] = []
        for rec in recs:
            if rec.get("status") != "publish" or not rec.get("link"):
                continue
            title = html.unescape(rec.get("title", {}).get("rendered", "")).strip()
            results.append(SearchResult(title=title, url=rec["link"]))
        return results[offset : offset + limit]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if self.rest_story_catalog:
            return self._browse_rest_catalog(offset, limit)
        # page 1 is always fetched: its card count tells which page holds `offset`
        soup = self.get_soup(self._browse_url(1))
        first_cards = self._browse_cards(soup)
        per = len(first_cards)
        if per == 0:
            return []
        start = offset // per + 1
        first_index = (start - 1) * per  # listing index of results[0]
        results: list[SearchResult] = []
        seen = {r.url for r in first_cards} if start > 1 else set()
        for page in range(start, start + _MAX_BROWSE_PAGES):
            if page == 1:
                page_soup = soup
            else:
                try:
                    page_soup = self.get_soup(self._browse_url(page))
                except Exception as e:
                    code = getattr(getattr(e, "response", None), "status_code", None)
                    if code not in (404, 410):
                        raise
                    if page == start:
                        # offset is past the last page: nothing to return
                        return []
                    logger.debug("browse page %d failed: %s", page, e)
                    break
            new: list[SearchResult] = []
            for r in self._browse_cards(page_soup):
                if r.url not in seen:
                    seen.add(r.url)
                    new.append(r)
            if not new:
                break
            results.extend(new)
            if len(results) >= offset - first_index + limit:
                break
        else:
            logger.warning(
                "Browse of %s stopped at the %d-page cap from page %d; results truncated",
                self.home_url,
                _MAX_BROWSE_PAGES,
                start,
            )
        lo = offset - first_index
        return results[lo : lo + limit]

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        title = soup.select_one(
            "h1.story__identity-title, .story__identity h1, article.story h1"
        )
        if not title:
            raise LNException(f"Not a Fictioneer story page: {self.novel_url}")
        self.novel_title = title.get_text(" ", strip=True)

        authors = [
            a.get_text(" ", strip=True)
            for a in soup.select(".story__identity-meta a.author")
        ]
        if authors:
            self.novel_author = ", ".join(dict.fromkeys(a for a in authors if a))

        cover = soup.select_one(".story__thumbnail a[href], .story__thumbnail img")
        if cover is not None:
            if cover.name == "a":
                self.novel_cover = self.absolute_url(cover["href"])
            else:
                self.novel_cover = self.image_url(cover)
        if not self.novel_cover:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                self.novel_cover = self.absolute_url(og["content"])

        summary = soup.select_one(".story__summary")
        if summary:
            self.summary_html = str(
                summary
            )  # raw copy for subclasses; the cleaner edits in place
            self.novel_synopsis = self.cleaner.extract_contents(copy.copy(summary))
            # translation groups often post under their own account and put
            # the real author in the blurb
            m = _AUTHOR_LINE.search(summary.get_text("\n", strip=True))
            if m:
                self.novel_author = m.group(1).strip()

        # status words (Ongoing, Completed...) are the novel status, not tags
        self.novel_tags = [
            t
            for t in dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select(
                    ".story__taxonomies a.tag-pill, .tag-group a.tag-pill"
                )
                if not {"_fandom"} & set(a.get("class") or [])
            )
            if t.lower() not in _STATUS
        ]

        status = soup.select_one(".story__status")
        if status:
            self.status = _STATUS.get(
                status.get_text(" ", strip=True).lower(), NovelStatus.unknown
            )

        for rating in soup.select(
            ".story__header .rating-letter-label, .story__rating, .story__identity .rating-letter-label"
        ):
            if (
                {"_adult", "_mature"} & set(rating.get("class") or [])
                or str(rating.get("data-tooltip") or "").lower() in ("adult", "mature")
                or rating.get_text(" ", strip=True).lower() in ("adult", "mature")
            ):
                self.is_adult = True

        self.parse_chapter_groups(soup)
        if not self.chapters:
            logger.warning("No free chapters: %s", self.novel_url)

    def parse_chapter_groups(self, soup: BeautifulSoup) -> None:
        groups = soup.select(".chapter-group")
        multi = len(groups) > 1
        seen: set[str] = set()
        locked = 0
        for group in groups or [soup]:
            vol_id = len(self.volumes) + 1
            used = False
            for li in group.select("li.chapter-group__list-item"):
                classes = " ".join(li.get("class") or [])
                if "_folding-toggle" in classes or _UNRELEASED_ROW.search(classes):
                    continue
                a = li.select_one("a.chapter-group__list-item-link[href]")
                if not a:
                    continue
                if _LOCKED_ROW.search(classes) or li.select_one(".fa-lock"):
                    locked += 1
                    continue
                url = self.absolute_url(a["href"])
                if url in seen:
                    continue
                seen.add(url)
                if not used:
                    name_tag = group.select_one(".chapter-group__name")
                    name = (
                        name_tag.get_text(" ", strip=True)
                        if (name_tag and multi)
                        else ""
                    )
                    self.volumes.append(Volume(id=vol_id, title=name))
                    used = True
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=a.get_text(" ", strip=True),
                        url=url,
                        volume=vol_id,
                    )
                )
        if len(self.volumes) == 1:
            self.volumes[0].title = ""
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LockedChapter(
                f"Password-protected chapter (password form, not downloadable): {chapter.url}"
            )
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        return self.cleaner.extract_contents(body)
