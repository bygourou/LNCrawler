import hashlib
import logging
import os
import re
import threading
import time
from collections.abc import Generator
from concurrent.futures import Future
from typing import Any, ClassVar

from bs4 import Tag

from lncrawl.core.cleaner import TextCleaner
from lncrawl.core.exeptions import JobDeadlineExceeded, LockedChapter, RetryErrorGroup
from lncrawl.core.keys import chapter_key as default_chapter_key
from lncrawl.core.scraper import Scraper
from lncrawl.models import Chapter, NovelStatus, SearchResult, Volume

logger = logging.getLogger(__name__)

# Why a source is disabled: a machine-readable bucket next to the free
# text of `disable_reason`. The values are the ones `sources/disabled.yaml` carries as its
# `reason` field — a site disabled as data has no class and sets nothing here; this
# attribute now covers only a source disabled in code. A plain tuple rather than an
# `enum.Enum` on purpose: it needs no import in a stub, and a test asserts every value is
# one of these.
DISABLE_KINDS = ("mtl", "paywall", "dead", "blocked", "not_novel", "mirror", "other")


class Crawler(Scraper):
    """Blueprint for creating new crawlers."""

    base_url: ClassVar[str | list[str]]
    # Canonical source identity: normalized host of the first base_url, derived in
    # `sources._register`. A source overrides it only where the site exposes another id.
    # It is frozen by `sources/keys.lock`: a key may be added, never changed or removed
    # (a deleted disabled stub's key moves to that file's tombstone section).
    key: str = ""
    # Set by the registry loader to the file this class was defined in.
    file_path: str = ""
    # The chapter key builder, `lncrawl/core/keys.chapter_key`. A source overrides it
    # by defining `def chapter_key(self, url) -> str` when the site exposes an id.
    chapter_key = staticmethod(default_chapter_key)
    # The host the source is crawled on: the novel folder's name and the display name. As an
    # identity it is superseded by `key` above; it keeps whatever the site's own domain is.
    source_name: str = ""
    has_manga: bool = False
    has_mtl: bool = False
    # Set True on sources whose content is adult (R18/NSFW). Written to
    # meta.json and loaded by the DB importer.
    is_adult: bool = False
    # Platform the novel was originally published on, when the site shows it.
    original_publisher: str | None = None
    language: str = ""
    # Bump when a fix changes what the source extracts: the next update of each
    # novel then redownloads its chapters instead of only the new ones.
    version: int = 1
    # Non-breaking versions: version -> name of a method that upgrades a stored
    # body from the previous version, so the chapter is fixed on disk instead of
    # refetched. The method takes (body, chapter) and returns the new body, or
    # None to refetch that chapter. A version missing here is breaking.
    body_migrations: ClassVar[dict[int, str]] = {}
    # An overall deadline per job in seconds: a crawl stuck on a host ends
    # as failed instead of holding it forever. Checked per HTTP attempt (Scraper) and per
    # chapter (download_chapters); a value of 0 disables it.
    job_deadline: int = 21600

    # Set True on sources that must authenticate before crawling. When set,
    # prepare_crawler() logs in automatically using get_credentials().
    login_required: bool = False

    # A source disabled in code. The normal way to disable a site is a row in
    # `sources/disabled.yaml` and no file at all; these stay for a disabled
    # source that still has code worth keeping.
    is_disabled: bool = False
    disable_reason: str | None = None
    # One of DISABLE_KINDS; None while the source is enabled.
    disable_kind: str | None = None

    def __init__(
        self,
        workers: int | None = None,
        parser: str | None = None,
    ) -> None:
        self.cleaner = TextCleaner()

        # When this crawl started: the anchor of `job_deadline`.
        self.started_at = time.monotonic()

        self.novel_url = ""
        self.novel_title: str = ""
        self.novel_author: str = ""
        self.novel_cover: str | None = None
        self.is_rtl: bool = False
        self.novel_synopsis: str = ""
        self.novel_tags: list[str] = []
        # Alternative/alternate titles exposed by some sources. Written to
        # meta.json; not yet consumed by the DB importer.
        self.alternative_titles: list[str] = []
        # Free-form edition label, e.g. 'Web Novel', 'Light Novel', 'Raw', 'Official translation'.
        # Sources serving several editions of a story set it in read_novel_info.
        self.novel_edition: str = ""
        self.novelupdates_url: str | None = None
        # Optional novel metadata the adapter reads when a source sets it
        # (lncrawl/legacy_v2/adapter.py); declared here so sources assign freely.
        self.status: NovelStatus | None = None
        self.genres: list[str] = []
        self.tags: list[str] = []
        self.translators: list[str] = []
        self.editors: list[str] = []
        self.volumes: list[Volume] = []
        self.chapters: list[Chapter] = []

        # Progress reported while building the table of contents, before the
        # chapter list is known (e.g. fetching EPUB volumes). The API monitor
        # reads these until chapters exist, then switches to app.progress.
        self.progress = 0
        self.progress_total = 0
        self.progress_unit = "chapters"

        # Previous chapter list and metadata for this novel, injected by the
        # caller (the API loads them from the DB). Sources whose table of
        # contents is expensive to rebuild (e.g. EPUB volumes) can reuse them
        # instead of re-fetching every archive on update.
        self.existing_chapters: list[Chapter] = []
        self.existing_meta: dict[str, Any] = {}

        # Set by the caller to stop a download early; the default never fires.
        self.cancelled = threading.Event()

        base_url = self.base_url
        origin = base_url[0] if isinstance(base_url, (list, tuple)) else base_url
        super().__init__(origin=origin, workers=workers, parser=parser)

    def deadline_exceeded(self) -> bool:
        """Whether this crawl has run past ``job_deadline``."""
        return bool(self.job_deadline) and (
            time.monotonic() - self.started_at >= self.job_deadline
        )

    def check_deadline(self) -> None:
        """Raise ``JobDeadlineExceeded`` when this crawl is over its deadline."""
        if self.deadline_exceeded():
            raise JobDeadlineExceeded(
                f"{self.source_name or self.novel_url or 'the crawl'} ran past its "
                f"{self.job_deadline}s job deadline"
            )

    # -- methods for sources to implement ------------------------------ #

    def initialize(self) -> None:
        pass

    def get_credentials(self) -> tuple[str, str]:
        """Username/password for login-gated sources, read from the environment.

        Default variable names are ``LNCRAWL_<KEY>_USERNAME`` / ``LNCRAWL_<KEY>_PASSWORD``
        where ``<KEY>`` is the first label of the source's canonical name, uppercased
        (e.g. ``cyrisia.com`` -> ``LNCRAWL_CYRISIA_USERNAME``). Sources that need
        different names can override this method.
        """
        host = self.source_name or ""
        host = host.removeprefix("www.")
        key = re.sub(r"[^A-Za-z0-9]+", "_", host.split(".")[0]).upper()
        return (
            os.getenv(f"LNCRAWL_{key}_USERNAME", ""),
            os.getenv(f"LNCRAWL_{key}_PASSWORD", ""),
        )

    def login(self, email: str, password: str) -> None:
        pass

    def logout(self) -> None:
        pass

    def search_novel(self, query: str) -> list[SearchResult]:
        """Gets a list of results matching the given query."""
        raise NotImplementedError()

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        """Return up to ``limit`` novels starting at ``offset``.

        Results are in the source's own default order (usually popularity or
        ranking) taken from its browse/all-novels/ranking section. Sources
        without such a section leave this unimplemented and are skipped by the
        harvest tooling. Follow pagination internally until ``offset + limit``
        items are collected or the source runs out.
        """
        raise NotImplementedError()

    def read_novel_info(self) -> None:
        """Get novel title, author, cover, volumes and chapters."""
        raise NotImplementedError(
            f"{type(self).__name__} does not implement read_novel_info"
        )

    def download_chapter_body(self, chapter: Chapter) -> str:
        """Download body of a single chapter and return clean html."""
        raise NotImplementedError()

    def migrate_body(
        self, body: str, chapter: dict[str, Any], from_version: int
    ) -> str | None:
        """Upgrade a body stored at ``from_version`` to ``version`` without refetching.

        Applies each step of ``body_migrations`` in order. Returns None when a
        step is breaking or gives up on this chapter: the chapter is refetched.
        """
        if from_version >= self.version:
            return None
        for target in range(from_version + 1, self.version + 1):
            name = self.body_migrations.get(target)
            if not name:
                return None
            body = getattr(self, name)(body, chapter)
            if body is None:
                return None
        return body

    # -- utility ------------------------------------------------------- #

    def extract_chapter_images(self, chapter: Chapter) -> None:
        # Most chapters have no inline image; skip the extra parse.
        if not chapter.body or "<img" not in chapter.body:
            return

        has_changes = False
        chapter.setdefault("images", {})
        soup = self.make_soup(chapter.body)
        for img in soup.select("img[src]"):
            src_url = img.get("src")
            assert isinstance(src_url, str)  # noqa: S101 -- invariant guard narrowing an Optional for the checker
            full_url = self.absolute_url(src_url, page_url=chapter["url"])
            if not full_url.startswith("http"):
                continue
            filename = hashlib.md5(full_url.encode()).hexdigest() + ".jpg"  # noqa: S324 -- non-cryptographic hash used only for file names/fingerprints
            img.attrs = {"src": "images/" + filename, "alt": filename}
            chapter.images[filename] = full_url
            has_changes = True

        if has_changes:
            body = soup.find("body")
            assert isinstance(body, Tag)  # noqa: S101 -- invariant guard narrowing an Optional for the checker
            chapter.body = body.decode_contents()

    def download_chapters(
        self,
        chapters: list[Chapter],
    ) -> Generator[Chapter]:
        from collections import deque

        chapters = list(chapters)
        # Bounded sliding window: never hold more than `window` chapter bodies
        # in memory. The previous all-futures-upfront version could pin
        # 3000 x 100-500KB (~0.3-1.5GB) when an early chapter was slow.
        window = max(self.workers, 1) * 2
        queue: deque[tuple[Chapter, Future[str]]] = deque()
        next_index = 0

        def submit(index: int) -> None:
            chapter = chapters[index]
            queue.append(
                (chapter, self.executor.submit(self.download_chapter_body, chapter))
            )

        while next_index < len(chapters) and len(queue) < window:
            submit(next_index)
            next_index += 1

        try:
            while queue and not self.cancelled.is_set():
                self.check_deadline()
                chapter, future = queue.popleft()
                try:
                    result = future.result()
                except JobDeadlineExceeded:
                    # The deadline outranks a broken chapter: the job must fail, not
                    # merely mark this one chapter unsuccessful.
                    raise
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    if isinstance(e, LockedChapter):
                        # Paywalled chapter: expected, skipped, not a failure.
                        chapter.locked = True
                        logger.info("Skipped locked chapter %s: %s", chapter.url, e)
                    elif isinstance(e, RetryErrorGroup):
                        # Expected per-chapter network/IO failure. Tolerated
                        # (chapter marked failed, download continues), so it is
                        # noise for the issue reporter.
                        logger.warning("%s: %s", type(e).__name__, e)
                    else:
                        # Anything else is an unexpected parser/logic bug, so
                        # report it. Dedup per source+type so one report covers
                        # all chapters of a source.
                        logger.exception(
                            "%s",
                            type(e).__name__,
                            extra={
                                "github_fingerprint": hashlib.sha1(  # noqa: S324 -- non-cryptographic hash used only for file names/fingerprints
                                    f"{self.source_name}:{type(e).__name__}".encode()
                                ).hexdigest()[:12]
                            },
                        )
                    result = None

                chapter.body = result or ""
                chapter.images = {}
                if result:
                    self.extract_chapter_images(chapter)
                chapter.success = bool(result)
                yield chapter

                if next_index < len(chapters) and not self.cancelled.is_set():
                    submit(next_index)
                    next_index += 1
        finally:
            self.cancel_futures([future for _, future in queue])
