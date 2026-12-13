"""ZenithTLS (zenithtls.com) — English translations of Korean web novels.

Catalogue and bodies come from the site's own Payload CMS REST API
(``/api/novels``, ``/api/chapters``) and from the Next.js App Router flight
payload of each chapter page. There is no author and no
ongoing/completed status field in the API, so ``novel_author`` stays unset,
the translator goes to ``self.translators`` and the status is
``NovelStatus.unknown``. ``volumeNumber`` was null on every chapter of every
novel sampled (kiss-the-ground, first-snow, three more), so chapters form
one flat list.

Chapter bodies are sealed ciphertext in the flight payload
(``sealedContent {v, s, iv, d}``). The site's JS decrypts them as:
HKDF-SHA256 (IKM ``zenith:chapter-text:...``, salt = b64url(s),
info ``zenith-chapter-v1``, 32 bytes), AES-256-GCM decrypt (tag = last 16
bytes of ``d``, no AAD), then gunzip, giving a Payload Lexical JSON
document. ``d`` may be a ``$<rowid>`` reference into the RSC rows.
The runtime image ships no crypto library: AES-256-GCM and HKDF-SHA256 come
from the shared ``lncrawl.utils.aesgcm`` helper (validated against Node's
crypto and against live chapters: first and last free chapters decrypted
cleanly).

Locked chapters: a chapter doc with ``price > 0`` is paywalled (its payload
decrypts to private-use glyph garbage), so those are skipped in
``read_novel_info`` and counted in the log; a chapter that turns out
locked at download raises ``LockedChapter``, while a missing sealed
payload raises ``LNException`` (a format change must not silently drop
chapters as "paywalled").
Measured live: 108 novels; e.g. the-true-ending-of-a-certain-hero
376 chapters (50 free / 326 locked), first-snow 120 (30 / 90),
kiss-the-ground 270 (60 / 210). Catalog-wide 5484 free / 3500 locked and
72 of 108 novels are at least 80% free.

Adult: ``is_adult`` is set per novel, from its own tags/genres
(``_ADULT_TAGS``). Measured live: only 9 of 108 novels carry the
``R-18`` tag and 25 carry an Adult/Mature/R-18/Smut genre (first-snow
and kiss-the-ground included), so the catalogue is not dominantly
adult; it centres on BL/Yaoi romance.
"""

import html
import json
import logging
import re
import secrets
import zlib
from typing import Any, ClassVar, cast
from urllib.parse import unquote, urlencode, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException, LockedChapter
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.aesgcm import b64url_decode, gcm_decrypt, hkdf_sha256
from lncrawl.utils.nextjs import rsc_payload, rsc_rows, rsc_value

logger = logging.getLogger(__name__)

_IKM = b"zenith:chapter-text:7f3c9a1e5b2d48c6a0e4f9b1d3c7e2a8"
_INFO = b"zenith-chapter-v1"
_SERIES_RE = re.compile(r"/series/([^/?#]+)")
_CHAPTER_RE = re.compile(r"/chapter/([^/?#]+)")
_ID_RE = re.compile(r"[0-9a-f]{24}")
_GLYPH_RE = re.compile(r'"glyph":(?P<value>null|[^,}]+)')
_LOCKED_RE = re.compile(r'"contentLocked":true')
_MAX_CHAPTER_PAGES = 200
_ADULT_TAGS = {"r18", "r-18", "rated 18", "adult", "mature", "smut"}


def _block_text(node: Any) -> str:
    """All text under one Lexical node, leaves concatenated in order."""
    if not isinstance(node, dict):
        return ""
    parts: list[str] = []
    text = node.get("text")
    if isinstance(text, str):
        parts.append(text)
    if node.get("type") == "linebreak":
        parts.append("\n")
    children = node.get("children")
    if isinstance(children, list):
        parts.extend(_block_text(child) for child in children)
    return "".join(parts)


def _lexical_html(data: Any) -> str:
    """One ``<p>`` per top-level Lexical block, empty blocks skipped."""
    root = data.get("root") if isinstance(data, dict) else None
    blocks = root.get("children") if isinstance(root, dict) else None
    if not isinstance(blocks, list):
        return ""
    paras: list[str] = []
    for block in blocks:
        text = _block_text(block).strip()
        if text:
            paras.append(f"<p>{html.escape(text, quote=False)}</p>")
    return "".join(paras)


