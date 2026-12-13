"""itsame-translations.com (It's A Me Translations): self-hosted WordPress, human translations.

One WordPress category per novel; its posts are the chapters. The novel's landing page (linked as
"ToC" from its posts) gives the synopsis, the cover and the volumes ("Vol N" headings). The
Ongoing Projects page gives the ongoing status. A category whose posts are all announcements (a
dropped series left with one notice) is not a novel and is not listed. Support, social and
navigation paragraphs are removed from the chapter bodies.
"""

import math
import re
from collections import Counter
from html import unescape
from typing import Any, ClassVar

from bs4 import BeautifulSoup

from lncrawl.models import Chapter, NovelStatus, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

#: a post title that is a site notice, not a chapter
_ANNOUNCEMENT_RE = re.compile(r"^\s*(?:announcements?|notices?)\b", re.IGNORECASE)
#: support, social and navigation paragraphs of the translation template
_PROMO = [
    r"(?i:\bsponsored?\s+chapters?\b|\bsponsor(?:ing)?\s+(?:an\s+extra\s+)?chapters?\b)",
    r"(?i:\b(?:j\s?oin(?:ing)?|here is the|there is|send it in|find me on)\b[^.]{0,60}\bdiscord\b)",
    r"(?i:\bdiscord\b[^.]{0,80}\b(?:updates?|releases?)\b)",
    r"(?i:\b(?:ko-?fi|patreon)\b|\bplease donate\b|\bdonate if\b|\bsomeone donated\b|shameless to ask for donations)",
    r"(?i:^\W*(?:previ\s*ous\b.*?)?\btoc\b.*\bnext\b)",
]

