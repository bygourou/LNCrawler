"""Madara theme (``wp-manga``), plain and translation-group flavours.

One implementation for both. ``tl_mode`` selects the translation-group
behaviour:

- every field of the ``.post-content_item`` block (Alternative, Author(s),
  Artist(s), Genre(s), Tag(s), Type, Status, Team(s)/Translator) mapped to
  its own attribute;
- placeholder covers (``dflazy``, svg data URIs) dropped;
- chapter rows from ``POST <novel>/ajax/chapters/`` (fallback admin-ajax),
  kept in reading order, volumes from ``li.parent`` groups;
- locked rows skipped and counted: a row is locked when the list marks
  free rows (``free-chap``) and this one is not, or when it carries
  ``premium`` / ``coin`` / a lock icon.

``MadaraTLTemplate`` below is only the flag carrier, kept so a
translation-group source changes nothing but its import line.
"""

import logging
import re
from collections.abc import Generator, Iterable
from urllib.parse import urlencode

from bs4 import BeautifulSoup, Tag

from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.browser.chapter_only import ChapterOnlyBrowserTemplate
from lncrawl.templates.soup.searchable import SearchableSoupTemplate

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
_LOCK_RE = re.compile(
    r"(^|\s)(premium|premium-block|vip|locked)(\s|$)|coin", re.IGNORECASE
)
_PLACEHOLDER_RE = re.compile(
    r"dflazy|(^|/)lazy[-.\w]*\.(png|jpe?g|gif|svg)|^data:|placeholder|no-?image",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")


class MadaraTemplate(SearchableSoupTemplate, ChapterOnlyBrowserTemplate):
    is_template = True

    #: translation-group flavour (see module docstring); sources opt in via
    #: ``MadaraTLTemplate``.
    tl_mode: bool = False

    #: body text that marks a locked chapter page (tl_mode only)
    locked_body_re = re.compile(
        r"This chapter is locked|Buy it\?|unlock this chapter", re.IGNORECASE
    )

    def initialize(self) -> None:
        self.cleaner.bad_tags.update(["h3"])
        self.cleaner.bad_css.update(['a[href="javascript:void(0)"]'])
        if self.tl_mode:
            self.init_executor(ratelimit=1)

    def select_search_items(self, query: str) -> Generator[Tag]:
        params = {
            "s": query,
            "post_type": "wp-manga",
            "op": "",
            "author": "",
            "artist": "",
            "release": "",
            "adult": "",
        }
        soup = self.get_soup(f"{self.home_url}?{urlencode(params)}")
        yield from soup.select(".c-tabs-item__content")

    def parse_search_item(self, tag: Tag) -> SearchResult:
        if self.tl_mode:
            a = tag.select_one(".post-title h3 a, .post-title a")
            assert a is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
            latest = tag.select_one(".latest-chap .chapter a")
            return SearchResult(
                title=a.get_text(" ", strip=True),
                url=self.absolute_url(a["href"]),
                info=latest.get_text(" ", strip=True) if latest else "",
                cover=self.image_url(tag.select_one(".tab-thumb img, img")),
            )
        a = tag.select_one(".post-title h3 a")
        assert a is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        latest_tag = tag.select_one(".latest-chap .chapter a")
        assert latest_tag is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        latest_text = latest_tag.text
        votes_tag = tag.select_one(".rating .total_votes")
        assert votes_tag is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        votes_text = votes_tag.text
        return SearchResult(
            title=a.text.strip(),
            url=self.absolute_url(a["href"]),
            info=f"{latest_text} | Rating: {votes_text}",
            cover=self.image_url(tag.select_one(".tab-thumb img")),
        )

    def parse_title(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(".post-title h1")
        assert tag  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        for span in tag.select("span"):
            span.extract()
        return tag.text.strip()

    def parse_cover(self, soup: BeautifulSoup) -> str:
        if self.tl_mode:
            tag = soup.select_one(".summary_image img")
            url = self.image_url(tag) if tag else ""
            if not url or _PLACEHOLDER_RE.search(url):
                og = soup.select_one('meta[property="og:image"]')
                url = (
                    self.absolute_url(og["content"]) if og and og.get("content") else ""
                )
            return "" if (not url or _PLACEHOLDER_RE.search(url)) else url
        tag = soup.select_one(".summary_image a img")
        if isinstance(tag, Tag):
            if tag.has_attr("data-src"):
                return self.absolute_url(tag["data-src"])
            if tag.has_attr("src"):
                return self.absolute_url(tag["src"])
        return ""

    def parse_authors(self, soup: BeautifulSoup) -> Generator[str]:
        for a in soup.select('.author-content a[href*="manga-author"]'):
            yield a.text.strip()

    def parse_genres(self, soup: BeautifulSoup) -> Generator[str]:
        for a in soup.select('.genres-content a[rel="tag"]'):
            yield a.text.strip()

    def parse_summary(self, soup: BeautifulSoup) -> str:
        if self.tl_mode:
            tag = soup.select_one(
                ".description-summary .summary__content, .description-summary, .manga-excerpt"
            )
            if not tag:
                return ""
            for bad in tag.select(
                ".c-content-readmore, .content-readmore, script, style"
            ):
                bad.extract()
            return self.cleaner.extract_contents(tag)
        possible_summary = soup.select_one(".description-summary a")
        assert possible_summary is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return self.cleaner.extract_contents(possible_summary)

    # -- tl_mode: novel info ------------------------------------------- #

    def _items(self, soup: BeautifulSoup) -> dict[str, Tag]:
        items: dict[str, Tag] = {}
        for item in soup.select(
            ".post-content_item, .post-content .post-status .summary-content"
        ):
            head = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            if not head or not content:
                continue
            key = head.get_text(" ", strip=True).rstrip(":").strip().lower()
            items.setdefault(key, content)
        return items

    @staticmethod
    def _values(tag: Tag | None) -> list[str]:
        if tag is None:
            return []
        links = tag.select("a")
        vals = (
            [a.get_text(" ", strip=True) for a in links]
            if links
            else re.split(r"\s*[,;/]\s*", tag.get_text(" ", strip=True))
        )
        return [v for v in dict.fromkeys(vals) if v and v.lower() not in _EMPTY]

    def _field(self, items: dict[str, Tag], *names: str) -> list[str]:
        for key, tag in items.items():
            if any(key.startswith(n) for n in names):
                return self._values(tag)
        return []

    def read_novel_info(self) -> None:
        if not self.tl_mode:
            super().read_novel_info()
            return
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
        # Keep the site's Genre and Tag boxes apart (``format_novel`` merges them into
        # ``novel_tags`` for the v2 view, and the v3 adapter recovers the split from
        # ``genres``/``tags``), so the site's own genre/tag boundary reaches the record.
        genres = self._field(items, "genre")
        genres += [
            a.get_text(" ", strip=True) for a in soup.select(".genres-content a")
        ]
        self.genres = [t for t in dict.fromkeys(genres) if t]
        tags = self._field(items, "tag")
        tags += [a.get_text(" ", strip=True) for a in soup.select(".tags-content a")]
        self.tags = [t for t in dict.fromkeys(tags) if t]
        status = self._field(items, "status")
        if status:
            self.status = _STATUS.get(status[0].lower(), NovelStatus.unknown)
        if soup.select_one(".manga-title-badges.adult") or any(
            t.lower() in ("adult", "mature", "smut", "r18", "r-18", "r19")
            for t in (*self.genres, *self.tags)
        ):
            self.is_adult = True

        self.parse_madara_chapters(soup)

    # -- tl_mode: chapters --------------------------------------------- #

    def fetch_chapter_list_soup(self, soup: BeautifulSoup) -> BeautifulSoup:
        clean = self.novel_url.split("?")[0].rstrip("/")
        try:
            res = self.submit_form(f"{clean}/ajax/chapters/")
            ajax = self.make_soup(res)
            if ajax.select_one("li.wp-manga-chapter"):
                return ajax
        except Exception as e:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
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
        entries: list[tuple[str, Tag]] = []  # (volume title, a)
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

        vol_ids: dict[str, int] = {}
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
    def list_is_newest_first(entries: Iterable[tuple[str, Tag]]) -> bool:
        """Madara lists newest first; some sites list oldest first."""

        def num(a: Tag) -> float | None:
            m = _NUM_RE.search(a.get_text(" ", strip=True))
            return float(m.group(1)) if m else None

        nums = [n for n in (num(a) for _, a in entries) if n is not None]
        if len(nums) >= 2 and nums[0] != nums[-1]:
            return nums[0] > nums[-1]
        return True

    def download_chapter_body(self, chapter: Chapter) -> str:
        if not self.tl_mode:
            return super().download_chapter_body(chapter)
        soup = self.get_soup(chapter.url)
        body = self.select_chapter_body(soup)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if (
            self.locked_body_re.search(body.get_text(" ", strip=True)[:500])
            and len(body.get_text(strip=True)) < 1500
        ):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        return self.cleaner.extract_contents(body)

    # -- plain flavour: chapters --------------------------------------- #

    def select_chapter_tags(self, soup: BeautifulSoup) -> Generator[Tag]:
        try:
            clean_novel_url = self.novel_url.split("?")[0].strip("/")
            response = self.submit_form(f"{clean_novel_url}/ajax/chapters/")
            soup = self.make_soup(response)
            chapters = soup.select("ul.main .wp-manga-chapter a")
            yield from reversed(chapters)
            use_alternate = True
        except Exception as e:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
            use_alternate = True
            logger.debug("Failed to fetch chapters using ajax: %s", e)

        if use_alternate:
            nl_id = soup.select_one("#manga-chapters-holder[data-id]")
            if not isinstance(nl_id, Tag):
                logger.debug("No chapter id tag found for alternate method")
                return
            try:
                response = self.submit_form(
                    f"{self.home_url}wp-admin/admin-ajax.php",
                    data={
                        "action": "manga_get_chapters",
                        "manga": nl_id["data-id"],
                    },
                )
                soup = self.make_soup(response)
                chapters = soup.select("ul.main .wp-manga-chapter a")
                yield from reversed(chapters)
            except Exception as e:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
                logger.debug("Failed to fetch chapters using alternate method: %s", e)

    def parse_chapter_item(self, tag: Tag, id: int) -> Chapter:
        return Chapter(
            id=id,
            title=tag.text.strip(),
            url=self.absolute_url(tag["href"]),
        )

    def select_chapter_body(self, soup: BeautifulSoup) -> Tag:
        body = soup.select_one("div.reading-content")
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return body


class MadaraTLTemplate(MadaraTemplate):
    """Translation-group flavour: the same implementation with ``tl_mode`` on."""

    tl_mode = True
