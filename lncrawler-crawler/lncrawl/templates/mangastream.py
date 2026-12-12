"""WordPress MangaStream theme, plain and translation-group flavours.

One implementation for both. ``tl_mode`` selects the translation-group
behaviour:

- authors: ``.spe`` writer links, else the writer links of the series info
  block (``article.hentry``, ``.sertoinfo``, ``.infox``). The WordPress
  uploader ("Posted by") is not a writer link and is never read;
- genres and tags: ``/genre/`` and ``/tag/`` links of the info block only.
  The sidebar lists every genre of the site and is excluded;
- info rows (``.serl`` label/value pairs, or ``.spe`` spans): Status,
  Alternative, Type (-> novel_edition), Translator, and an Artist row that
  credits a translator ("Name ( TL )");
- cover: ``.thumbook`` / ``.sertothumb``, then og:image; placeholders dropped;
- synopsis: the ``.entry-content`` blurb only (``.sertobig`` repeats every
  field and is not used), minus per-range credit lines;
- locked chapters (``.coin-price-pill``, ``img[alt=Locked]``, ``.fa-lock``
  inside the row; ``.epl-num`` reading "[Locked]" or showing a lock emoji;
  ``.epl-title`` showing a lock or starting with "Protected:") are skipped
  and counted;
- chapter titles lose the novel-name prefix ("<Novel> Chapter 380");
- browse: ``series/?order=popular&page=N`` (``browse_path``). The
  ``/series/page/N/`` form repeats page 1 on some sites of this family, so
  it is not used.

``MangaStreamTLTemplate`` below is only the flag carrier, kept so a
translation-group source changes nothing but its import line.
"""

import logging
import re
from collections.abc import Generator, Iterable
from typing import Any, cast
from urllib.parse import urlencode

from bs4 import BeautifulSoup, ResultSet, Tag

from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.browser.optional_volume import OptionalVolumeBrowserTemplate
from lncrawl.templates.browser.searchable import SearchableBrowserTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "on going": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hiatus": NovelStatus.hiatus,
}
#: a chapter row carrying any of these is a locked (paid / coin) chapter
_LOCK_SELECTOR = ".coin-price-pill, img[alt=Locked], .fa-lock"
#: lock emoji in a row's number or title marks a paid / password-protected post
_LOCK_EMOJI = "\U0001f512"
#: genre / tag names that mark an 18+ novel (tl_mode only; "Mature" and "R-15"
#: are general content ratings on these sites and do not mark the novel R18)
_ADULT_TERMS = {"adult", "smut", "hentai", "erotica", "r18", "r-18", "r19", "18+"}
#: info-row labels that carry the translator / translation group
_TRANSLATOR_LABELS = ("translator", "translation", "translated", "team")
#: "( TL )" marks a translator credit in an Artist row
_TL_MARK_RE = re.compile(r"\(\s*TL\s*\)", re.IGNORECASE)
#: chapter-range credit line in a synopsis ("Chapter 12 - 46 : Done by X")
_DONE_BY_RE = re.compile(r"\bDone by\b", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"placeholder|no-?image|default|blank", re.IGNORECASE)
_EDITION_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")
_MAX_BROWSE_PAGES = 30