_SUFFIX_RE = re.compile(r"\s*\((?:LN|WN)\)\s*$", re.IGNORECASE)
_VOL_RE = re.compile(r"\bvol(?:ume)?\.?[\s-]*(\d+)", re.IGNORECASE)
_CH_RE = re.compile(r"\b(?:chapter|ch|episode|ep)\.?[\s-]*(\d+)", re.IGNORECASE)
_PART_RE = re.compile(r"\bpart[\s-]*([ivx]+|\d+)\b", re.IGNORECASE)
_MARK_RE = re.compile(
    r"\b(?:vol(?:ume)?|chapter|ch|episode|ep|prologue|epilogue|afterword|illustrations?)\b",
    re.IGNORECASE,
)
_ROMAN = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
}
_VOL_HEAD_RE = re.compile(r"^\s*vol(?:ume)?\.?\s*(\d+)\s*$", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_SYNOPSIS_HEAD_RE = re.compile(r"^\s*(?:description|summary)\s*:?\s*", re.IGNORECASE)


def _norm_url(url: str) -> str:
    return url.split("#")[0].rstrip("/").lower()


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class ItsameTranslationsCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://itsame-translations.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        super().initialize()
        for pattern in _PROMO:
            self.cleaner.bad_text_regex.add(pattern)

    def _categories(self, query: str, pages: int) -> list[dict[str, Any]]:
        cats = super()._categories(query, pages)

        def announcement_only(cat: dict[str, Any]) -> bool:
            posts = self.get_json(
                f"{self.api}posts?categories={cat['id']}&per_page=5&_fields=title"
            )
            titles = [
                unescape(p.get("title", {}).get("rendered", "")) for p in posts or []
            ]
            return bool(titles) and all(_ANNOUNCEMENT_RE.search(t) for t in titles)

        return [c for c in cats if not announcement_only(c)]

    def download_chapter_body(self, chapter: Chapter) -> str:
        html = super().download_chapter_body(chapter)
        soup = self.make_soup(html)
        head = next(
            (
                el
                for el in soup.find_all(["p", "h1", "h2", "h3"])
                if el.get_text(strip=True)
            ),
            None,
        )
        key = re.sub(r"\W+", "", chapter.title).lower()[:20]
        if (
            head is not None
            and key
            and re.sub(r"\W+", "", head.get_text()).lower().startswith(key)
        ):
            head.decompose()
        return str(soup)

    # -- novel ---------------------------------------------------------- #

    def read_novel_info(self) -> None:
        super().read_novel_info()
        self.novel_title = _SUFFIX_RE.sub("", self.novel_title).strip()
        landing = self._landing_url()
        by_url: dict[str, int] = {}
        by_num: dict[int, int] = {}
        if landing:
            soup = self.get_soup(landing)
            self._read_landing(soup)
            by_url, by_num = self._toc_volumes(soup)
            if self._is_ongoing(landing):
                self.status = NovelStatus.ongoing
        self._arrange_chapters(by_url, by_num)

    def _landing_url(self) -> str | None:
        """The novel page: the most common "ToC" link among a few sampled chapter posts.

        One post can link to another page (a stale or moved ToC), so the vote is over several.
        """
        if not self.chapters:
            return None
        n = len(self.chapters)
        votes: Counter[Any] = Counter()
        for i in sorted({0, n // 3, n // 2, (2 * n) // 3, n - 1}):
            post_id = (getattr(self.chapters[i], "extra", None) or {}).get("post_id")
            if not post_id:
                continue
            data = self.get_json(f"{self.api}posts/{post_id}?_fields=content")
            html = (data.get("content") or {}).get("rendered", "")
            for a in self.make_soup(html).select("a[href]"):
                if a.get_text(" ", strip=True).lower() == "toc":
                    votes[a["href"]] += 1
        return votes.most_common(1)[0][0] if votes else None

    def _read_landing(self, soup: BeautifulSoup) -> None:
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")
        body = soup.select_one(".entry-content") or soup.body
        lines = body.get_text("\n", strip=True).split("\n") if body else []
        start = next(
            (i for i, t in enumerate(lines) if _SYNOPSIS_HEAD_RE.match(t)), None
        )
        if start is None:
            return
        parts = [_SYNOPSIS_HEAD_RE.sub("", lines[start], count=1)]
        for text in lines[start + 1 :]:
            if re.match(
                r"^(?:toc\b|table of contents?|vol(?:ume)?\b)", text, re.IGNORECASE
            ):
                break
            parts.append(text)
        parts = [_TAG_RE.sub("", unescape(p)).strip() for p in parts]
        self.novel_synopsis = "\n".join(p for p in parts if p)

    def _toc_volumes(
        self, soup: BeautifulSoup
    ) -> tuple[dict[str, int], dict[int, int]]:
        """Volume of each chapter link of the landing page's "Vol N" table of contents.

        Returns (chapter URL -> volume, chapter number -> volume). The number map covers links whose
        slug differs from the post URL.
        """
        body = soup.select_one(".entry-content") or soup.body
        by_url: dict[str, int] = {}
        by_num: dict[int, int] = {}
        current = 0
        for el in body.find_all(True) if body else []:
            if el.name == "a" and el.get("href"):
                if current:
                    href = str(el["href"])
                    by_url.setdefault(_norm_url(href), current)
                    ch = _CH_RE.search(
                        href.rstrip("/").split("/")[-1].replace("-", " ")
                    )
                    if ch:
                        by_num.setdefault(int(ch.group(1)), current)
                continue
            text = el.get_text(" ", strip=True)
            m = _VOL_HEAD_RE.match(text)
            if m and not el.find("a") and len(text) <= 12:
                current = int(m.group(1))
        return by_url, by_num

    def _is_ongoing(self, landing: str) -> bool:
        soup = self.get_soup(f"{self.home_url}ongoing-projects/")
        listed = {
            _norm_url(str(a["href"])) for a in soup.select("a[href]") if a.get("href")
        }
        return _norm_url(landing) in listed

    def _arrange_chapters(self, by_url: dict[str, int], by_num: dict[int, int]) -> None:
        """Clean titles, order chapters by volume and number, and split them into volumes."""
        name_words = _words(self.novel_title)
        rows: list[Any] = []
        raw_vols: list[int | None] = []
        for idx, chap in enumerate(self.chapters):
            title = self._clean_title(chap.title, name_words)
            vol = _VOL_RE.search(title)
            ch = _CH_RE.search(title)
            if re.search(r"\billustrations?\b", title, re.IGNORECASE):
                num = -2
            elif re.search(r"\bprologue\b", title, re.IGNORECASE):
                num = -1
            else:
                num: int | float = int(ch.group(1)) if ch else math.inf
            if vol:
                vol_no: int | None = int(vol.group(1))
            else:
                vol_no = by_url.get(_norm_url(chap.url))
                if vol_no is None and ch:
                    vol_no = by_num.get(int(ch.group(1)))
            raw_vols.append(vol_no)
            part = _PART_RE.search(title)
            part_no = 0
            if part:
                token = part.group(1).lower()
                part_no = int(token) if token.isdigit() else _ROMAN.get(token, 0)
            rows.append([vol_no, num, part_no, idx, title, chap])

        # unlabelled chapters: the leading ones join the first labelled volume, the others keep the
        # volume of the chapter before them (reading order)
        first = next((v for v in raw_vols if v is not None), 0)
        current = first
        for row in rows:
            if row[0] is None:
                row[0] = current
            current = row[0]
        ordered = sorted(rows, key=lambda r: (r[0], r[1], r[2], r[3]))
        rows = [((r[0], r[1], r[2], r[3]), r[4], r[5]) for r in ordered]

        rows.sort(key=lambda r: r[0])
        numbers = sorted({r[0][0] for r in rows})
        vol_ids = {n: i for i, n in enumerate(numbers, 1)}
        self.volumes = [
            Volume(id=i, title=f"Vol {n}" if n else "") for n, i in vol_ids.items()
        ]
        self.chapters = [
            Chapter(
                id=i,
                title=title,
                url=chap.url,
                volume=vol_ids[key[0]],
                extra=getattr(chap, "extra", None),
            )
            for i, (key, title, chap) in enumerate(rows, 1)
        ]

    @staticmethod
    def _clean_title(title: str, name_words: set[str]) -> str:
        title = _SUFFIX_RE.sub("", title).strip()
        mark = _MARK_RE.search(title)
        if mark and mark.start() > 0:
            prefix = title[: mark.start()]
            # strip only a leading novel name: every word of the prefix must belong to the novel's name
            prefix_words = _words(prefix)
            if (
                prefix_words
                and prefix_words <= name_words
                and not re.search(r"\d", prefix)
            ):
                title = title[mark.start() :]
        return re.sub(r"^[\s:\-–—~]+", "", title).strip()
