"""Story Seedling (storyseedling.com): English human translations of web novels.

Routes (all native HTTP, no browser):

- Novel page ``/series/<id>/`` carries ``x-data="toc('<id>', '<token>')"``; the
  chapter list comes from ``POST /ajax`` with form fields
  ``action=series_toc&post=<token>&id=<id>`` (``title/url/slug/is_locked/...``).
  Locked chapters (Turnstile-gated) are skipped and counted.
- Chapter bodies are character-obfuscated: the letters A-Z/a-z are replaced by
  Kangxi radicals U+2F42..U+2F75 (rendered as Latin glyphs by the site's
  Vagre font). The mapping is fixed: U+2F42..U+2F5B -> A-Z and
  U+2F5C..U+2F75 -> a-z. Inline ``cls…`` spans are placeholders: a span whose
  whole text is a ``cls<token>`` string is dropped, other ``cls…`` spans are
  unwrapped keeping their (radical) text. Paragraphs repeating the
  "This content is owned by Story Seedling..." watermark line are dropped.
  The body itself is ``POST <chapter-url>/content`` with header
  ``X-Nonce: <nonce>`` (from ``x-data="loadChapter('<sitekey>', '<nonce>')"``
  on the chapter page) and JSON body ``{"nonce":""}``. Native HTTP is
  required: once the page's own Alpine component POSTs ``captcha_response``
  the session is captcha-flagged and ``/content`` answers
  ``{"success": false, "message": "Captcha verification required.",
  "captcha": true}`` as HTTP 400 (or, on other days, the same JSON as HTTP
  200). That intermittent answer is retried once (see
  ``download_chapter_body``) and then raises; a real HTTP failure is never
  mistaken for it.
  The chapter page GET also sets a tracking cookie that makes ``/content``
  demand a captcha, so the session cookies are cleared before the POST and
  the POST carries an explicit current-Chrome ``User-Agent`` (both verified
  live; without them most POSTs are rejected with the captcha JSON).
- Search: ``POST /ajax`` with ``action=search&query=…``.
  Browse: ``/browse/`` carries ``x-data="browse('<token>')"``; the listing is
  ``POST /ajax`` with ``action=fetch_browse&post=<token>&curpage=<n>``
  (12 posts per page).

Metadata: ``og:title``, "Written by …" author link, ``og:image`` cover
(skipped when it is the ``nopng.png`` placeholder), the synopsis paragraphs
under the expandable ``x-data="{ expanded: false }"`` block (``og:description``
is truncated), genre/tag links under ``/browse/?includeGenres[]=/includeTags[]=``.
``is_adult`` is set per novel from an "Adult" genre or a ``+18`` tag.
Volumes come from TOC slugs of the form ``v<N>/<chapter>`` when present.
Translator credits appear inside chapter bodies, not on the novel page; a
"Translated by …" line on the novel page itself is taken into
``self.translators`` when it names a real person/group.

Verified live against series 12376 (7 free/0 locked), 229534 (302 entries,
84 locked, 218 free) and 108387 (25 free/0 locked): bodies decode to clean
English prose with no radical codepoints, no ``cls…`` spans and no watermark.
"""

import json
import logging
import random
import re
import time
from collections.abc import MutableMapping
from typing import Any, ClassVar, cast

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