def _label(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(":").strip().lower()


def _row_locked(row: Tag) -> bool:
    """Row whose .epl-num reads "[Locked]" or shows a lock, or whose .epl-title
    shows a lock or starts with "Protected:" (password-protected post)."""
    num = row.select_one(".epl-num")
    title = row.select_one(".epl-title")
    num_text = num.get_text(" ", strip=True) if num else ""
    title_text = title.get_text(" ", strip=True) if title else ""
    return (
        _LOCK_EMOJI in num_text
        or _LOCK_EMOJI in title_text
        or "[locked]" in num_text.lower()
        or title_text.startswith("Protected:")
    )


def _cell_values(tag: Tag) -> list[str]:
    links = [a.get_text(" ", strip=True) for a in tag.select("a")]
    values = links or [tag.get_text(" ", strip=True)]
    return [v for v in dict.fromkeys(values) if v]


def _rows_matching(rows: dict[str, list[str]], prefixes: Iterable[str]) -> list[str]:
    out: list[str] = []
    for key, values in rows.items():
        if key.startswith(tuple(prefixes)):
            out.extend(values)
    return list(dict.fromkeys(out))


class MangaStreamTemplate(SearchableBrowserTemplate, OptionalVolumeBrowserTemplate):
    is_template = True

    #: translation-group flavour (see module docstring); sources opt in via
    #: ``MangaStreamTLTemplate``.
    tl_mode: bool = False

    #: listing path for browse (tl_mode only: popular order, ``&page=N``)
    browse_path: str = "series/"

    def initialize(self) -> None:
        self.cleaner.bad_tags.update(["h3"])
        if self.tl_mode:
            self.init_executor(ratelimit=1)

    # -- search ---------------------------------------------------------- #

    def _search_url(self, query: str) -> str:
        return f"{self.home_url}?{urlencode({'s': query})}"

    @staticmethod
    def _cards(soup: BeautifulSoup) -> ResultSet[Tag]:
        return soup.select(".listupd article")

    def select_search_items(self, query: str | BeautifulSoup) -> Generator[Tag]:
        if self.tl_mode:
            # Cards sit under .listupd, sometimes one wrapper deeper than the
            # plain default (.listupd > article).
            yield from self._cards(self.get_soup(self._search_url(cast(str, query))))
            return
        params = {"s": cast(str, query)}
        soup = self.get_soup(f"{self.home_url}?{urlencode(params)}")
        yield from soup.select(".listupd > article")

    def select_search_items_in_browser(
        self, query: str | BeautifulSoup
    ) -> Generator[Tag]:
        if self.tl_mode:
            self.visit(self._search_url(cast(str, query)))
            yield from self._cards(self.browser.soup)
            return
        params = {"s": cast(str, query)}
        self.visit(f"{self.home_url}?{urlencode(params)}")
        yield from self.browser.soup.select(".listupd > article")

    def parse_search_item(self, tag: Tag) -> SearchResult:
        if self.tl_mode:
            # Title: the .ntitle span or the heading. Falls back to the link's
            # title attribute, never to the link text (which pulls in the chapter
            # count and rating on some themes).
            link = tag.select_one("a.tip[href]") or tag.select_one("h2 a[href]")
            title_tag = tag.select_one(".ntitle") or tag.select_one("h2")
            title = title_tag.get_text(" ", strip=True) if title_tag else ""
            if not title and link is not None:
                title = str(link.get("title") or "").strip()
            info = tag.select_one("span.nchapter")
            img = tag.select_one("img")
            return SearchResult(
                title=title,
                url=self.absolute_url(link["href"]) if link is not None else "",
                info=info.get_text(" ", strip=True) if isinstance(info, Tag) else "",
                cover=self.image_url(img) if img is not None else None,
            )
        a = tag.select_one("a.tip")
        assert a is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        title_el = tag.select_one("span.ntitle")
        info = tag.select_one("span.nchapter")
        return SearchResult(
            title=title_el.text.strip() if title_el else a.text.strip(),
            url=self.absolute_url(a["href"]),
            info=info.text.strip() if isinstance(info, Tag) else "",
            cover=self.image_url(tag.select_one("img")),
        )

    # -- novel metadata -------------------------------------------------- #

    def parse_title(self, soup: BeautifulSoup) -> str:
        title = soup.select_one("h1.entry-title")
        if not title:
            # Raise (not return "") so the base template retries in the browser;
            # JS-rendered MangaStream sites only have the title client-side.
            raise LNException("No novel title")
        return title.text.strip()

    def parse_title_in_browser(self) -> str:
        self.browser.wait("h1.entry-title")
        return self.parse_title(self.browser.soup)

    def parse_cover(self, soup: BeautifulSoup) -> str | None:
        if self.tl_mode:
            img = soup.select_one(".thumbook img, .sertothumb img")
            url = self.image_url(img) if img is not None else None
            if not url:
                og = soup.select_one("meta[property='og:image']")
                if og is not None and og.get("content"):
                    url = self.absolute_url(og["content"])
            if not url or _PLACEHOLDER_RE.search(url):
                return None
            return url
        tag = soup.select_one(
            ".thumbook img, meta[property='og:image'],.sertothumb img"
        )
        if tag is None:
            return None
        if tag.has_attr("data-src"):
            return self.absolute_url(tag["data-src"])

        if tag.has_attr("src"):
            return self.absolute_url(tag["src"])

        if tag.has_attr("content"):
            return self.absolute_url(tag["content"])
        return None

    def parse_authors(self, soup: BeautifulSoup) -> Generator[str]:
        if self.tl_mode:
            links = soup.select(".spe a[href*='/writer/']")
            if not links:
                block = self._info_block(soup)
                if block is not None:
                    links = block.select("a[href*='/writer/']")
            for a in links:
                name = a.get_text(" ", strip=True)
                if name:
                    yield name
            return
        for a in soup.select(".spe a[href*='/writer/']"):
            yield a.text.strip()

    def parse_genres(self, soup: BeautifulSoup) -> Generator[str]:
        if self.tl_mode:
            yield from self._info_terms(soup)
            return
        for a in soup.select(".bottom.tags a[href*='/tag/']"):
            yield a.text.strip()

    def parse_summary(self, soup: BeautifulSoup) -> str:
        if self.tl_mode:
            tag = soup.select_one(".entry-content")
            if not isinstance(tag, Tag):
                return ""
            # Per-range credit lines ("Chapter 12 - 46 : Done by <group>") are
            # not part of the blurb.
            for p in tag.find_all("p"):
                if _DONE_BY_RE.search(p.get_text(" ", strip=True)):
                    p.decompose()
            return self.cleaner.extract_contents(tag)
        body_tag = soup.select_one(".entry-content")
        assert body_tag is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return self.cleaner.extract_contents(body_tag)

    # -- tl_mode: info block --------------------------------------------- #

    @staticmethod
    def _info_block(soup: BeautifulSoup) -> Tag | None:
        for selector in ("article.hentry", ".sertoinfo", ".infox"):
            block = soup.select_one(selector)
            if block is not None:
                return block
        return None

    def _info_terms(self, soup: BeautifulSoup) -> list[str]:
        block = self._info_block(soup)
        if block is None:
            return []
        terms = [
            a.get_text(" ", strip=True)
            for a in block.select("a[href*='/genre/'], a[href*='/tag/']")
        ]
        # Sites list the same term twice in different case ("Adventure", "adventure").
        unique: dict[str, str] = {}
        for term in terms:
            if term:
                unique.setdefault(term.lower(), term)
        return list(unique.values())

    def _info_rows(self, soup: BeautifulSoup) -> dict[str, list[str]]:
        rows: dict[str, list[str]] = {}
        for row in soup.select(".serl"):
            key = row.select_one(".sername")
            value = row.select_one(".serval")
            if key is not None and value is not None:
                rows.setdefault(
                    _label(key.get_text(" ", strip=True)), _cell_values(value)
                )
        for span in soup.select(".spe > span"):
            label = span.find("b")
            if label is None:
                continue
            label_text = label.get_text(" ", strip=True)
            links = [a.get_text(" ", strip=True) for a in span.select("a")]
            if links:
                values = links
            else:
                text = span.get_text(" ", strip=True)
                values = (
                    [text[len(label_text) :].strip()]
                    if text.startswith(label_text)
                    else []
                )
            rows.setdefault(_label(label_text), [v for v in values if v])
        return rows

    def parse_novel_extras(self, soup: BeautifulSoup) -> None:
        """Info rows that the shared reader does not fill: status, alternative
        titles, translators, edition and the adult flag."""
        rows = self._info_rows(soup)

        status = rows.get("status") or []
        status_text = status[0] if status else ""
        if not status_text:
            badge = soup.select_one(".sertostat")
            status_text = badge.get_text(" ", strip=True) if badge else ""
        parsed = _STATUS.get(status_text.lower()) if status_text else None
        if parsed is not None:
            self.status = parsed

        alts = _rows_matching(
            rows, ("alternative", "other name", "alt name", "also known")
        )
        if not alts:
            # The title line under the h1 (e.g. "你怎么不修仙了"), kept whole:
            # some sites join several titles with commas inside one string.
            alter = soup.select_one(".infox .alter, .sertoinfo .alter")
            text = " ".join(alter.get_text(" ", strip=True).split()) if alter else ""
            alts = [text] if text else []
        if alts:
            self.alternative_titles = alts

        teams = _rows_matching(rows, _TRANSLATOR_LABELS)
        for artist in _rows_matching(rows, ("artist",)):
            if _TL_MARK_RE.search(artist):
                teams.append(_TL_MARK_RE.sub("", artist).strip(" ,;"))
        teams = [t for t in dict.fromkeys(teams) if t]
        if teams:
            self.translators = teams

        types = _rows_matching(rows, ("type",))
        if types:
            edition = _EDITION_SUFFIX_RE.sub("", types[0]).strip()
            if edition:
                self.novel_edition = edition

        if any(t.lower() in _ADULT_TERMS for t in self._info_terms(soup)):
            self.is_adult = True

    def _apply_extras(self, soup: BeautifulSoup | None) -> None:
        if soup is None:
            return
        try:
            self.parse_novel_extras(soup)
        except Exception as e:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
            logger.warning("Failed to parse novel info rows | %s", e)

    # The novel page is read once: the shared reader fetches it through
    # get_novel_soup(), and the extra rows are parsed from that same soup.

    def get_novel_soup(self) -> BeautifulSoup:
        soup = super().get_novel_soup()
        if self.tl_mode:
            self._novel_soup = soup
        return soup

    def read_novel_info_in_soup(self) -> None:
        super().read_novel_info_in_soup()
        if self.tl_mode:
            self._apply_extras(getattr(self, "_novel_soup", None))

    def read_novel_info_in_browser(self) -> None:
        super().read_novel_info_in_browser()
        if self.tl_mode:
            self._apply_extras(self.browser.soup)

    # -- volumes and chapters -------------------------------------------- #

    def select_volume_tags(self, soup: BeautifulSoup) -> Iterable[Tag]:
        return []

    def parse_volume_item(self, tag: Tag, id: int) -> Volume:
        return Volume(id=id)

    def select_chapter_tags(self, parent: Tag) -> Generator[Tag]:
        if self.tl_mode:
            items = parent.select(".eplister li")
            if not items:
                return
            first_li = items[0]
            li_class: Iterable[str] = first_li.get("class") or []
            newest_first = (
                cast(Any, first_li.get("data-num")) == 1 or "tseplsfrst" not in li_class
            )
            ordered = reversed(items) if newest_first else items

            locked = 0
            for li in ordered:
                link = li.select_one("a[href]")
                if link is None:
                    continue
                if li.select_one(_LOCK_SELECTOR) or _row_locked(li):
                    locked += 1
                    continue
                yield link
            if locked:
                logger.info(
                    "Skipped %d locked chapter(s) of %s", locked, self.novel_url
                )
            return
        chapters = parent.select(".eplister li a")
        first_li2 = parent.select_one(".eplister li")
        li_class2: Iterable[str] = (first_li2.get("class") or "") if first_li2 else ""
        if (
            first_li2 is not None and cast(Any, first_li2.get("data-num")) == 1
        ) or "tseplsfrst" not in li_class2:
            yield from reversed(chapters)
        else:
            yield from chapters

    def _parse_chapter_item_plain(
        self, tag: Tag, id: int, vol: Volume | None
    ) -> Chapter:
        # Not every entry in .eplister is a chapter (some sites mix in PDF/extra
        # links with no title node); fall back to the link text defensively.
        title = tag.select_one(".epl-title") or tag.select_one("span")
        return Chapter(
            id=id,
            title=(title.text if isinstance(title, Tag) else tag.get_text()).strip(),
            url=self.absolute_url(tag["href"]),
        )

    def parse_chapter_item(self, tag: Tag, id: int, vol: Volume | None) -> Chapter:
        chapter = self._parse_chapter_item_plain(tag, id, vol)
        if self.tl_mode:
            # Site titles read "<novel title> Chapter N"; keep the chapter part.
            name = (self.novel_title or "").strip()
            title = chapter.title or ""
            if name and title[: len(name)].lower() == name.lower():
                rest = title[len(name) :].lstrip(" -–:|")
                if rest:
                    chapter.title = rest[0].upper() + rest[1:]
        return chapter

    def select_chapter_body(self, soup: BeautifulSoup) -> Tag:
        body = soup.select_one("#readernovel, #readerarea, .entry-content")
        assert body is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        return body

    def visit_chapter_page_in_browser(self, chapter: Chapter) -> None:
        self.visit(chapter.url)
        self.browser.wait("#readernovel, #readerarea, .entry-content,.mainholder")

    # -- tl_mode: browse --------------------------------------------------- #

    def browse_url(self, page: int) -> str:
        url = f"{self.home_url}{self.browse_path}?order=popular"
        return url if page <= 1 else f"{url}&page={page}"

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if not self.tl_mode:
            return super().browse_novels(offset, limit)
        results: list[SearchResult] = []
        seen = set()
        for page in range(1, _MAX_BROWSE_PAGES + 1):
            try:
                soup = self.get_soup(self.browse_url(page))
            except Exception as e:
                if page == 1:
                    raise
                logger.debug("browse page %d failed: %s", page, e)
                break
            new: list[SearchResult] = []
            for card in self._cards(soup):
                link = card.select_one("a.tip[href]")
                if link is None:
                    continue
                url = self.absolute_url(link["href"])
                if url in seen:
                    continue
                seen.add(url)
                new.append(self.parse_search_item(card))
            if not new:
                break
            results.extend(new)
            if len(results) >= offset + limit:
                break
        return results[offset : offset + limit]


class MangaStreamTLTemplate(MangaStreamTemplate):
    """Translation-group flavour: the same implementation with ``tl_mode`` on."""

    tl_mode = True
