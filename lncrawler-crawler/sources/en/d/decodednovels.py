"""decodednovels.ca (Decoded Novels) — human English translations of Korean web novels.

WordPress site. Each novel has a metadata page under ``/novels/<slug>/``
(alternative title, author, genre, status, summary, cover). The chapters are
posts in one WordPress category per novel, read through ``/wp-json/wp/v2``.
The category slug does not always match the novel page slug, so the category
is found from a few chapter posts linked on the novel page. The category name
is the novel title (it can differ from the page heading).

A post whose text starts with a lock notice (a short body) is skipped and
counted; no such post was seen on the sampled novels.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus

from bs4 import BeautifulSoup, Tag

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_NOVEL_URL_RE = re.compile(r"^https://decodednovels\.ca/novels/([^/]+)/?$")
_POST_LINK_RE = re.compile(r"decodednovels\.ca/\d{4}/\d{2}/\d{2}/([^/]+)/?")
_LABEL_RE = re.compile(
    r"^(Alternative Titles?|Author|Genre|Status|Summary)\s*:?\s*(.*)$"
)
# A lock notice opens the (short) body of a locked post. Anchored at the start,
# so ordinary prose such as "...was locked in her room" does not match.
_LOCK_RE = re.compile(r"^\W*(locked|patreon|members? only|premium)\b", re.IGNORECASE)
_PER_PAGE = 100
_MAX_PAGES = 20  # 2000 posts; the largest novel here has 340
_CATEGORY_LOOKUPS = 3  # chapter slugs tried to find the novel's category
# Story-page furniture that is not text: chapter dropdown, collapsible chapter
# list, separator rule.
_NAV_CSS = "select, hr, .collapsible-container"
_NAV_TEXT_RE = re.compile(
    r"^\W*(previous\b.*\bnext|toc|table of contents)\W*$", re.IGNORECASE
)
_CHAPTER_LIST_RE = re.compile(
    r"^\W*chapter lists?\b", re.IGNORECASE
)  # label of the chapter-list block


def _original_image(url: str) -> str:
    """Jetpack's CDN serves resized copies (i0.wp.com/<site>/...?resize=480,648); the original is on the site."""
    m = re.match(r"^https?://i\d*\.wp\.com/(.+?)(\?.*)?$", url)
    return f"https://{m.group(1)}" if m else url


class DecodedNovelsCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://decodednovels.ca/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._bodies: dict[
            int, str
        ] = {}  # rendered post content kept from the novel listing

    # -- catalog ------------------------------------------------------- #

    def _listing(self) -> list[SearchResult]:
        soup = self.get_soup(f"{self.home_url}novels/")
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = self.absolute_url(a["href"]).split("#")[0]
            m = _NOVEL_URL_RE.match(href)
            if not m or href in seen:
                continue
            seen.add(href)
            # The listing wraps each title in decorative brackets (◖ ◗): not part of the title.
            title = re.sub(
                r"^[\s◖◗]+|[\s◖◗]+$", "", unescape(a.get_text(" ", strip=True))
            )
            if not title:
                title = m.group(1).replace("-", " ").title()
            results.append(SearchResult(title=title, url=href, info=""))
        return results

    def _listing_title(self, url: str) -> str:
        for r in self._listing():
            if r.url.rstrip("/") == url.rstrip("/"):
                return r.title
        return ""

    def search_novel(self, query: str) -> list[SearchResult]:
        # The site has no novel search; filter the (small) novel listing by title.
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        return [r for r in self._listing() if all(w in r.title.lower() for w in words)][
            :50
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return self._listing()[offset : offset + limit]

    # -- helpers ------------------------------------------------------- #

    def _get_json_list(self, path: str) -> list[Any]:
        return cast(list[Any], self.get_json(f"{self.home_url}wp-json/wp/v2/{path}"))

    def _category_id_from_page(self, content: Tag) -> int | None:
        # Only links inside the novel's own content: the page chrome links to other novels.
        slugs: list[str] = []
        for a in content.select("a[href]"):
            m = _POST_LINK_RE.search(str(a["href"]))
            if m and m.group(1) not in slugs:
                slugs.append(m.group(1))
                if len(slugs) == _CATEGORY_LOOKUPS:
                    break
        found: list[list[int]] = []
        for slug in slugs:
            posts = self._get_json_list(
                f"posts?slug={quote_plus(slug)}&_fields=categories"
            )
            if posts and posts[0].get("categories"):
                found.append([int(c) for c in posts[0]["categories"]])
        if not found:
            return None
        # A post can sit in several categories (a site-wide one too): the novel's
        # category is the one that every sampled chapter shares.
        shared = set(found[0]).intersection(*found[1:])
        for c in found[0]:
            if c in shared:
                return c
        return None

    def _fetch_posts(self, category_id: int) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        page = 1
        while page <= _MAX_PAGES:
            try:
                resp = self.get_response(
                    f"{self.home_url}wp-json/wp/v2/posts"
                    f"?categories={category_id}&per_page={_PER_PAGE}&page={page}"
                    "&orderby=date&order=asc&_fields=id,link,title,content"
                )
            except Exception as e:
                # WordPress answers a page past the end with HTTP 400: that is the end of the list.
                if page > 1 and str(e).startswith("HTTP Error 400"):
                    break
                raise
            batch = resp.json()
            # An out-of-range page can also come back as an error object, not a list.
            if not isinstance(batch, list) or not batch:
                break
            posts.extend(batch)
            total_pages = resp.headers.get("X-WP-TotalPages")
            if total_pages is not None and page >= int(total_pages):
                break
            if len(batch) < _PER_PAGE:
                break
            page += 1
        return posts

    @staticmethod
    def _labels(lines: list[str]) -> dict[str, Any]:
        """Map 'Label: value' lines (and 'Label:' followed by value) to values."""
        out: dict[str, Any] = {}
        for i, line in enumerate(lines):
            m = _LABEL_RE.match(line)
            if not m or m.group(1) in out:
                continue
            value = m.group(2).strip().lstrip(":").strip()
            if not value and i + 1 < len(lines):
                value = lines[i + 1].lstrip(":").strip()
            if m.group(1) == "Summary":
                # The summary runs until the chapter list that follows it.
                body = [m.group(2)] if m.group(2) else []
                for l in lines[i + 1 :]:
                    s = l.strip()
                    if s.upper().startswith("CHAPTER LIST") or re.fullmatch(
                        r"[^.!?]{1,80}Chapter \d+", s
                    ):
                        break
                    body.append(l)
                out["Summary"] = "\n".join(x for x in body if x.strip()).strip()
                continue
            out[m.group(1)] = value
        return out

    # -- novel --------------------------------------------------------- #

    def read_novel_info(self) -> None:
        soup = self.get_soup(self.novel_url)
        content = soup.select_one(".entry-content") or soup.body
        assert content is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        lines = [
            l.strip()
            for l in content.get_text("\n", strip=True).split("\n")
            if l.strip()
        ]
        info = self._labels(lines)

        category_id = self._category_id_from_page(content)
        if category_id is None:
            raise LNException(f"No chapter category found for {self.novel_url}")
        # The title is the one browse shows (listing entry). The category name is the
        # fallback only: it can be just one part of a bilingual title.
        self.novel_title = self._listing_title(self.novel_url)
        if not self.novel_title:
            cats = self._get_json_list(f"categories?include={category_id}&_fields=name")
            self.novel_title = unescape(cats[0]["name"]).strip() if cats else ""

        img = content.find("img", src=True)
        if img:
            self.novel_cover = _original_image(self.absolute_url(img["src"]))

        alt = info.get("Alternative Titles") or info.get("Alternative Title")
        if alt:
            # Several titles are separated by " / " or ", " on the page.
            self.alternative_titles = [
                t.strip() for t in re.split(r"\s+/\s+|,\s+", alt) if t.strip()
            ]
        if info.get("Author"):
            self.novel_author = info["Author"]
        if info.get("Genre"):
            self.novel_tags = [g.strip() for g in info["Genre"].split(",") if g.strip()]
        if info.get("Summary"):
            self.novel_synopsis = info["Summary"]

        status = info.get("Status", "").lower()
        if "complete" in status:
            self.status = NovelStatus.completed
        elif "ongoing" in status:
            self.status = NovelStatus.ongoing
        elif "hiatus" in status:
            self.status = NovelStatus.hiatus

        skipped = 0
        seen = set()
        for post in self._fetch_posts(category_id):
            if post["link"] in seen:
                continue
            seen.add(post["link"])
            rendered = post["content"]["rendered"] or ""
            body_text = BeautifulSoup(rendered, "lxml").get_text(" ", strip=True)
            if len(body_text) < 200 and _LOCK_RE.match(body_text):
                skipped += 1
                continue

            self._bodies[post["id"]] = rendered
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=post["link"],
                    title=unescape(post["title"]["rendered"]).strip(),
                    post_id=post["id"],
                )
            )

        if skipped:
            logger.info("Skipped %d locked chapter(s) of %s", skipped, self.novel_title)
        if not self.chapters:
            logger.warning("No readable chapters found for %s", self.novel_url)

    def download_chapter_body(self, chapter: Chapter) -> str:
        rendered = self._bodies.pop(cast(int, chapter.post_id), None)
        if rendered is None:
            post = self.get_json(
                f"{self.home_url}wp-json/wp/v2/posts/{chapter.post_id}?_fields=content"
            )
            rendered = post["content"]["rendered"] or ""
        soup = self.make_soup(rendered)
        root = soup.body or soup

        # Chapter dropdown, collapsible chapter list and separator rule.
        for el in root.select(_NAV_CSS):
            el.decompose()
        # Previous / table of contents / next bar, and the "Chapter Lists" block of
        # post links (a plain div with a TOC button): short, and mostly link text.
        for el in root.find_all(["div", "p", "nav", "ul"]):
            text = el.get_text(" ", strip=True)
            if not text:
                continue
            # Story text is in <p>; a block with no <p> that opens with the list label is the list.
            if _CHAPTER_LIST_RE.match(text) and el.find("p") is None:
                el.decompose()
                continue
            links = el.find_all("a")
            if not links:
                continue
            link_text = sum(len(a.get_text(" ", strip=True)) for a in links)
            if _NAV_TEXT_RE.match(text) or (
                len(links) >= 2 and link_text / len(text) > 0.8
            ):
                el.decompose()

        return self.cleaner.extract_contents(root)
