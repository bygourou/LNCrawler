# -*- coding: utf-8 -*-
"""WordPress MangaStream theme, translation-group flavour (shared base).

Extends MangaStreamTemplate (search, chapter list, body) with what the
translation-group sites of this family need:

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
  field and is not used);
- locked chapters (``.coin-price-pill``, ``img[alt=Locked]``, ``.fa-lock``
  inside the row; ``.epl-num`` reading "[Locked]" or showing a lock emoji;
  ``.epl-title`` showing a lock or starting with "Protected:") are skipped
  and counted;
- chapter titles lose the novel-name prefix ("<Novel> Chapter 380");
- browse: ``series/?order=popular&page=N``. The ``/series/page/N/`` form
  repeats page 1 on some sites of this family, so it is not used.

Subclasses set ``base_url`` / ``language`` and can override ``browse_path``
or the hooks below.
"""
import logging
import re
from typing import Dict, Generator, List, Optional
from urllib.parse import urlencode

from bs4 import BeautifulSoup, Tag

from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.templates.mangastream import MangaStreamTemplate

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
#: genre / tag names that mark an 18+ novel
# Explicit adult labels only. "Mature" and "R-15" are general content ratings
# on these sites and do not mark the novel as R18.
_ADULT_TERMS = {"adult", "smut", "hentai", "erotica", "r18", "r-18", "r19", "18+"}
#: info-row labels that carry the translator / translation group
_TRANSLATOR_LABELS = ("translator", "translation", "translated", "team")
#: "( TL )" marks a translator credit in an Artist row
_TL_MARK_RE = re.compile(r"\(\s*TL\s*\)", re.I)
#: chapter-range credit line in a synopsis ("Chapter 12 - 46 : Done by X")
_DONE_BY_RE = re.compile(r"\bDone by\b", re.I)
_PLACEHOLDER_RE = re.compile(r"placeholder|no-?image|default|blank", re.I)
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


def _cell_values(tag: Tag) -> List[str]:
    links = [a.get_text(" ", strip=True) for a in tag.select("a")]
    values = links or [tag.get_text(" ", strip=True)]
    return [v for v in dict.fromkeys(values) if v]


def _rows_matching(rows: Dict[str, List[str]], prefixes) -> List[str]:
    out: List[str] = []
    for key, values in rows.items():
        if key.startswith(tuple(prefixes)):
            out.extend(values)
    return list(dict.fromkeys(out))


