import logging
import os
import re
from typing import Any, ClassVar
from urllib.parse import quote, unquote

from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import LNException
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)


class NovelkiCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://novelki.pl/"]
    language = "pl"
    login_required = True

    def initialize(self) -> None:
        self.init_executor(ratelimit=1)
        self._token: str | None = None

    # -- auth ---------------------------------------------------------- #

    def get_credentials(self) -> tuple[str, str]:
        return (
            os.getenv("LNCRAWL_NOVELKI_USERNAME", ""),
            os.getenv("LNCRAWL_NOVELKI_PASSWORD", ""),
        )

    def _ensure_login(self) -> None:
        # Tools such as qc_source.py call the entry points without calling login(),
        # so log in lazily from the environment before the first request.
        if self._token:
            return
        username, password = self.get_credentials()
        if not (username and password):
            raise LNException(
                "novelki.pl needs an account: set LNCRAWL_NOVELKI_USERNAME "
                "and LNCRAWL_NOVELKI_PASSWORD"
            )
        self.login(username, password)

    def login(self, email: str, password: str) -> None:
        if not email or not password:
            raise LNException("Missing novelki.pl credentials")
        # Laravel Sanctum: fetch the CSRF cookie, then echo it back as X-XSRF-TOKEN.
        self.get_response(f"{self.home_url}sanctum/csrf-cookie")
        xsrf = unquote(self.cookies.get("XSRF-TOKEN") or "")
        response = self.post_response(
            f"{self.home_url}api/login",
            json={"email": email, "password": password},
            headers={
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
                "X-XSRF-TOKEN": xsrf,
            },
        )
        try:
            data = response.json()
        except ValueError, TypeError:
            data = {}
        payload = (data.get("data") or {}) if isinstance(data, dict) else {}
        token = payload.get("token") if isinstance(payload, dict) else None
        if response.status_code != 200 or not token:
            meta = (data.get("_meta") or {}) if isinstance(data, dict) else {}
            raise LNException(
                f"novelki.pl login failed (HTTP {response.status_code}): "
                f"{meta.get('message') or 'no token'}"
            )
        self._token = token
        logger.info("Logged in to novelki.pl")

    def _api(
        self, path: str, params: dict[str, Any] | None = None, post: bool = False
    ) -> dict[str, Any]:
        self._ensure_login()
        headers = {
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "Authorization": f"Bearer {self._token}",
        }
        url = f"{self.home_url}api/{path}"
        if post:
            response = self.post_response(url, headers=headers, params=params)
        else:
            response = self.get_response(url, headers=headers, params=params)
        if response.status_code == 401:
            raise LNException("novelki.pl rejected the session token (HTTP 401)")
        try:
            body = response.json()
        except ValueError, TypeError:
            raise LNException(
                f"novelki.pl returned non-JSON for {path} (HTTP {response.status_code})"
            )
        if not isinstance(body, dict) or body.get("status") != "success":
            meta = (body.get("_meta") or {}) if isinstance(body, dict) else {}
            raise LNException(
                f"novelki.pl {path} failed: {meta.get('message') or response.status_code}"
            )
        return body.get("data") or {}

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _name_url(url: str) -> str:
        m = re.search(r"/project/([^/?#]+)", url or "")
        return m.group(1) if m else ""

    def _project_url(self, name_url: str) -> str:
        return f"{self.home_url}project/{name_url}"

    def _search_result(self, project: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=project.get("name") or project.get("full_name") or "",
            url=self._project_url(project.get("name_url") or ""),
            info=project.get("author") or None,
        )

    # -- search / browse ----------------------------------------------- #

    def search_novel(self, query: str) -> list[SearchResult]:
        data = self._api("projects", params={"text": query, "per_page": 24, "page": 1})
        return [
            self._search_result(p)
            for p in data.get("projects") or []
            if p.get("name_url")
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        page = 1
        while len(results) < offset + limit and page <= 500:
            data = self._api(
                "projects",
                params={"sort": "name_asc", "per_page": 24, "page": page},
            )
            projects = data.get("projects") or []
            if not projects:
                break
            for project in projects:
                if not project.get("name_url") or project["name_url"] in seen:
                    continue
                seen.add(project["name_url"])
                results.append(self._search_result(project))
            page += 1
        return results[offset : offset + limit]

    # -- novel info ---------------------------------------------------- #

    def read_novel_info(self) -> None:
        name_url = self._name_url(self.novel_url)
        if not name_url:
            raise LNException(f"Cannot determine project slug from {self.novel_url!r}")
        project = (self._api(f"project/{quote(name_url)}") or {}).get("project") or {}
        if not project:
            raise LNException(f"novelki.pl project {name_url!r} not found")

        self.novel_url = self._project_url(name_url)
        self.novel_title = project.get("name") or name_url
        self.novel_author = project.get("author") or ""
        self.novel_synopsis = project.get("description") or ""
        # Project images under /uploads/ answer text/html (SPA shell), not image bytes,
        # so no cover is set: a broken URL is worse than none.
        self.status = {
            "Aktywny": NovelStatus.ongoing,
            "Zakończony": NovelStatus.completed,
            "Zawieszony": NovelStatus.hiatus,
        }.get(project.get("status") or "", NovelStatus.unknown)
        tags = project.get("tags") or []
        if isinstance(tags, list):
            self.novel_tags = [
                str(t.get("name"))
                for t in tags
                if isinstance(t, dict) and t.get("name")
            ]

        volumes: list[Volume] = []
        chapters: list[Chapter] = []
        volume_list = sorted(
            project.get("volumes") or [],
            key=lambda v: float(v.get("number") or 0),
        )
        for vol in volume_list:
            vol_number = int(float(vol.get("number") or 0))
            volumes.append(Volume(id=vol_number, title=f"Volume {vol_number}"))
            chap_list = sorted(
                vol.get("chapters") or [],
                key=lambda c: float(c.get("number") or 0),
            )
            for ch in chap_list:
                if not ch.get("url_code") or not ch.get("is_published"):
                    continue
                chapters.append(
                    Chapter(
                        id=len(chapters) + 1,
                        url=f"{self._project_url(name_url)}/{ch['url_code']}",
                        title=ch.get("name") or f"Chapter {ch.get('number')}",
                        volume=vol_number,
                        volume_title=f"Volume {vol_number}",
                    )
                )
        self.volumes = volumes
        self.chapters = chapters

    # -- chapter body -------------------------------------------------- #

    def download_chapter_body(self, chapter: Chapter) -> str:
        m = re.search(r"/project/([^/?#]+)/([^/?#]+)", chapter.url or "")
        if not m:
            raise LNException(f"Cannot parse chapter url {chapter.url!r}")
        name_url, url_code = m.group(1), m.group(2)
        data = self._api(f"project/{quote(name_url)}/{quote(url_code)}", post=True)
        content = ((data.get("chapter") or {}).get("content")) or ""
        if not content.strip():
            raise LNException(f"novelki.pl returned an empty body for {chapter.url}")
        return content