_SITE = "https://storyseedling.com"
_AJAX = f"{_SITE}/ajax"
_TOC_RE = re.compile(r"toc\('(\d+)',\s*'([^']+)'\)")
_BROWSE_TOKEN_RE = re.compile(r"browse\('([^']+)'\)")
_NONCE_RE = re.compile(r"loadChapter\('[^']*',\s*'([^']+)'\)")
_SERIES_RE = re.compile(r"/series/(\d+)")
_VOL_SLUG_RE = re.compile(r"^v(\d+)/")
_CLS_TOKEN_RE = re.compile(r"cls[A-Za-z0-9]{8,}")
_GLYPH_RESIDUE = re.compile("[\u2e80-\u2fff\ue000-\uf8ff\ufffd]")
# The captcha branch is served either as HTTP 200 or HTTP 400, always with
# a JSON body carrying `"captcha": true`.
_CAPTCHA_JSON_RE = re.compile(r'"captcha"\s*:\s*true', re.IGNORECASE)
_TRANSLATOR_RE = re.compile(r"Translated by\s+([^\n•·|]{2,60})")
_WATERMARK = "This content is owned by Story Seedling"
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_ADULT_GENRES = {"adult"}
_ADULT_TAGS = {"+18", "18+"}
# Kangxi radicals -> Latin letters (see module docstring).
_RADICAL_TABLE: dict[int, str] = {
    **{cp: chr(cp - 0x2F42 + 65) for cp in range(0x2F42, 0x2F5C)},
    **{cp: chr(cp - 0x2F5C + 97) for cp in range(0x2F5C, 0x2F76)},
}
_MAX_BROWSE_PAGES = 200
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/140.0.0.0 Safari/537.36"
)


class _CaptchaChallenge(LNException):
    """The /content POST answered a captcha challenge; one retry is allowed."""


def _meta_content(soup: Tag, prop: str) -> str:
    tag = soup.find("meta", attrs={"property": prop})
    return str(tag.get("content") or "").strip() if tag else ""


def _cover(url: str) -> str | None:
    url = (url or "").strip()
    if not url or "nopng" in url:
        return None
    return url


class StorySeedlingCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://storyseedling.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._browse_token: str | None = None

    # -- /ajax endpoint -------------------------------------------------- #

    def _ajax(self, form: dict[str, Any]) -> Any:
        response = self.post_response(
            _AJAX,
            data=form,
            headers={
                "Origin": _SITE,
                "Referer": f"{_SITE}/",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        return response.json()

    @staticmethod
    def _rows(payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict) or not payload.get("success"):
            raise LNException(f"Story Seedling /ajax failed: {str(payload)[:200]}")
        data = payload.get("data")
        return (
            [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
        )

    def _token(self) -> str:
        if self._browse_token is None:
            text = self.get_response(f"{_SITE}/browse/").text
            m = _BROWSE_TOKEN_RE.search(text)
            if not m:
                raise LNException("Story Seedling browse token not found")
            self._browse_token = m.group(1)
        return self._browse_token

    @staticmethod
    def _result(
        title: str, url: str, thumb: str | None, info: str | None
    ) -> SearchResult:
        return SearchResult(
            title=(title or "").strip(),
            url=url.strip(),
            info=info,
            cover=_cover(thumb or ""),
        )

    # -- search / browse ------------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        rows = self._rows(self._ajax({"action": "search", "query": query}))
        return [
            self._result(
                str(r.get("title") or ""), str(r.get("url") or ""), r.get("thumb"), None
            )
            for r in rows[:50]
            if r.get("url")
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        page = 1
        while len(results) < offset + limit and page <= _MAX_BROWSE_PAGES:
            payload = self._ajax(
                {
                    "action": "fetch_browse",
                    "post": self._token(),
                    "curpage": page,
                }
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            posts = data.get("posts") if isinstance(data, dict) else None
            if not isinstance(posts, list) or not posts:
                break
            for post in posts:
                if not isinstance(post, dict) or not post.get("permalink"):
                    continue
                status = (post.get("status") or {}).get("name")
                stats = post.get("stats") or {}
                bits = [str(status)] if status else []
                if stats.get("chapters"):
                    bits.append(f"{stats['chapters']} chapters")
                results.append(
                    self._result(
                        str(post.get("title") or ""),
                        str(post["permalink"]),
                        post.get("thumbnail"),
                        " · ".join(bits) or None,
                    )
                )
            pages = data.get("pages") if isinstance(data, dict) else None
            if not isinstance(pages, int) or page >= pages:
                break
            page += 1
        return results[offset : offset + limit]

    # -- novel ----------------------------------------------------------- #

    def read_novel_info(self) -> None:
        response = self.get_response(self.novel_url)
        soup = cast(Tag, self.make_soup(response))
        toc = _TOC_RE.search(response.text)
        if not toc:
            raise LNException(f"No TOC token on {self.novel_url}")
        series_id, post_token = toc.group(1), toc.group(2)

        h1 = soup.find("h1")
        self.novel_title = (
            h1.get_text(" ", strip=True) if h1 else _meta_content(soup, "og:title")
        )
        self.novel_cover = _cover(_meta_content(soup, "og:image"))

        author = ""
        for span in soup.find_all("span"):
            if span.get_text(strip=True) == "Written by":
                link = span.find_next("a")
                if link:
                    author = link.get_text(" ", strip=True)
                break
        self.novel_author = author

        for span in soup.find_all("span"):
            status = _STATUS.get(span.get_text(strip=True).lower())
            if status is not None:
                self.status = status
                break

        synopsis_box = soup.select_one('div[x-data*="expanded"]')
        if synopsis_box is not None:
            self.novel_synopsis = "\n\n".join(
                p.get_text(" ", strip=True)
                for p in synopsis_box.find_all("p")
                if p.get_text(" ", strip=True)
            )
        else:
            desc = _meta_content(soup, "og:description")
            self.novel_synopsis = desc[:-3].strip() if desc.endswith("...") else desc

        genres: list[str] = []
        for a in soup.select("a[href*='includeGenres']"):
            name = a.get_text(" ", strip=True)
            if name and name not in genres:
                genres.append(name)
        tags: list[str] = []
        for a in soup.select("a[href*='includeTags']"):
            name = a.get_text(" ", strip=True).lstrip("#").strip()
            if name and name not in tags:
                tags.append(name)
        self.genres = genres
        self.tags = tags
        self.is_adult = any(g.lower() in _ADULT_GENRES for g in genres) or any(
            t.lower() in _ADULT_TAGS for t in tags
        )

        m = _TRANSLATOR_RE.search(soup.get_text(" ", strip=True))
        if m:
            name = re.split(r"\s+(?:Edited|Proofread|Written) by\b", m.group(1))[
                0
            ].strip(" .·|")
            if name and "story seedling" not in name.lower() and len(name) <= 40:
                self.translators = [name]

        rows = self._rows(
            self._ajax({"action": "series_toc", "post": post_token, "id": series_id})
        )
        locked = 0
        seen: set[str] = set()
        volume_ids: set[int] = set()
        pending: list[tuple[str, str, int | None]] = []
        for row in rows:
            if row.get("is_locked"):
                locked += 1
                continue
            url = str(row.get("url") or "").strip().replace(" ", "%20")
            if not url or url in seen:
                continue
            seen.add(url)
            vm = _VOL_SLUG_RE.match(str(row.get("slug") or ""))
            volume_id = int(vm.group(1)) if vm else None
            if volume_id is not None:
                volume_ids.add(volume_id)
            pending.append((url, str(row.get("title") or "").strip(), volume_id))
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", self.novel_url, locked)
        if volume_ids:
            self.volumes = [Volume(id=v) for v in sorted(volume_ids)]
        for url, title, volume_id in pending:
            if volume_id is None and volume_ids:
                volume_id = min(volume_ids)
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=title,
                    volume=volume_id,
                )
            )

    # -- chapter body ---------------------------------------------------- #

    def _fetch_body(self, chapter: Chapter) -> str:
        """GET chapter page -> nonce -> clear cookies -> POST ``/content``.

        Returns the raw (still radical-obfuscated) HTML. Raises
        ``_CaptchaChallenge`` on the captcha branch only; transport errors
        from the POST propagate unchanged.
        """
        # Native HTTP only: a browser-loaded page POSTs captcha_response from
        # its own Alpine component and the session is then captcha-flagged.
        page = self.get_response(chapter.url)
        m = _NONCE_RE.search(page.text)
        if not m:
            raise LNException(f"No loadChapter nonce on {chapter.url}")
        # The page GET's tracking cookie makes /content demand a captcha;
        # POST cookie-less, with the header set the site's own XHR sends.
        try:
            self.scraper.cookies.clear()
        except Exception as exc:  # noqa: BLE001 -- clearing is best-effort; the POST decides
            logger.debug("Could not clear cookies before /content POST: %s", exc)
        page_url = f"{(chapter.url or '').rstrip('/')}/"
        try:
            response = self.post_response(
                f"{page_url}content",
                data=cast("MutableMapping[str, Any]", json.dumps({"nonce": ""})),
                headers={
                    "Content-Type": "application/json",
                    "Origin": _SITE,
                    "Referer": page_url,
                    "User-Agent": _USER_AGENT,
                    "X-Nonce": m.group(1),
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
        except Exception as exc:
            # The captcha branch is also served as HTTP 400, so the payload is
            # only reachable from the exception's response. Anything else is a
            # real transport/status failure and must surface as such.
            failed: Any = getattr(exc, "response", None)
            if _CAPTCHA_JSON_RE.search(str(getattr(failed, "text", ""))):
                raise _CaptchaChallenge(
                    f"Story Seedling returned a captcha challenge for {chapter.url}"
                ) from exc
            raise
        text: str = response.text.strip()
        if _CAPTCHA_JSON_RE.search(text):
            raise _CaptchaChallenge(
                f"Story Seedling returned a captcha challenge for {chapter.url}"
            )
        if text.startswith("{"):
            try:
                payload = json.loads(text)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                inner = payload.get("data") or payload.get("html")
                if not isinstance(inner, str):
                    raise LNException(
                        f"Unexpected /content JSON for {chapter.url}: {text[:200]}"
                    )
                text = inner
        return text

    def download_chapter_body(self, chapter: Chapter) -> str:
        """Fetch and decode one chapter body.

        The captcha answer is intermittent and rate-shaped (measured: a burst
        of POSTs gets it every time, a lone POST a few minutes later usually
        passes). Nothing is being solved — the cookie jar is cleared before the
        POST — so one bounded retry after a short pause is made. A second
        failure is reported: a rate window does not clear in 1-2.5 s, so the
        chapter is left to a later pass instead of hammering the endpoint.
        """
        try:
            text = self._fetch_body(chapter)
        except _CaptchaChallenge:
            time.sleep(random.uniform(1.0, 2.5))  # noqa: S311 -- sleep jitter only, not security-sensitive
            try:
                text = self._fetch_body(chapter)
            except _CaptchaChallenge as exc:
                raise LNException(
                    f"Story Seedling kept answering a captcha challenge "
                    f"for {chapter.url}"
                ) from exc

        soup = cast(Tag, self.make_soup(text))
        body = soup.body or soup
        for span in list(body.find_all("span")):
            classes_attr = span.get("class")
            classes: list[str] = (
                classes_attr.split()
                if isinstance(classes_attr, str)
                else [str(c) for c in classes_attr or []]
            )
            if not any(c.startswith("cls") for c in classes):
                continue
            if _CLS_TOKEN_RE.fullmatch(span.get_text(strip=True)):
                span.decompose()  # placeholder marker, carries no prose
            else:
                span.unwrap()  # wrapper only: keep the (radical) text
        for node in list(body.strings):
            original = str(node)
            decoded = _CLS_TOKEN_RE.sub("", original.translate(_RADICAL_TABLE))
            if decoded != original:
                cast(NavigableString, node).replace_with(decoded)
        for p in list(body.find_all("p")):
            if _WATERMARK in p.get_text():
                p.decompose()
        for hr in body.find_all("hr"):
            hr.decompose()
        decoded = self.cleaner.extract_contents(body)
        if _GLYPH_RESIDUE.search(decoded):
            raise LNException(f"Chapter body still obfuscated: {chapter.url}")
        if not decoded.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return decoded
