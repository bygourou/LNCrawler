"""Shared base for Vite/React single-page sites whose data lives in Supabase.

These sites serve an empty HTML shell and fetch everything from a Supabase
project (PostgREST tables and RPCs) with the project's public *anon* key.
The project URL and that key are already shipped to every visitor inside the
site's JavaScript bundle, so the base reads them at runtime:

- :meth:`initialize` fetches the home page, takes the ``/assets/*.js`` bundles
  (main ``index-*.js`` first, at most ``_MAX_BUNDLES`` requests) and looks for
  a JWT whose claims say ``role=anon`` with a ``ref`` matching the project URL
  in the same bundle (or an ``sb_publishable_`` key for a single project).
- Nothing is stored in the repo: no key is hard-coded in a source file, and a
  ``service_role`` token is never used because only ``role=anon`` is accepted.

Subclasses set ``base_url`` / ``language``, implement ``search_novel``,
``browse_novels`` and ``read_novel_info``, and can change ``chapter_table`` /
``body_column`` for the default ``download_chapter_body``. The default reads
``chapter_table.body_column`` by the row id kept in
``chapter.extra["chapter_id"]``.

Helpers:

- ``rest(table, query)``: one PostgREST GET (``query`` is the raw query string);
- ``rest_all(table, query)``: pages ``limit``/``offset`` until an empty page
  (capped at ``_MAX_PAGES``);
- ``rpc(name, body)``: POST ``/rest/v1/rpc/<name>`` with a JSON body;
- ``html_body(html)``: cleaned chapter body from an HTML fragment;
- ``parse_status(text)``, ``parse_time(text)``, ``clean_list(values)``,
  ``novel_slug()``.
"""

import base64
import json
import logging
import re
from collections.abc import Iterable
from datetime import datetime
from html import escape
from typing import Any
from urllib.parse import quote, urlparse

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus

logger = logging.getLogger(__name__)

_JWT_RE = re.compile(
    r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
)
_PUBLISHABLE_RE = re.compile(r"sb_publishable_[A-Za-z0-9_\-]{20,}")
_PROJECT_RE = re.compile(r"https://([a-z0-9]{10,30})\.supabase\.co")
_BUNDLE_RE = re.compile(r"/assets/[^/?#\"']+\.js")
_MAX_BUNDLES = 3
_MAX_PAGES = 100
_PAGE_SIZE = 1000


