"""8novel.com (無限輕小說) — Chinese web novels in traditional-character presentation.

Chapter bodies are not in the chapter page HTML. Each chapter page
(``/read/<novel_id>/?<cid>``) carries one large inline script that builds the
body URL with a scrambled ``$.get(unescape(...))`` call:

* ``var <arr>="<cid>,<cid>,…".split(',')`` lists every chapter id of the
  novel; the **last array element is a 120-digit blob**, not an id.
* ``<arr>[<arr>.length-1].substr(<cid_var> * <mult> % <mod>, <len>)`` picks
  the 5-digit suffix, where ``<mult>``/``<mod>``/``<len>`` are per-page
  ``var`` constants (3/100/5 on every novel checked, but variable names
  change per novel, so they are resolved from the script, never assumed).
* The escaped prefix ``'%2f%'+<a>+'4%78%74%2f<D>%'+<b>+'f<novel_id>%2f'``
  splices two single-digit vars (7 and 2 on every novel checked) and a
  per-novel channel number ``<D>`` into ``/txt/<D>/<novel_id>/``. ``<D>`` is
  **not** always 4: live checks found ``/txt/4/`` (11192) and ``/txt/1/``
  (3238, 6246, 3347) on this host, so the digit is read from the script's
  ``%74%2f<D>%`` literal. The body URL is then
  ``https://8novel.com/txt/<D>/<novel_id>/<cid><suffix>.html``.

The ``<arr>`` blob and constants are cached per novel after the first
chapter page, so each further chapter costs one request. TOC links are
canonical ``/read/…`` paths on this host (a browser session may be
redirected via an ad host, but the canonical URL answers directly).

The fragment is ``<br>``-separated text with no ``<p>``. Injected material
removed: ``<!--ad…-->`` comment markers, whole ad blocks wrapped in nested
HTML comments (``<div class="d-block…">…<!--only sm visible-->…</div>`` with
a ``sitemaji`` script), and look-alike-glyph watermark lines spelling the
site domain with Cyrillic/Greek/fullwidth substitutes (``⑧ΝｏvΕＬ．Ｃom`` …),
which appear mid-chapter and again at the end. A trailing ``(本章完)``
suffix is also dropped, as is the ``最快更新<novel>最新章節！`` promo line
some channels prepend to every chapter. No ``本章未完``-style lines were
found.

Encoding: every page sampled (home, novel, chapter, search, listings and
``/txt/`` bodies of 10+ novels) declared and decoded as UTF-8. Bodies are
still decode-detected per page (declared charset, then UTF-8 → GBK →
Big5) in case a channel serves GBK.

Free/locked: all chapters on the novels checked (11192: 3428, 38651: 352,
3238: 395, plus 6246/3347 sampled for bodies) are readable without login;
episode links carry no badges. Links that do carry a VIP/lock badge are
skipped and counted. Chapters are grouped in ``div.folder`` blocks, each
with an ``h3`` volume heading (``第一卷`` / ``14``, the trailing count
dropped) and a ``ul.subtitles`` list; web novels have a single ``正文``
folder, light novels many (3238: 26). Light-novel chapters keep
their in-text scanlation credit lines (``台版 轉自…`` / ``錄入：…``), which
are part of the fragment itself.

Verified live 2026-12-13: search/browse cards, novel metadata for ongoing
and finished novels, and first/middle/last chapter bodies on 11192
(ongoing) and 6246 (finished), plus the other novels named above.
"""

