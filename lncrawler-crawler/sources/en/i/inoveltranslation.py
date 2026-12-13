"""Inove Translation (inoveltranslation.com): Next.js front end on a Payload CMS REST API.

- Catalog: /api/novels (paged; depth=1 expands author, tags and cover). Drafts are skipped.
- Chapters: /api/chapters?where[novel][equals]=<id>. Tier-locked chapters (non-null "tier")
  and drafts are skipped and counted. Chapter numbers restart in each volume, so the
  reading order sorts by (volume, chapter).
- Bodies: the REST API omits chapter content. The chapter page's RSC payload carries it as
  a Lexical rich-text tree under "chapter": {"content": {"root": ...}}.
- Translators: only on the novel page ("Staff" label; the users API answers 403).
- Search: server-side Payload "like" filter on title and originalTitle.
- Volumes: the site labels them only "Volume: N", so they are titled "Volume N".
"""

import html
import logging
from typing import Any, ClassVar
from urllib.parse import quote

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume
from lncrawl.utils.nextjs import rsc_payload, rsc_value

logger = logging.getLogger(__name__)

_SITE = "https://inoveltranslation.com"
_API = _SITE + "/api"
_PAGE_LIMIT = 500
_MAX_PAGES = 20
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}

_LEXICAL_BLOCKS = {"paragraph", "heading", "quote"}
_LEXICAL_CONTAINERS = {"root", "list", "listitem"}