class MangaStreamTLTemplate(MangaStreamTemplate):
    is_template = True

    #: listing path for browse (popular order, paginated with ``&page=N``)
    browse_path = "series/"

    def initialize(self) -> None:
        super().initialize()
        self.init_executor(ratelimit=1)

    # -- info block ---------------------------------------------------- #

    @staticmethod
    def _info_block(soup: BeautifulSoup) -> Optional[Tag]:
        for selector in ("article.hentry", ".sertoinfo", ".infox"):
            block = soup.select_one(selector)
            if block is not None:
                return block
        return None

    def _info_terms(self, soup: BeautifulSoup) -> List[str]:
        block = self._info_block(soup)
        if block is None:
            return []
        terms = [
            a.get_text(" ", strip=True)
            for a in block.select("a[href*='/genre/'], a[href*='/tag/']")
        ]
        # Sites list the same term twice in different case ("Adventure", "adventure").
        unique: Dict[str, str] = {}
        for term in terms:
            if term:
                unique.setdefault(term.lower(), term)
        return list(unique.values())

    def _info_rows(self, soup: BeautifulSoup) -> Dict[str, List[str]]:
        rows: Dict[str, List[str]] = {}
        for row in soup.select(".serl"):
            key = row.select_one(".sername")
            value = row.select_one(".serval")
            if key is not None and value is not None:
                rows.setdefault(_label(key.get_text(" ", strip=True)), _cell_values(value))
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
                values = [text[len(label_text) :].strip()] if text.startswith(label_text) else []
            rows.setdefault(_label(label_text), [v for v in values if v])
        return rows

    # -- metadata ------------------------------------------------------ #

    def parse_cover(self, soup: BeautifulSoup) -> Optional[str]:
        img = soup.select_one(".thumbook img, .sertothumb img")
        url = self.image_url(img) if img is not None else None
        if not url:
            og = soup.select_one("meta[property='og:image']")
            if og is not None and og.get("content"):
                url = self.absolute_url(og["content"])
        if not url or _PLACEHOLDER_RE.search(url):
            return None
        return url

    def parse_authors(self, soup: BeautifulSoup) -> Generator[str, None, None]:
        links = soup.select(".spe a[href*='/writer/']")
        if not links:
            block = self._info_block(soup)
            if block is not None:
                links = block.select("a[href*='/writer/']")
        for a in links:
            name = a.get_text(" ", strip=True)
            if name:
                yield name

    def parse_genres(self, soup: BeautifulSoup) -> Generator[str, None, None]:
        yield from self._info_terms(soup)

    def parse_summary(self, soup: BeautifulSoup) -> str:
        tag = soup.select_one(".entry-content")
        if not isinstance(tag, Tag):
            return ""
        # Per-range credit lines ("Chapter 12 - 46 : Done by <group>") are
        # not part of the blurb.
        for p in tag.find_all("p"):
            if _DONE_BY_RE.search(p.get_text(" ", strip=True)):
                p.decompose()
        return self.cleaner.extract_contents(tag)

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

        alts = _rows_matching(rows, ("alternative", "other name", "alt name", "also known"))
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

    def _apply_extras(self, soup: Optional[BeautifulSoup]) -> None:
        if soup is None:
            return
        try:
            self.parse_novel_extras(soup)
        except Exception as e:
            logger.warning("Failed to parse novel info rows | %s", e)

    # The novel page is read once: the shared reader fetches it through
    # get_novel_soup(), and the extra rows are parsed from that same soup.

    def get_novel_soup(self) -> BeautifulSoup:
        soup = super().get_novel_soup()
        self._novel_soup = soup
        return soup

    def read_novel_info_in_soup(self) -> None:
        super().read_novel_info_in_soup()
        self._apply_extras(getattr(self, "_novel_soup", None))

    def read_novel_info_in_browser(self) -> None:
        super().read_novel_info_in_browser()
        self._apply_extras(self.browser.soup)

    # -- chapters ------------------------------------------------------ #

    def select_chapter_tags(self, tag: Tag) -> Generator[Tag, None, None]:
        items = tag.select(".eplister li")
        if not items:
            return
        first_li = items[0]
        li_class = first_li.get("class") or []
        newest_first = first_li.get("data-num", 0) == 1 or "tseplsfrst" not in li_class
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
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def parse_chapter_item(self, tag: Tag, id: int, vol: Volume) -> Chapter:
        chapter = super().parse_chapter_item(tag, id, vol)
        # Site titles read "<novel title> Chapter N"; keep the chapter part.
        name = (self.novel_title or "").strip()
        title = chapter.title or ""
        if name and title[: len(name)].lower() == name.lower():
            rest = title[len(name) :].lstrip(" -–:|")
            if rest:
                chapter.title = rest[0].upper() + rest[1:]
        return chapter

    # -- browse -------------------------------------------------------- #

    def _search_url(self, query: str) -> str:
        return f"{self.home_url}?{urlencode(dict(s=query))}"

    def select_search_items(self, query: str):
        # Cards sit under .listupd, sometimes one wrapper deeper than the
        # MangaStream default (.listupd > article).
        yield from self._cards(self.get_soup(self._search_url(query)))

    def select_search_items_in_browser(self, query: str):
        self.visit(self._search_url(query))
        yield from self._cards(self.browser.soup)

    @staticmethod
    def _cards(soup: BeautifulSoup):
        return soup.select(".listupd article")

    def parse_search_item(self, tag: Tag) -> SearchResult:
        # Title: the .ntitle span or the heading. Falls back to the link's
        # title attribute, never to the link text (which pulls in the chapter
        # count and rating on some themes).
        link = tag.select_one("a.tip[href]") or tag.select_one("h2 a[href]")
        title_tag = tag.select_one(".ntitle") or tag.select_one("h2")
        title = title_tag.get_text(" ", strip=True) if title_tag else ""
        if not title and link is not None:
            title = (link.get("title") or "").strip()
        info = tag.select_one("span.nchapter")
        img = tag.select_one("img")
        return SearchResult(
            title=title,
            url=self.absolute_url(link["href"]) if link is not None else "",
            info=info.get_text(" ", strip=True) if isinstance(info, Tag) else "",
            cover=self.image_url(img) if img is not None else None,
        )

    def browse_url(self, page: int) -> str:
        url = f"{self.home_url}{self.browse_path}?order=popular"
        return url if page <= 1 else f"{url}&page={page}"

    def browse_novels(self, offset: int = 0, limit: int = 50) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for page in range(1, _MAX_BROWSE_PAGES + 1):
            try:
                soup = self.get_soup(self.browse_url(page))
            except Exception as e:
                if page == 1:
                    raise
                logger.debug("browse page %d failed: %s", page, e)
                break
            new: List[SearchResult] = []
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
