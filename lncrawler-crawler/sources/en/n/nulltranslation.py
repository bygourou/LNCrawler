"""NullTranslation (nulltranslation.com) — English translations of Chinese web novels.

The catalogue comes from the site's JSON API (``/api/book/search``), the
chapter list and novel metadata from the App Router flight (RSC) payload of
the book page, and the bodies are sealed ciphertext in the flight payload of
each chapter page.

Cipher scheme (from the chapter page JS chunk
``app/book/[bookId]/chapter/[chapterId]/page-*.js``, verified live): the
``chapterContent`` value is a base64 blob; ``raw = atob(chapterContent)``,
``iv = raw[:12]``, ``ciphertext = raw[12:]`` (ciphertext || 16-byte GCM tag,
no AAD, no gzip), AES-GCM decrypt, then UTF-8 decode.
The 32-byte AES key is served to anyone by ``GET /api/chapter/key``
(``{"key": "<base64>"}``, HTTP 200 with no session/cookies — re-verified
2026-12-13), decoded with ``atob`` in the browser and ``base64.b64decode``
here. Decryption uses the shared ``lncrawl.utils.aesgcm.gcm_decrypt``.

Containers: ``chapterContent`` is not inline — the RSC payload wires it as
``{"chapterContent":"$1f",...}`` pointing at a flight row
``1f:A<hexlen-of-raw-bytes>,<base64>`` (the hex length is the *decoded* byte
count, so the base64 length is ``4 * ceil(n / 3)``); this source slices the
blob by that length because the following row id abuts it with no newline.
The decrypted text is plain paragraphs separated by blank lines, headed by a
``Chapter N: ...`` title line, a ``=====`` rule and ``**Translator: ...**`` /
``**Editor: ...**`` credit lines, all of which are dropped here.

Catalogue: ``GET /api/book/search?page=N&search=<q>`` returns
``content[]`` (``id``, ``title``, ``author``, ``coverUrl``, ``description``,
``genres``, ``tags``, ``numChapters``, ``translationStatus`` ...) and
``totalPages``; an empty/absent query returns the whole catalogue
(90 novels over 4 pages of 25 when sampled, in title order; no ordering
parameter is honoured). The book page RSC carries every chapter in one
``chaptersIn`` array (``id``, ``title``, ``chapterNumber``, ``volume`` …)
plus a ``book`` object with title/author/status, the cover image, genre
links, a ``tags`` array and the description — no TOC pagination.

Locked chapters: sampled chapters (Adolescence ch1/25/50/70, Glass
Butterfly ch1/last, A Fortunate Delusion ch1/817) all decrypt as a guest.
The chapter payload carries an ``isPremium`` flag; a chapter with
``"isPremium":true`` is treated as locked — skipped at download time by
raising ``LockedChapter``, never stored. A missing ``chapterContent``
raises ``LNException`` instead, so a format change does not silently
drop chapters as "paywalled". ``/api/chapter/unlocked/...`` (401 without a session) is the
subscription API and is not needed. ``translationStatus`` is only
``COMPLETED`` (88) / ``ONGOING`` (2) in the sampled catalogue. One
catalogue title (Atlas of Heaven and Earth) is copyrighted: its book page
is a takedown notice with no metadata or chapters, so ``read_novel_info``
raises for it. The book page is authoritative for the chapter list —
Game of Thrones, for instance, lists 810 chapters there while the
catalogue API claims 1062 (33 client pages of 25 in the browser).

Volumes: every chapter object carries ``"volume":0`` (checked on 9 novels,
70–2146 chapters each), so chapters form one flat list/Volume 1.

Adult: ``is_adult`` is set per novel from its own genres/tags
(Adult/Mature/Smut; ``Mature Protagonist`` is a trope tag, not counted).
Sampled: 17 of 90 novels carry an Adult or Mature genre. Human translation:
chapters credit ``NullTranslationGroup`` as translator and editor; no MTL
label was found.
"""

import base64
import binascii
import html
import json
import logging
import re
from typing import Any, ClassVar
from urllib.parse import unquote_plus, urlencode, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.aesgcm import gcm_decrypt
from lncrawl.utils.nextjs import rsc_objects, rsc_payload, rsc_value