def _cover_url(doc: dict[str, Any]) -> str | None:
    cover = doc.get("cover")
    if isinstance(cover, dict):
        url = cover.get("url")
        return str(url) if isinstance(url, str) and url else None
    return str(cover) if isinstance(cover, str) and cover.startswith("http") else None


def _names(doc: dict[str, Any], field: str, subfield: str) -> list[str]:
    out: list[str] = []
    items = doc.get(field)
    if not isinstance(items, list):
        return out
    for item in items:
        value = item.get(subfield) if isinstance(item, dict) else item
        if isinstance(value, str) and value.strip():
            out.append(value.strip())
    return out


def _translator(doc: dict[str, Any]) -> str | None:
    translator = doc.get("translator")
    if isinstance(translator, dict):
        username = translator.get("username")
        return str(username) if isinstance(username, str) and username.strip() else None
    return (
        str(translator) if isinstance(translator, str) and translator.strip() else None
    )


class ZenithTLSCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://zenithtls.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # -- API helpers --------------------------------------------------- #

    def _api(self, collection: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.home_url}api/{collection}?{urlencode(params)}"
        data = self.get_json(url)
        return cast(dict[str, Any], data) if isinstance(data, dict) else {}

    def _docs(self, collection: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        docs = self._api(collection, params).get("docs")
        if not isinstance(docs, list):
            return []
        return [d for d in docs if isinstance(d, dict)]

    def _search_result(self, doc: dict[str, Any]) -> SearchResult | None:
        novel_id = doc.get("id")
        title = doc.get("title")
        if not isinstance(novel_id, str) or not novel_id:
            return None
        if not isinstance(title, str) or not title.strip():
            return None
        info_parts: list[str] = []
        latest = doc.get("latestPublishedChapterNumber")
        if isinstance(latest, int) and latest > 0:
            info_parts.append(f"Latest chapter: {latest}")
        rating = doc.get("rating")
        if isinstance(rating, (int, float)) and rating:
            info_parts.append(f"Rating: {rating}")
        return SearchResult(
            title=title.strip(),
            url=f"{self.home_url}series/{novel_id}",
            info=" | ".join(info_parts) or None,
            cover=self.absolute_url(_cover_url(doc)) or None,
        )

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        docs = self._docs(
            "novels",
            {"where[title][like]": query, "limit": 50, "depth": 1},
        )
        results = [r for d in docs if (r := self._search_result(d)) is not None]
        return results[:50]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        if limit <= 0:
            return []
        page_size = min(100, limit)
        page = offset // page_size + 1
        skip = offset % page_size
        items: list[SearchResult] = []
        while len(items) < limit:
            data = self._api(
                "novels",
                {
                    "sort": "-viewsCounter",
                    "limit": page_size,
                    "page": page,
                    "depth": 1,
                },
            )
            docs = data.get("docs")
            if not isinstance(docs, list) or not docs:
                break
            for doc in docs:
                if not isinstance(doc, dict):
                    continue
                if skip > 0:
                    skip -= 1
                    continue
                result = self._search_result(doc)
                if result is not None:
                    items.append(result)
                    if len(items) >= limit:
                        break
            if len(items) >= limit or not data.get("hasNextPage"):
                break
            page += 1
        return items[:limit]

    # -- novel info ---------------------------------------------------- #

    def _novel_doc(self) -> dict[str, Any]:
        match = _SERIES_RE.search(urlparse(self.novel_url or "").path)
        if not match:
            raise LNException(f"Cannot find series id in {self.novel_url!r}")
        segment = unquote(match.group(1)).strip()
        if _ID_RE.fullmatch(segment):
            data = self.get_json(f"{self.home_url}api/novels/{segment}?depth=1")
            if isinstance(data, dict) and data.get("id"):
                return cast(dict[str, Any], data)
            raise LNException(f"No novel {segment} on ZenithTLS")
        docs = self._docs(
            "novels",
            {"where[slug][equals]": segment, "limit": 1, "depth": 1},
        )
        if not docs:
            raise LNException(f"No novel with slug {segment!r} on ZenithTLS")
        return docs[0]

    def read_novel_info(self) -> None:
        doc = self._novel_doc()
        slug = doc.get("slug")
        if not isinstance(slug, str) or not slug.strip():
            raise LNException(f"Novel without slug on ZenithTLS: {self.novel_url!r}")
        slug = slug.strip()

        title = doc.get("title")
        self.novel_title = title.strip() if isinstance(title, str) else ""
        synopsis = doc.get("synopsis")
        self.novel_synopsis = synopsis.strip() if isinstance(synopsis, str) else ""
        self.novel_cover = self.absolute_url(_cover_url(doc)) or None
        self.genres = _names(doc, "genres", "name")
        self.tags = _names(doc, "tags", "tag")
        self.is_adult = any(t.lower() in _ADULT_TAGS for t in self.genres + self.tags)
        translator = _translator(doc)
        self.translators = [translator] if translator else []
        self.status = NovelStatus.unknown

        skipped = 0
        page = 1
        while page <= _MAX_CHAPTER_PAGES:
            data = self._api(
                "chapters",
                {
                    "where[novel.slug][equals]": slug,
                    "limit": 100,
                    "page": page,
                    "depth": 0,
                    "sort": "chapterNumber",
                },
            )
            docs = data.get("docs")
            if not isinstance(docs, list) or not docs:
                break
            for item in docs:
                if not isinstance(item, dict):
                    continue
                if item.get("_status") not in (None, "published"):
                    continue
                price = item.get("price")
                if isinstance(price, (int, float)) and price > 0:
                    skipped += 1
                    continue
                chapter_id = item.get("id")
                if not isinstance(chapter_id, str) or not chapter_id:
                    continue
                chapter_title = item.get("title")
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        title=chapter_title.strip()
                        if isinstance(chapter_title, str)
                        else "",
                        url=f"{self.home_url}chapter/{chapter_id}",
                        volume=1,
                        chapter_id=chapter_id,
                    )
                )
            if not data.get("hasNextPage"):
                break
            page += 1
        if self.chapters:
            self.volumes = [Volume(id=1)]
        else:
            raise LNException(
                f"No chapters found on {self.novel_url} ({skipped} locked skipped)"
            )
        logger.info(
            "%s: %d free chapters, %d locked skipped",
            self.novel_title,
            len(self.chapters),
            skipped,
        )

    # -- chapter body -------------------------------------------------- #

    def _sealed(self, chapter_id: str) -> tuple[dict[str, Any], str] | None:
        """(sealedContent, payload) via the RSC endpoint, HTML as fallback."""
        rsc_url = f"{self.home_url}chapter/{chapter_id}?_rsc={secrets.token_hex(4)}"
        payload = str(self.get_response(rsc_url, headers={"RSC": "1"}).text)
        sealed = rsc_value(payload, '"sealedContent":{')
        if isinstance(sealed, dict):
            return sealed, payload
        html_payload = rsc_payload(
            str(self.get_response(f"{self.home_url}chapter/{chapter_id}").text)
        )
        sealed = rsc_value(html_payload, '"sealedContent":{')
        if isinstance(sealed, dict):
            return sealed, html_payload
        return None

    def download_chapter_body(self, chapter: Chapter) -> str:
        match = _CHAPTER_RE.search(urlparse(chapter.url or "").path)
        chapter_id = unquote(match.group(1)) if match else str(chapter.chapter_id or "")
        if not chapter_id:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        found = self._sealed(chapter_id)
        if found is None:
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        sealed, payload = found
        if _LOCKED_RE.search(payload):
            raise LockedChapter(f"Locked chapter: {chapter.url}")
        glyph = _GLYPH_RE.search(payload)
        if glyph is not None and glyph.group("value") != "null":
            raise LNException(
                f"Glyph-mapped chapter, refusing to store it: {chapter.url}"
            )
        salt = sealed.get("s")
        iv = sealed.get("iv")
        data_ref = sealed.get("d")
        if isinstance(data_ref, str) and data_ref.startswith("$"):
            row = rsc_rows(payload).get(data_ref[1:])
            data_ref = row.decode("utf-8", "replace") if isinstance(row, bytes) else row
        if not (
            isinstance(salt, str)
            and isinstance(iv, str)
            and isinstance(data_ref, str)
            and salt
            and iv
            and data_ref
        ):
            raise LNException(f"Cannot find the sealed payload in {chapter.url}")
        try:
            key = hkdf_sha256(_IKM, b64url_decode(salt), _INFO, 32)
            plain = gcm_decrypt(key, b64url_decode(iv), b64url_decode(data_ref))
            raw = zlib.decompress(plain, 16 + zlib.MAX_WBITS)
            data = json.loads(raw)
        except (ValueError, zlib.error) as e:
            raise LNException(f"Cannot decrypt chapter {chapter.url}: {e}") from e
        body = _lexical_html(data)
        if not body:
            raise LNException(f"Empty chapter body: {chapter.url}")
        return body
