"""DarNan Translations (gratuit-4049025.webador.com). Webador (JouwWeb) static site, human English.

Novel index: /on-going-novels and /finished-novels (the index also gives the status). Novel page: metadata
text block and a partial chapter list. The full chapter list is sitemap.xml: chapter URLs are nested
(prev/cur slugs), and the last segment is "<prefix>-chapter-N-<title>". The prefixes are read from the
novel page's own links (a novel can use more than one prefix).
Body: paragraphs in #main-content (the title heading and nav links are not <p>).
"""

import difflib
import logging
import re
from collections import Counter, defaultdict
from typing import Any, ClassVar
from urllib.parse import urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

HOME = "https://gratuit-4049025.webador.com/"
# Slug prefixes at least this similar to a novel's own prefix count as that novel (typo'd slugs).
FUZZY_PREFIX = 0.8
INDEXES = ("on-going-novels", "finished-novels")
NOVEL_RE = re.compile(r"/(?:on-going-novels|finished-novels)/([a-z0-9-]+)")
CHAPTER_RE = re.compile(r"^(?P<prefix>.+?)-chapter-(?P<num>\d+)")
META_STOP = (
    r"(?:Alternative|\d+\s+chapters|Original novel|Genre|Translation|Description)"
)
# Site-wide notice printed under the chapter list of the novel page and in chapter bodies.
BOILERPLATE_RE = re.compile(r"^Even chapters are available", re.IGNORECASE)
# Genre words on the page run together with spaces, so they are matched from a known list (longest first).
GENRES = (
    "Shounen Ai",
    "Slice of Life",
    "Martial Arts",
    "Supernatural",
    "Psychological",
    "Shounen",
    "Xianxia",
    "Yaoi",
    "Smut",
    "Adult",
    "Mature",
    "Romance",
    "Fantasy",
    "Action",
    "Comedy",
    "Drama",
    "Mystery",
    "Horror",
    "Sci-fi",
    "Historical",
    "Wuxia",
    "Xuanhuan",
)
GENRE_RE = re.compile(
    r"\b(" + "|".join(re.escape(g) for g in GENRES) + r")\b", re.IGNORECASE
)