logger = logging.getLogger(__name__)

_BOOK_RE = re.compile(r"/book/([^/?#]+)")
_CHAPTER_RE = re.compile(r"/chapter/([^/?#]+)")
_CONTENT_REF_RE = re.compile(r'"chapterContent":"\$([0-9a-f]+)"')
_CONTENT_INLINE_RE = re.compile(r'"chapterContent":"([A-Za-z0-9+/=]{40,})"')
_PREMIUM_RE = re.compile(r'"isPremium"\s*:\s*true')
_GENRE_LINK_RE = re.compile(r"/all\?genre=([^\"&]+)")
_CREDIT_RE = re.compile(r"^\*\*?(?:Translator|Editor)\s*:", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"^(?:={3,}|-{3,}|_{3,}|\*{3,})$")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_LEADING_LABEL_RE = re.compile(
    r"^(?:summary|synopsis|copywriting|copywriter|introduction"
    r"|one-sentence synopsis|one-sentence summary)\s*:\s*",
    re.IGNORECASE,
)
_PAGE_SIZE = 25
_MAX_RESULTS = 50
_GROUP = "NullTranslationGroup"
_STATUS = {
    "COMPLETED": NovelStatus.completed,
    "ONGOING": NovelStatus.ongoing,
    "HIATUS": NovelStatus.hiatus,
}
_STATUS_LABEL = {"COMPLETED": "Completed", "ONGOING": "Ongoing", "HIATUS": "Hiatus"}
_ADULT_TAGS = {"adult", "mature", "smut"}


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip() and item.strip() not in out:
            out.append(item.strip())
    return out


def _status(value: Any) -> NovelStatus:
    return _STATUS.get(str(value or "").strip().upper(), NovelStatus.unknown)