import html
import logging
import re
import unicodedata
from typing import ClassVar
from urllib.parse import quote

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_NOVEL_ID_RE = re.compile(r"/novelbooks/(\d+)")
_CHAPTER_ID_RE = re.compile(r"/read/(\d+)/\?([^\s\"'#]+)")
_SUBSTR_RE = re.compile(
    r"([\w$]+)\s*\[[^\]]*\]\s*\.substr\("
    r"\s*[\w$]+\s*\*\s*([\w$]+|\d+)\s*%\s*([\w$]+|\d+)\s*,\s*([\w$]+|\d+)\s*\)"
)
_CHANNEL_RE = re.compile(r"%74%2f(\d+)%")
_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_STYLE_RE = re.compile(r"<style\b[^>]*>.*?</style\s*>", re.IGNORECASE | re.DOTALL)
_AD_COMMENT_RE = re.compile(r"<!--\s*<div\b.*?</div>\s*-->", re.IGNORECASE | re.DOTALL)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_END_MARK_RE = re.compile(r"\s*[（(]本章完[）)]\s*$")
_PROMO_RE = re.compile(r"最快更新.*最新章[節节]")
_AUTHOR_PREFIX_RE = re.compile(r"^作者\s*[:：]?\s*")
_IMG_SRC_RE = re.compile(
    r"<img\b[^>]*?\bsrc\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>\"']+))",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")
_ILLUSTRATION_TITLE_RE = re.compile(r"插图|插圖|彩頁|彩页|illustration", re.IGNORECASE)
_MAX_SEARCH_PAGES = 2  # 24 cards/page; the source keeps at most 50 results
_MAX_RESULTS = 50
_MAX_BROWSE_PAGES = 100

# Look-alike glyphs the site substitutes into its domain watermark
# (e.g. ⒏ВOOK.cОm, ⑧ΝｏvΕＬ．Ｃom). NFKC handles fullwidth/circled forms;
# this map covers the Cyrillic, Greek, box-drawing and katakana homoglyphs.
_CONFUSABLES = str.maketrans(
    {
        "А": "A",
        "а": "a",
        "В": "B",
        "Ь": "B",
        "ь": "b",
        "С": "C",
        "с": "c",
        "Е": "E",
        "е": "e",
        "Ё": "E",
        "ё": "e",
        "К": "K",
        "к": "k",
        "М": "M",
        "м": "m",
        "Н": "H",
        "н": "h",
        "О": "O",
        "о": "o",
        "Р": "P",
        "р": "p",
        "Т": "T",
        "т": "t",
        "Х": "X",
        "х": "x",
        "У": "Y",
        "у": "y",
        "Α": "A",
        "Β": "B",
        "Ε": "E",
        "Η": "H",
        "Ι": "I",
        "Κ": "K",
        "Μ": "M",
        "Ν": "N",
        "Ο": "O",
        "Ρ": "P",
        "Τ": "T",
        "Χ": "X",
        "Ζ": "Z",
        "ο": "o",
        "ν": "v",
        "σ": "o",
        "ρ": "p",
        "τ": "t",
        "χ": "x",
        "ι": "i",
        "κ": "k",
        "┕": "l",
        "┗": "l",
        "└": "l",
        "ヨ": "e",
    }
)
_WATERMARKS = {"8bookcom", "8novelcom"}


def _decode(content: bytes, content_type: str = "") -> str:
    """Decode a page by its declared charset, falling back UTF-8 → GBK → Big5."""
    declared = ""
    meta_match = re.search(
        rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w-]+)", content[:4096], re.IGNORECASE
    )
    if meta_match:
        declared = meta_match.group(1).decode("ascii", "ignore").lower()
    if not declared:
        ct_match = re.search(r"charset=([\w-]+)", content_type or "", re.IGNORECASE)
        if ct_match:
            declared = ct_match.group(1).lower()
    candidates: list[str] = []
    if declared:
        candidates.append("gbk" if declared.startswith("gb") else declared)
    candidates.extend(["utf-8", "gbk", "big5"])
    for encoding in dict.fromkeys(candidates):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
        except LookupError:  # unknown encoding name from a declared charset
            continue
    return content.decode("utf-8", "replace")


def _is_watermark(line: str) -> bool:
    key = unicodedata.normalize("NFKC", line).translate(_CONFUSABLES).casefold()
    return _NON_ALNUM_RE.sub("", key) in _WATERMARKS


def _chapter_kind(title: str) -> str | None:
    return "illustration" if _ILLUSTRATION_TITLE_RE.search(title) else None


def _clean_body(text: str) -> str:
    """Turn the ``<br>``-separated fragment into ``<p>`` paragraphs."""
    text = _SCRIPT_RE.sub("", text)
    text = _STYLE_RE.sub("", text)
    text = _AD_COMMENT_RE.sub("", text)
    text = _COMMENT_RE.sub("", text)
    paragraphs: list[str] = []
    for piece in _BR_RE.split(text):
        piece = _TAG_RE.sub("", piece)
        piece = html.unescape(piece).replace("\u3000", "").strip()
        if not piece:
            continue
        if _is_watermark(piece):
            continue
        if len(piece) < 80 and _PROMO_RE.search(piece):
            continue
        piece = _END_MARK_RE.sub("", piece).strip()
        if piece:
            paragraphs.append(piece)
    return "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)