def _jwt_claims(token: str) -> dict[str, Any] | None:
    """Payload of a JWT, without verifying it (only used to read ``role``/``ref``)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return claims if isinstance(claims, dict) else None
    except Exception:  # noqa: BLE001 -- best-effort fallback: any failure degrades to the documented default instead of failing the crawl
        return None


class SupabaseSPATemplate(Crawler):
    is_template = True

    #: PostgREST table that holds chapter bodies, and the HTML column in it
    chapter_table: str = "chapters"
    body_column: str = "content"

    #: filled by :meth:`_discover_supabase`
    supabase_url: str = ""
    anon_key: str = ""

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._discover_supabase()

    # -- runtime key discovery --------------------------------------- #

    def _discover_supabase(self) -> None:
        if self.anon_key:
            return
        soup = self.get_soup(self.home_url)
        bundles = []
        for tag in soup.select("script[src]"):
            src = str(tag.get("src") or "")
            if _BUNDLE_RE.search(src):
                bundles.append(self.absolute_url(src))
        bundles.sort(key=lambda u: "/index-" not in u)
        for url in bundles[:_MAX_BUNDLES]:
            found = self._keys_in_bundle(self.get_response(url).text)
            if found:
                self.supabase_url, self.anon_key = found
                logger.debug("Supabase project and anon key read from %s", url)
                return
        raise LNException(
            "No Supabase project URL and anon key found in the site bundles"
        )

    @staticmethod
    def _keys_in_bundle(text: str) -> tuple[str, str] | None:
        projects: dict[str, str] = {}
        for m in _PROJECT_RE.finditer(text):
            projects.setdefault(m.group(1), m.group(0))
        for token in _JWT_RE.findall(text):
            claims = _jwt_claims(token) or {}
            if claims.get("role") != "anon":
                continue
            ref = str(claims.get("ref") or "")
            if ref:
                url = projects.get(ref)
            else:
                url = next(iter(projects.values())) if len(projects) == 1 else None
            if url:
                return url, token
        publishable = _PUBLISHABLE_RE.search(text)
        if publishable and len(projects) == 1:
            return next(iter(projects.values())), publishable.group(0)
        return None

    def _ensure_supabase(self) -> None:
        if not self.anon_key:
            self._discover_supabase()

    def _api_root(self) -> str:
        self._ensure_supabase()
        return f"{self.supabase_url}/rest/v1/"

    def _auth_headers(self) -> dict[str, str]:
        self._ensure_supabase()
        return {"apikey": self.anon_key, "Authorization": f"Bearer {self.anon_key}"}

    # -- PostgREST / RPC ---------------------------------------------- #

    def rest(self, table: str, query: str) -> list[dict[str, Any]]:
        """One GET on ``/rest/v1/<table>?<query>``; ``[]`` for a non-list reply."""
        data = self.get_json(
            f"{self._api_root()}{table}?{query}", headers=self._auth_headers()
        )
        return data if isinstance(data, list) else []

    def rest_all(self, table: str, query: str) -> list[dict[str, Any]]:
        """All rows of ``table`` for ``query``, paged until an empty page."""
        rows: list[dict[str, Any]] = []
        for _ in range(_MAX_PAGES):
            chunk = self.rest(table, f"{query}&limit={_PAGE_SIZE}&offset={len(rows)}")
            if not chunk:
                break
            rows += chunk
        else:
            logger.warning("%s: paging stopped at %d rows", table, len(rows))
        return rows

    def rpc(self, name: str, body: dict[str, Any]) -> Any:
        return self.post_json(
            f"{self._api_root()}rpc/{name}", json=body, headers=self._auth_headers()
        )

    # -- chapter bodies ----------------------------------------------- #

    def html_body(self, html: str) -> str:
        if "<" not in html:  # plain text: one paragraph per line
            html = "".join(
                f"<p>{escape(line.strip())}</p>"
                for line in html.split("\n")
                if line.strip()
            )
        soup = self.make_soup(html)
        return self.cleaner.extract_contents(soup.body or soup)

    def download_chapter_body(self, chapter: Chapter) -> str:
        row_id = (getattr(chapter, "extra", None) or {}).get("chapter_id")
        if not row_id:
            raise LNException(f"No chapter id for {chapter.url}")
        rows = self.rest(
            self.chapter_table,
            f"select={self.body_column}&id=eq.{quote(str(row_id))}&limit=1",
        )
        html = str((rows[0].get(self.body_column) if rows else None) or "")
        if not html.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return self.html_body(html)

    # -- parsing helpers ---------------------------------------------- #

    def novel_slug(self) -> str:
        parts = [p for p in urlparse(self.novel_url).path.split("/") if p]
        if "novel" in parts and parts.index("novel") + 1 < len(parts):
            return parts[parts.index("novel") + 1]
        raise LNException(f"No novel slug in {self.novel_url}")

    @staticmethod
    def parse_status(value: Any) -> NovelStatus:
        text = str(value or "").strip().lower()
        if "complet" in text or "finished" in text:
            return NovelStatus.completed
        if "hiatus" in text:
            return NovelStatus.hiatus
        if "ongoing" in text:
            return NovelStatus.ongoing
        return NovelStatus.unknown

    @staticmethod
    def parse_time(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return None

    @staticmethod
    def clean_list(values: Iterable[Any]) -> list[str]:
        out: list[str] = []
        for v in values:
            text = str(v or "").strip()
            if text and text not in out:
                out.append(text)
        return out