def _lexical_text(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text") or ""
    if kind == "linebreak":
        return "\n"
    return "".join(_lexical_text(c) for c in node.get("children") or [])


def _lexical_paragraphs(tree: Any) -> list[str]:
    """Plain text of each block in a Lexical rich-text tree (images and embeds are skipped)."""
    out: list[str] = []

    def walk(nodes: Any) -> None:
        for n in nodes or []:
            if not isinstance(n, dict):
                continue
            if n.get("type") in _LEXICAL_BLOCKS:
                text = _lexical_text(n).strip()
                if text:
                    out.append(text)
            elif n.get("type") in _LEXICAL_CONTAINERS:
                walk(n.get("children"))

    root = tree.get("root", tree) if isinstance(tree, dict) else None
    walk(root.get("children") if isinstance(root, dict) else None)
    return out


def _paragraphs_html(paras: list[str]) -> str:
    return "".join(
        "<p>" + html.escape(t, quote=False).replace("\n", "<br>") + "</p>"
        for t in paras
    )


def _novel_id(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


class InoveTranslationCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://inoveltranslation.com/"]
    language = "en"

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)

    # ---- API helpers -------------------------------------------------

    def _paged(self, collection: str, query: str) -> list[dict[str, Any]]:
        docs: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            url = f"{_API}/{collection}?limit={_PAGE_LIMIT}&page={page}&{query}"
            data = self.get_json(url)
            docs.extend(data.get("docs") or [])
            if not data.get("hasNextPage"):
                break
        return docs

    def _catalog(self, query: str = "") -> list[dict[str, Any]]:
        docs = self._paged("novels", "depth=1&" + query if query else "depth=1")
        return [d for d in docs if d.get("_status", "published") == "published"]

    def _novel_url(self, nid: str) -> str:
        return f"{_SITE}/novels/{nid}"

    def _cover(self, doc: dict[str, Any]) -> str | None:
        url = (doc.get("cover") or {}).get("url")
        return self.absolute_url(url) if url else None

    def _search_result(self, doc: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(doc.get("title") or "").strip(),
            url=self._novel_url(doc["id"]),
            info=(doc.get("publication") or "").capitalize() or None,
            cover=self._cover(doc),
        )

    # ---- listings ----------------------------------------------------

    def search_novel(self, query: str) -> list[SearchResult]:
        q = quote(query.strip(), safe="")
        if not q:
            return []
        docs = self._catalog(
            f"where[or][0][title][like]={q}&where[or][1][originalTitle][like]={q}"
        )
        return [self._search_result(d) for d in docs[:50]]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        docs = self._catalog()
        return [self._search_result(d) for d in docs[offset : offset + limit]]

    # ---- novel page --------------------------------------------------

    def _staff(self, nid: str) -> list[str]:
        """Translator names from the novel page's "Staff" label (the API only has user ids)."""
        soup = self.get_soup(self._novel_url(nid))
        for dt in soup.find_all("dt"):
            label = dt.get_text(" ", strip=True).rstrip(":").strip().lower()
            dd = dt.find_next_sibling("dd")
            if label == "staff" and dd is not None:
                text = dd.get_text(" ", strip=True)
                return [s.strip() for s in text.split(",") if s.strip()]
        return []

    def _chapters(self, nid: str) -> list[dict[str, Any]]:
        raw: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            url = (
                f"{_API}/chapters?where[novel][equals]={nid}&sort=chapter&depth=0"
                f"&limit={_PAGE_LIMIT}&page={page}"
            )
            data = self.get_json(url)
            raw.extend(data.get("docs") or [])
            if not data.get("hasNextPage"):
                break

        locked = drafts = 0
        keep: list[dict[str, Any]] = []
        for c in raw:
            if c.get("tier"):
                locked += 1
            elif c.get("_status", "published") != "published":
                drafts += 1
            else:
                keep.append(c)
        if locked or drafts:
            logger.info(
                "%s: skipped %d tier-locked and %d draft chapters",
                nid,
                locked,
                drafts,
            )
        # chapter numbers restart in each volume, so sort on both (stable for ties)
        keep.sort(key=lambda c: (c.get("volume") or 0, c.get("chapter") or 0))
        return keep

    def read_novel_info(self) -> None:
        nid = _novel_id(self.novel_url)
        docs = self._catalog(f"where[id][equals]={nid}")
        if not docs:
            raise LNException(f"Novel not found: {nid}")
        doc = docs[0]

        self.novel_title = (doc.get("title") or "").strip()
        author = doc.get("author")
        if isinstance(author, dict) and author.get("name"):
            self.novel_author = author["name"].strip()
        self.novel_cover = self._cover(doc)
        self.novel_synopsis = "\n".join(_lexical_paragraphs(doc.get("sypnosis")))
        self.novel_tags = [
            t["name"].strip()
            for t in doc.get("tags") or []
            if isinstance(t, dict) and t.get("name")
        ]
        if doc.get("originalTitle"):
            self.alternative_titles = [doc["originalTitle"].strip()]
        self.status = _STATUS.get(
            str(doc.get("publication") or ""), NovelStatus.unknown
        )
        self.translators = self._staff(nid)

        vol_ids: dict[Any, int] = {}
        for c in self._chapters(nid):
            key = c.get("volume")
            if key is not None and key not in vol_ids:
                vol_ids[key] = len(vol_ids) + 1
                self.volumes.append(Volume(id=vol_ids[key], title=f"Volume {key}"))
            vid = vol_ids.get(key) if key is not None else None
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=f"{_SITE}/chapters/{c['id']}",
                    title=(c.get("title") or "").strip(),
                    volume=vid,
                    volume_title=f"Volume {key}" if key is not None else None,
                )
            )
        logger.info(
            "%s: %d chapters in %d volumes", nid, len(self.chapters), len(self.volumes)
        )

    # ---- chapter body ------------------------------------------------

    def download_chapter_body(self, chapter: Chapter) -> str:
        text = rsc_payload(self.get_response(chapter.url).text)
        obj = rsc_value(text, '"chapter":{')
        if not isinstance(obj, dict):
            raise LNException(f"Chapter payload not found: {chapter.url}")
        paras = _lexical_paragraphs(obj.get("content"))
        if isinstance(obj.get("notes"), dict):
            paras += _lexical_paragraphs(obj["notes"])
        if not paras:
            raise LNException(f"Empty chapter body: {chapter.url}")
        return _paragraphs_html(paras)