def _blurb(value: Any) -> str:
    """The site description with its leading ``Summary:``-style label removed."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    text = _LEADING_LABEL_RE.sub("", text, count=1).lstrip()
    return text.strip()


def _body_html(text: str) -> str:
    """Decrypted plain text -> ``<p>`` paragraphs, header/credits dropped."""
    lines = text.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    # Leading "Chapter N: <title>" line followed by a "=====" rule.
    if (
        index + 1 < len(lines)
        and lines[index].strip().lower().startswith("chapter")
        and re.fullmatch(r"={3,}", lines[index + 1].strip())
    ):
        index += 2

    paras: list[str] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            joined = " ".join(current).strip()
            if joined:
                escaped = html.escape(joined, quote=False)
                paras.append(
                    "<p>" + _BOLD_RE.sub(r"<strong>\1</strong>", escaped) + "</p>"
                )
            current.clear()

    for line in lines[index:]:
        stripped = line.strip()
        if not stripped or _SEPARATOR_RE.fullmatch(stripped):
            flush()
            continue
        if _CREDIT_RE.match(stripped):
            flush()
            continue
        current.append(stripped)
    flush()
    return "".join(paras)


class NullTranslationCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://nulltranslation.com/"]
    language = "en"
    _key_cache: bytes | None = None

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._key_cache: bytes | None = None

    # -- catalogue API ------------------------------------------------- #

    def _catalogue_page(
        self, page: int, query: str
    ) -> tuple[list[dict[str, Any]], int]:
        url = f"{self.home_url}api/book/search?" + urlencode(
            {"page": page, "search": query}
        )
        data = self.get_json(url)
        if not isinstance(data, dict):
            return [], 0
        content = data.get("content")
        items = (
            [item for item in content if isinstance(item, dict)]
            if isinstance(content, list)
            else []
        )
        total = data.get("totalPages")
        return items, total if isinstance(total, int) and total > 0 else 0

    def _search_result(self, record: dict[str, Any]) -> SearchResult | None:
        book_id = record.get("id")
        title = record.get("title")
        if not isinstance(book_id, str) or not book_id:
            return None
        if not isinstance(title, str) or not title.strip():
            return None
        info_parts: list[str] = []
        num_chapters = record.get("numChapters")
        if isinstance(num_chapters, int) and num_chapters > 0:
            info_parts.append(f"{num_chapters} chapters")
        status_raw = str(record.get("translationStatus") or "").strip().upper()
        if status_raw:
            info_parts.append(_STATUS_LABEL.get(status_raw, status_raw.title()))
        cover = record.get("coverUrl")
        return SearchResult(
            title=title.strip(),
            url=f"{self.home_url}book/{book_id}",
            info=" | ".join(info_parts) or None,
            cover=self.absolute_url(cover if isinstance(cover, str) else None) or None,
        )

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        results: list[SearchResult] = []
        page = 0
        while len(results) < _MAX_RESULTS:
            content, total_pages = self._catalogue_page(page, query)
            if not content:
                break
            for record in content:
                result = self._search_result(record)
                if result is not None:
                    results.append(result)
                    if len(results) >= _MAX_RESULTS:
                        break
            page += 1
            if total_pages and page >= total_pages:
                break
        return results[:_MAX_RESULTS]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        offset = max(0, offset)
        page = offset // _PAGE_SIZE
        skip = offset % _PAGE_SIZE
        results: list[SearchResult] = []
        while len(results) < limit:
            content, total_pages = self._catalogue_page(page, "")
            if not content:
                break
            for record in content:
                if skip > 0:
                    skip -= 1
                    continue
                result = self._search_result(record)
                if result is not None:
                    results.append(result)
                    if len(results) >= limit:
                        break
            page += 1
            if total_pages and page >= total_pages:
                break
        return results[:limit]

    # -- novel info ---------------------------------------------------- #

    def read_novel_info(self) -> None:
        match = _BOOK_RE.search(urlparse(self.novel_url or "").path)
        if not match:
            raise LNException(f"Cannot find book id in {self.novel_url!r}")
        book_id = match.group(1)
        page_html = str(self.get_response(self.novel_url).text)
        if "unable to provide access to this book" in page_html:
            raise LNException(
                f"Book is copyrighted/unavailable on NullTranslation: {self.novel_url}"
            )
        payload = rsc_payload(page_html)

        book: dict[str, Any] | None = None
        wrapped = rsc_value(payload, '"book":{')
        if isinstance(wrapped, dict):
            book = wrapped
        if book is None:
            candidates = rsc_objects(
                payload, re.compile(r'\{"id":"' + re.escape(book_id) + r'"')
            )
            book = next((c for c in candidates if "numChapters" in c), None)
        if book is None:
            raise LNException(f"Novel not found: {self.novel_url}")

        title = book.get("title")
        self.novel_title = title.strip() if isinstance(title, str) else ""
        author = book.get("author")
        self.novel_author = author.strip() if isinstance(author, str) else ""

        self.novel_cover = None
        if self.novel_title:
            alt = json.dumps(self.novel_title, ensure_ascii=False)[1:-1]
            cover_match = re.search(
                r'"src":"(https://[^"]+)","alt":"' + re.escape(alt) + r'"', payload
            )
            if cover_match:
                self.novel_cover = cover_match.group(1)
        self.genres = _str_list(
            [unquote_plus(g) for g in _GENRE_LINK_RE.findall(payload)]
        )
        self.tags = _str_list(rsc_value(payload, '"tags":['))
        self.novel_synopsis = ""
        for obj in rsc_objects(payload, re.compile(r'\{"description":"')):
            description = obj.get("description")
            if (
                isinstance(description, str)
                and description
                and not description.startswith("$")
            ):
                self.novel_synopsis = _blurb(description)
                break
        self.is_adult = any(
            tag.lower() in _ADULT_TAGS for tag in self.genres + self.tags
        )
        self.status = _status(book.get("translationStatus"))
        self.translators = [_GROUP]
        self.editors = [_GROUP]

        chapter_objs = rsc_objects(
            payload,
            re.compile(
                r'\{"id":"[A-Za-z0-9_-]+","bookId":"' + re.escape(book_id) + r'"'
            ),
        )

        def sort_key(item: tuple[int, dict[str, Any]]) -> tuple[int, int, int]:
            order, obj = item
            number = obj.get("chapterNumber")
            return (0, number, order) if isinstance(number, int) else (1, 0, order)

        seen: set[str] = set()
        for _, obj in sorted(enumerate(chapter_objs), key=sort_key):
            chapter_id = obj.get("id")
            if not isinstance(chapter_id, str) or not chapter_id or chapter_id in seen:
                continue
            seen.add(chapter_id)
            chapter_title = obj.get("title")
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=chapter_title.strip()
                    if isinstance(chapter_title, str)
                    else "",
                    url=f"{self.home_url}book/{book_id}/chapter/{chapter_id}",
                    volume=1,
                    chapter_id=chapter_id,
                )
            )
        if self.chapters:
            self.volumes = [Volume(id=1)]
        else:
            raise LNException(f"No chapters found on {self.novel_url}")
        logger.info(
            "%s: %d chapters (flat list; every chapter object has volume 0)",
            self.novel_title,
            len(self.chapters),
        )

    # -- chapter body -------------------------------------------------- #

    def _aes_key(self, *, refresh: bool = False) -> bytes:
        cached: bytes | None = getattr(self, "_key_cache", None)
        if cached is not None and not refresh:
            return cached
        data = self.get_json(f"{self.home_url}api/chapter/key")
        key_b64 = data.get("key") if isinstance(data, dict) else None
        if not isinstance(key_b64, str) or not key_b64:
            raise LNException("No AES key served by /api/chapter/key")
        try:
            key = base64.b64decode(key_b64)
        except (ValueError, binascii.Error) as e:
            raise LNException(f"Cannot decode chapter key: {e}") from e
        if len(key) != 32:
            raise LNException(f"Unexpected chapter key length: {len(key)}")
        self._key_cache = key
        return key

    def _chapter_blob(self, payload: str) -> str | None:
        """The base64 ``chapterContent`` blob: inline, or via its flight row."""
        ref_match = _CONTENT_REF_RE.search(payload)
        if ref_match:
            head = re.search(
                r"(?:^|\n)" + re.escape(ref_match.group(1)) + r":A([0-9a-f]+),",
                payload,
            )
            if not head:
                return None
            # The hex length counts decoded bytes; the base64 text follows it
            # and the next row id abuts it, so slice exactly this many chars.
            b64_len = 4 * ((int(head.group(1), 16) + 2) // 3)
            blob = payload[head.end() : head.end() + b64_len]
            return blob if len(blob) == b64_len else None
        inline = _CONTENT_INLINE_RE.search(payload)
        return inline.group(1) if inline else None

    def download_chapter_body(self, chapter: Chapter) -> str:
        match = _CHAPTER_RE.search(urlparse(chapter.url or "").path)
        chapter_id = match.group(1) if match else str(chapter.chapter_id or "")
        if not chapter_id:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        payload = rsc_payload(
            str(self.get_response(chapter.url).text) if chapter.url else ""
        )
        if _PREMIUM_RE.search(payload):
            logger.info("Chapter %s is premium/locked; skipping", chapter.url)
            raise LockedChapter(f"Chapter is premium/locked: {chapter.url}")
        blob = self._chapter_blob(payload)
        if not blob:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        try:
            raw = base64.b64decode(blob)
        except (ValueError, binascii.Error) as e:
            raise LNException(f"Cannot decode chapter {chapter.url}: {e}") from e
        if len(raw) <= 12 + 16:
            raise LNException(f"Empty chapter body: {chapter.url}")
        try:
            plain = gcm_decrypt(self._aes_key(), raw[:12], raw[12:])
        except ValueError:
            try:
                plain = gcm_decrypt(self._aes_key(refresh=True), raw[:12], raw[12:])
            except ValueError as e:
                raise LNException(f"Cannot decrypt chapter {chapter.url}: {e}") from e
        try:
            text = plain.decode("utf-8")
        except UnicodeDecodeError as e:
            raise LNException(f"Chapter {chapter.url} is not UTF-8: {e}") from e
        body = _body_html(text)
        if not body:
            raise LNException(f"Empty chapter body: {chapter.url}")
        return body