def _clean_cid(raw: str) -> str:
    """Chapter id from the query part, mirroring the site's own JS cleanup."""
    raw = re.split(r"[&#_\-]", raw, maxsplit=1)[0]
    return re.sub(r"[A-Za-z.]", "", raw)


def _var_value(script: str, token: str) -> int:
    if token.isdigit():
        return int(token)
    match = re.search(rf"(?<![\w$]){re.escape(token)}(?![\w$])\s*=\s*(\d+)", script)
    if not match:
        raise LNException(f"Cannot resolve JS constant {token!r} on chapter page")
    return int(match.group(1))


class Novel8Crawler(Crawler):
    base_url: ClassVar[str | list[str]] = [
        "https://8novel.com/",
        "https://www.8novel.com/",
    ]
    language = "zh"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- fetching -------------------------------------------------------- #

    def _soup(self, url: str) -> BeautifulSoup:
        response = self.get_response(url)
        text = _decode(response.content, str(response.headers.get("content-type", "")))
        self.last_soup_url = url
        return self.make_soup(text)

    def _card(self, link: Tag) -> Tag:
        node: Tag | None = link.parent if isinstance(link.parent, Tag) else None
        while node is not None:
            class_attr = node.get("class")
            classes: list[str] = (
                [str(c) for c in class_attr]
                if isinstance(class_attr, list)
                else [str(class_attr)]
                if class_attr
                else []
            )
            if any(c.startswith("col-") for c in classes):
                return node
            parent = node.parent
            node = parent if isinstance(parent, Tag) else None
        return link

    def _parse_listing(self, soup: BeautifulSoup) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen: set[str] = set()
        for link in soup.select('a[href*="/novelbooks/"]'):
            if link.find_parent(class_="search_key_top") or link.find_parent(
                class_="search_top_sm_li"
            ):
                continue
            match = _NOVEL_ID_RE.search(str(link.get("href") or ""))
            if not match or match.group(1) in seen:
                continue
            seen.add(match.group(1))
            card = self._card(link)
            title = ""
            title_tag = card.select_one("li.nowraphide")
            if isinstance(title_tag, Tag):
                title = title_tag.get_text(strip=True)
            if not title:
                text_link = card.select_one("a.text-blue")
                if isinstance(text_link, Tag):
                    title = str(
                        text_link.get("title") or ""
                    ).strip() or text_link.get_text(" ", strip=True)
            if not title:
                title_attr = str(link.get("title") or "").strip()
                title = (
                    title_attr if len(title_attr) < 80 else link.get_text(strip=True)
                )
            if not title:
                continue
            info_parts: list[str] = []
            for selector in (".search_author", ".cat-smbtn"):
                tag = card.select_one(selector)
                if isinstance(tag, Tag) and tag.get_text(strip=True):
                    info_parts.append(tag.get_text(strip=True))
            count_tag = card.select_one(".more-right-eps") or card.select_one("eps")
            if isinstance(count_tag, Tag) and count_tag.get_text(strip=True):
                info_parts.append(count_tag.get_text(" ", strip=True))
            end_tag = card.select_one(".more-right-end")
            if isinstance(end_tag, Tag) and end_tag.get_text(strip=True):
                info_parts.append(end_tag.get_text(strip=True))
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(link["href"]),
                    info=" | ".join(info_parts) or None,
                    cover=self.image_url(card.select_one("img")),
                )
            )
        return results

    # -- search / browse ------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        if not query.strip():
            return []
        results: list[SearchResult] = []
        seen: set[str] = set()
        for page in range(1, _MAX_SEARCH_PAGES + 1):
            url = f"{self.home_url.rstrip('/')}/search/?key={quote(query)}"
            if page > 1:
                url += f"&page={page}"
            fresh = [
                r for r in self._parse_listing(self._soup(url)) if r.url not in seen
            ]
            if not fresh:
                break
            seen.update(r.url for r in fresh)
            results.extend(fresh)
            if len(results) >= _MAX_RESULTS:
                break
        return results[:_MAX_RESULTS]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        """Latest updates from /booklists/update/, 30 per page."""
        results: list[SearchResult] = []
        seen: set[str] = set()
        page = 1
        while len(results) < offset + limit and page <= _MAX_BROWSE_PAGES:
            if page == 1:
                url = f"{self.home_url.rstrip('/')}/booklists/update/"
            else:
                url = f"{self.home_url.rstrip('/')}/booklists/update/{page}.html"
            fresh = [
                r for r in self._parse_listing(self._soup(url)) if r.url not in seen
            ]
            if not fresh:
                break
            seen.update(r.url for r in fresh)
            results.extend(fresh)
            page += 1
        return results[offset : offset + limit]

    # -- novel ----------------------------------------------------------- #

    @staticmethod
    def _is_locked(link: Tag) -> bool:
        for tag in link.find_all(True):
            classes = " ".join(str(c) for c in (tag.get("class") or []))
            tokens = re.split(r"[\s_-]+", classes.lower())
            if (
                any(t in tokens for t in ("vip", "lock", "locked"))
                or "fa-lock" in tokens
            ):
                return True
        return False

    def read_novel_info(self) -> None:
        soup = self._soup(self.novel_url)

        def meta(prop: str) -> str:
            tag = soup.select_one(f'meta[property="{prop}"]')
            return str(tag.get("content") or "").strip() if isinstance(tag, Tag) else ""

        def text_of(selector: str) -> str:
            tag = soup.select_one(selector)
            return tag.get_text(" ", strip=True) if isinstance(tag, Tag) else ""

        self.novel_title = (
            meta("og:title") or meta("og:novel:book_name") or text_of("li.h2")
        )
        author = meta("og:novel:author") or _AUTHOR_PREFIX_RE.sub(
            "", text_of(".item-info-author")
        )
        self.novel_author = author.strip()
        self.novel_cover = self.absolute_url(meta("og:image")) or self.image_url(
            soup.select_one(".item-cover img")
        )
        self.novel_synopsis = text_of("li.full_text") or meta("og:description")
        category = meta("og:novel:category")
        self.genres = [category] if category else []

        status_text = text_of(".item-info-status")
        if any(word in status_text for word in ("完結", "完结", "完成")):
            self.status = NovelStatus.completed
        elif any(
            word in status_text
            for word in ("停更", "暫停", "暂停", "斷更", "断更", "休更", "休刊")
        ):
            self.status = NovelStatus.hiatus
        elif any(word in status_text for word in ("連載", "连载")):
            self.status = NovelStatus.ongoing
        else:
            self.status = NovelStatus.unknown

        locked = 0
        seen: set[str] = set()

        def group_items(container: Tag) -> tuple[list[tuple[str, str]], int]:
            items: list[tuple[str, str]] = []
            skipped = 0
            for link in container.select("a.episode_li[href]"):
                match = _CHAPTER_ID_RE.search(str(link.get("href") or ""))
                if not match:
                    continue
                novel_id, cid = match.group(1), _clean_cid(match.group(2))
                if not cid or cid in seen:
                    continue
                seen.add(cid)
                if self._is_locked(link):
                    skipped += 1
                    continue
                title = re.sub(r"\s+", " ", link.get_text(" ", strip=True)).strip()
                url = f"{self.home_url.rstrip('/')}/read/{novel_id}/?{cid}"
                items.append((title, url))
            return items, skipped

        folders = soup.select("div.folder")
        if folders:
            for folder in folders:
                heading = folder.select_one("h3.px-2")
                vtitle = ""
                if isinstance(heading, Tag):
                    vtitle = re.sub(
                        r"\s*/\s*\d+\s*$", "", heading.get_text(" ", strip=True)
                    )
                    vtitle = re.sub(r"\s+", " ", vtitle).strip()
                items, skipped = group_items(folder)
                locked += skipped
                if not items:
                    continue
                volume_id = len(self.volumes) + 1
                self.volumes.append(Volume(id=volume_id, title=vtitle))
                for title, url in items:
                    self.chapters.append(
                        Chapter(
                            id=len(self.chapters) + 1,
                            title=title,
                            url=url,
                            volume=volume_id,
                            kind=_chapter_kind(title),
                        )
                    )
        else:
            items, skipped = group_items(soup.select_one(".subtitles") or soup)
            locked += skipped
            for title, url in items:
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=title,
                        url=url,
                        kind=_chapter_kind(title),
                    )
                )
        if locked:
            logger.info("Skipped %d locked chapters of %s", locked, self.novel_title)
        logger.info("Found %d chapters for %s", len(self.chapters), self.novel_title)

    # -- chapter body ---------------------------------------------------- #

    def _chapter_params(
        self, novel_id: str, chapter_url: str
    ) -> tuple[str, int, int, int, str]:
        """(blob, multiplier, modulus, suffix length, channel) for one novel."""
        cache: dict[str, tuple[str, int, int, int, str]] = self.__dict__.setdefault(
            "_params_cache", {}
        )
        if novel_id in cache:
            return cache[novel_id]
        match = _CHAPTER_ID_RE.search(chapter_url)
        page_url = chapter_url
        if match:
            page_url = (
                f"{self.home_url.rstrip('/')}/read/{match.group(1)}"
                f"/?{_clean_cid(match.group(2))}"
            )
        response = self.get_response(page_url)
        script = _decode(
            response.content, str(response.headers.get("content-type", ""))
        )
        substr = _SUBSTR_RE.search(script)
        if not substr:
            raise LNException(f"No body URL builder found on chapter page {page_url}")
        arr_name = substr.group(1)
        arr = re.search(
            rf"var\s+{re.escape(arr_name)}\s*=\s*\"([\d,]+)\"", script
        ) or re.search(rf"{re.escape(arr_name)}\s*=\s*\"([\d,]+)\"", script)
        if not arr:
            raise LNException(f"No chapter id list found on chapter page {page_url}")
        blob = arr.group(1).split(",")[-1]
        mult = _var_value(script, substr.group(2))
        mod = _var_value(script, substr.group(3))
        length = _var_value(script, substr.group(4))
        get_at = script.find("$.get")
        segment = (
            script[max(0, get_at - 2000) : get_at + 2000] if get_at >= 0 else script
        )
        channel_match = _CHANNEL_RE.search(segment) or _CHANNEL_RE.search(script)
        if not channel_match:
            raise LNException(f"No channel number found on chapter page {page_url}")
        channel = channel_match.group(1)
        params = (blob, mult, mod, length, channel)
        cache[novel_id] = params
        return params

    def download_chapter_body(self, chapter: Chapter) -> str:
        match = _CHAPTER_ID_RE.search(chapter.url or "")
        novel_match = _NOVEL_ID_RE.search(self.novel_url or "")
        if match:
            novel_id = match.group(1)
            cid = _clean_cid(match.group(2))
        elif novel_match:
            novel_id = novel_match.group(1)
            cid = ""
        else:
            raise LNException(f"Cannot find novel/chapter id in {chapter.url!r}")
        if not cid.isdigit():
            raise LNException(f"Cannot find chapter id in {chapter.url!r}")
        blob, mult, mod, length, channel = self._chapter_params(novel_id, chapter.url)
        start = (int(cid) * mult) % mod
        suffix = blob[start : start + length]
        url = f"{self.home_url.rstrip('/')}/txt/{channel}/{novel_id}/{cid}{suffix}.html"
        response = self.get_response(url)
        text = _decode(response.content, str(response.headers.get("content-type", "")))
        lowered = text.lower()
        if any(tag in lowered for tag in ("<html", "<head", "<title", "<body")):
            raise LNException(f"Unexpected body page for {url}")
        body = _clean_body(text)
        if body:
            return body
        images: list[str] = []
        for match_img in _IMG_SRC_RE.finditer(text):
            src = next((g for g in match_img.groups() if g), "")
            src = html.unescape(src).strip()
            if src:
                absolute = self.absolute_url(src, chapter.url)
                images.append(f'<p><img src="{html.escape(absolute, quote=True)}"></p>')
        if images:
            return "".join(images)
        raise LNException(f"Empty chapter body for {url}")
