"""Top-level orchestrator for search + download.

JSON-only: prepare search, fetch novel info, select chapters, download chapter
bodies/images and write meta.json.
"""

import logging
import os
import threading
from typing import Any
from urllib.parse import urlparse

from slugify import slugify

from lncrawl.constants import DEFAULT_OUTPUT_PATH
from lncrawl.core.crawler import Crawler
from lncrawl.core.downloader import (
    fetch_chapter_body,
    fetch_chapter_images,
    prepare_chapter_bodies,
)
from lncrawl.core.exeptions import LNException
from lncrawl.core.novel_info import format_novel, save_metadata
from lncrawl.core.search import run_search
from lncrawl.core.sources import get_search_crawlers, prepare_crawler
from lncrawl.models import Chapter
from lncrawl.utils.novelupdates import find_novelupdates_url

logger = logging.getLogger(__name__)


def _safe_folder_name(slug: str, limit: int = 180) -> str:
    """Bound a slug so long titles cannot exceed filesystem name limits."""
    if len(slug) <= limit:
        return slug
    cut = slug[:limit].rsplit("-", 1)[0].strip("-")
    return cut or slug[:limit]


class App:
    def __init__(self) -> None:
        self.initialize()

    def initialize(self) -> None:
        self.progress = 0
        self.progress_total = 0
        self.progress_unit = "chapters"
        self.user_input = ""
        self.crawler: Crawler | None = None
        self.crawler_links: list[type[Crawler]] = []
        self.search_results: list[dict[str, Any]] = []
        self.output_path = ""
        self.chapters: list[Chapter] = []
        self.good_file_name = ""
        self.cancelled = threading.Event()

    def cancel(self) -> None:
        self.cancelled.set()

    def destroy(self) -> None:
        if self.crawler is not None:
            try:
                self.crawler.close()
            except Exception:  # noqa: BLE001, S110 -- cleanup/teardown is best-effort and must not mask the crawl outcome
                pass
            self.crawler = None

    # -- search -------------------------------------------------------- #

    def prepare_search(self) -> None:
        user_input = str(self.user_input or "").strip()
        if user_input.startswith("http"):
            self.crawler = prepare_crawler(user_input)
            return
        self.crawler_links = get_search_crawlers()

    def search_novel(self) -> None:
        def on_progress(current: int, total: int) -> None:
            self.progress = current

        def on_results(ranked: list[dict[str, Any]]) -> None:
            self.search_results = ranked

        self.search_results = run_search(
            self.user_input,
            on_progress=on_progress,
            on_results=on_results,
            should_stop=self.cancelled.is_set,
        )

    # -- novel info ---------------------------------------------------- #

    def get_novel_info(self) -> None:
        assert self.crawler is not None, "No crawler selected"  # noqa: S101 -- invariant guard narrowing an Optional for the checker

        self.crawler.read_novel_info()
        format_novel(self.crawler)
        # Without a title the import fails after the whole crawl; stop early.
        if not str(self.crawler.novel_title or "").strip():
            raise LNException("Could not read the novel title from this source")

        # Best-effort NovelUpdates link, once per novel, only when the source
        # did not already provide one. Never let a lookup break the download.
        if not getattr(self.crawler, "novelupdates_url", None):
            try:
                self.crawler.novelupdates_url = find_novelupdates_url(
                    self.crawler.novel_title
                )
            except Exception:  # noqa: BLE001, S110 -- cleanup/teardown is best-effort and must not mask the crawl outcome
                pass

        self.chapters = self.crawler.chapters[:]
        self.good_file_name = _safe_folder_name(
            slugify(self.crawler.novel_title or "unknown")
        )

        if not self.output_path:
            source = (
                self.crawler.source_name
                or urlparse(self.crawler.novel_url).netloc
                or "unknown"
            )
            self.output_path = os.path.join(
                DEFAULT_OUTPUT_PATH, self.good_file_name, slugify(source)
            )
            # Standalone use chose this folder itself, so it creates it (crawl start). A folder
            # given by the caller (the API) is never created here.
            os.makedirs(self.output_path, exist_ok=True)

    # -- download ------------------------------------------------------ #

    def start_download(self) -> None:
        assert self.crawler is not None, "No crawler selected"  # noqa: S101 -- invariant guard narrowing an Optional for the checker

        self.crawler.cancelled = self.cancelled
        # Read before save_metadata overwrites it: the previous record is the only link from
        # a chapter to the body a previous crawl left on disk. Resolving the names
        # first is what lets the record written below name every chapter's body.
        previous = prepare_chapter_bodies(self)
        save_metadata(self)
        fetch_chapter_body(self, previous)
        if self.cancelled.is_set():
            return
        fetch_chapter_images(self)
        save_metadata(self, completed=True)

        try:
            self.crawler.logout()
        except Exception:  # noqa: BLE001, S110 -- cleanup/teardown is best-effort and must not mask the crawl outcome
            pass