class DarNanCrawler(Crawler):
    base_url: ClassVar[list[Any]] = [HOME]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    def _novel_index(self) -> list[Any]:
        """(slug, title, url) for every novel linked from the index pages; the title is the link text."""
        seen, out = set(), []
        for index in INDEXES:
            soup = self.get_soup(f"{HOME}{index}")
            for a in soup.select("a[href]"):
                m = NOVEL_RE.search(str(a["href"]).split("#")[0].rstrip("/"))
                if m and m.group(1) not in seen:
                    seen.add(m.group(1))
                    title = " ".join(a.get_text(" ", strip=True).split())
                    title = title or m.group(1).replace("-", " ").title()
                    out.append((m.group(1), title, f"{HOME}{index}/{m.group(1)}"))
        return out

    def search_novel(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [
            SearchResult(title=title, url=url)
            for slug, title, url in self._novel_index()
            if q in title.lower() or q in slug.replace("-", " ")
        ][:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            SearchResult(title=title, url=url) for _, title, url in self._novel_index()
        ][offset : offset + limit]

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        main = soup.select_one("#main-content") or soup
        # The novel page has no <h1>; its title is the first heading in the content block.
        heading = main.select_one("h1, h2, h3, h4")
        self.novel_title = (
            " ".join(heading.get_text(" ", strip=True).split())
            if heading and heading.get_text(strip=True)
            else self.novel_url.rstrip("/").split("/")[-1].replace("-", " ").title()
        )
        text = " ".join(main.get_text(" ", strip=True).split())

        self.status = (
            NovelStatus.completed
            if "/finished-novels/" in self.novel_url
            else NovelStatus.ongoing
        )
        m = re.search(rf"Author\s*:\s*(.+?)\s+{META_STOP}", text)
        self.novel_author = re.sub(r"\s*\(.*?\)", "", m.group(1)).strip() if m else ""
        m = re.search(
            r"Alternative names?\s*:\s*(.+?)\s+(?:\d+\s+chapters|Original novel|Genre)",
            text,
        )
        if m:
            self.alternative_titles = [
                t.strip() for t in m.group(1).split(",") if t.strip()
            ]
        self.translators = ["DarNan Translations"]
        m = re.search(r"Genre\s*:\s*(.+?)\s+Description", text)
        genre = m.group(1).strip() if m else ""
        seen: list[Any] = []
        for g in GENRE_RE.findall(genre):
            g = next(x for x in GENRES if x.lower() == g.lower())
            if g not in seen:
                seen.append(g)
        self.novel_tags = seen
        self.is_adult = bool(re.search(r"\b(Adult|Smut)\b", genre))
        m = re.search(r"Description \(NU\)\s*(.+)$", text)
        synopsis = m.group(1) if m else ""
        # Drop the chapter index and the translation-links block that follow the blurb.
        synopsis = re.split(
            r"\s+Chapter 1\s+[-–]\s|\s+Translation into other languages|Even chapters are available",
            synopsis,
        )[0]
        self.novel_synopsis = synopsis.strip()
        img = main.select_one("img[src]")
        self.novel_cover = str(img["src"] if img else None or "")

        # Prefixes used by this novel's chapter slugs, taken from its own page links.
        prefixes: Counter[str] = Counter()
        for a in main.select("a[href]"):
            last = str(a["href"]).rstrip("/").split("/")[-1]
            m = CHAPTER_RE.match(last)
            if m:
                prefixes[m.group("prefix")] += 1
        if not prefixes:
            self.chapters, self.volumes = [], [Volume(id=1)]
            return
        top = prefixes.most_common(1)[0][1]
        wanted = {p for p, n in prefixes.items() if n >= 2 or n == top}

        found = self._sitemap_chapters(wanted)
        self.chapters = [
            Chapter(id=i, url=found[n], title="", volume=1)
            for i, n in enumerate(sorted(found), 1)
        ]
        self.volumes = [Volume(id=1)]
        stated = re.search(r"(\d+)\s+chapters", text)
        if stated and int(stated.group(1)) != len(self.chapters):
            logger.info(
                "%s: page states %s chapters, sitemap lists %d (extras and unpublished chapters are not in the page count)",
                self.novel_title,
                stated.group(1),
                len(self.chapters),
            )

    def _sitemap_chapters(self, wanted: Any) -> dict[int, str]:
        """Map chapter number -> URL from sitemap.xml, one URL per number.

        A number can appear under two URLs. A URL nested under another novel's chapter is a mislink: it serves
        that other chapter's body, so the URL nested under the novel's own previous chapter wins.
        """
        sitemap = self.get_response(HOME + "sitemap.xml").text
        cands: dict[int, list[Any]] = defaultdict(list)
        for order, loc in enumerate(re.findall(r"<loc>([^<]+)</loc>", sitemap)):
            segs = [s for s in urlparse(loc).path.split("/") if s]
            m = CHAPTER_RE.match(segs[-1]) if segs else None
            if not m:
                continue
            prefix = m.group("prefix")
            if prefix in wanted:
                kind = 0
            elif any(
                difflib.SequenceMatcher(None, prefix, w).ratio() >= FUZZY_PREFIX
                for w in wanted
            ):
                kind = 1
                logger.info("Typo'd chapter slug accepted: %s", loc)
            else:
                continue
            parent = CHAPTER_RE.match(segs[-2]) if len(segs) > 1 else None
            mislinked = len(segs) > 1 and not (
                parent and parent.group("prefix") in wanted
            )
            cands[int(m.group("num"))].append(((kind, mislinked, order), loc))
        return {n: min(items)[1] for n, items in cands.items()}

    def download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        main = soup.select_one("#main-content")
        if main is None:
            raise LNException(f"No #main-content on chapter page: {chapter.url}")
        paras = [
            p
            for p in main.find_all("p")
            if p.get_text(strip=True)
            and not BOILERPLATE_RE.match(p.get_text(" ", strip=True))
        ]
        if paras and re.match(r"Translator\s*:", paras[-1].get_text(" ", strip=True)):
            paras = paras[:-1]  # translator credit line at the end
        return "".join(str(p) for p in paras)
