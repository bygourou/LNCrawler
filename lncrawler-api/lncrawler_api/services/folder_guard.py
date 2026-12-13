"""Keeps a novel folder from moving while a crawl writes into it.

Rule 1: writers never recreate a missing folder (see utils/folders.py), so a process
holding an outdated path fails loudly instead of splitting a novel in two folders.

Rule 2: crawls register, movers lock. A crawl records its novel
in ``Job.novel``. A mover runs inside ``locked_move``, which holds the novel rows
and refuses while a crawl of that novel is active. Only row locks are used: no lock
files, no advisory locks, no marker column.
"""

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from urllib.parse import urlsplit
from uuid import UUID

from django.db import OperationalError, transaction
from django.db.models.functions import Now

from lncrawler_api.db_locks import lock_pks
from lncrawler_api.models import Job, Novel, NovelFromSource

BUSY_MESSAGE = "This novel is busy, try again later."

# A crawl is active from the moment it claims its novel until its download ends.
ACTIVE_CRAWL_STATUSES = (
    Job.STATUS_CREATED,
    Job.STATUS_SEARCHING,
    Job.STATUS_SEARCH_COMPLETED,
    Job.STATUS_DOWNLOADING,
)


class FolderBusy(Exception):
    """The novel folder cannot be moved now: a crawl writes into it, or another move holds it."""

    def __init__(self, message: str = BUSY_MESSAGE) -> None:
        super().__init__(message)


def register_crawl(job: Job, novel: Novel) -> bool:
    """Record ``novel`` as the target of ``job`` so that movers see the crawl.

    Waits for a move that holds the novel row, then sets ``Job.novel``. Returns
    False when the novel no longer exists (it was merged away): the caller
    re-reads where its source lives. Raises ``FolderBusy`` when this process no longer
    owns the job (its lease was reclaimed): a zombie must not register a crawl.
    """
    with transaction.atomic():
        if not lock_pks(Novel, [novel.pk]):  # ty: ignore[invalid-argument-type]  # ty has no Django plugin: a model class has no `objects` there
            return False
        job.novel = novel
        if not job.save_fenced(["novel", "updated_at"]):
            # This process no longer owns the job: its lease was reclaimed and another
            # attempt is running. Better a failed crawl than a folder split in two.
            raise FolderBusy()
    return True


def _novel_url_key(url: str) -> tuple[str, str, str]:
    """``(host, path, query)`` of a source URL: the same page across http/www/trailing slash.

    The query is kept: sources of one host that differ only by it (`?id=1`, `?id=2`) are
    different novels, and merging them would block a move of the wrong novel.
    """
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    host = host.removeprefix("www.")
    return host, parts.path.rstrip("/"), parts.query


def _leased_crawl_targets(novel_pks: Iterable[UUID]) -> bool:
    """Whether a crawl holding a live lease writes into one of ``novel_pks``.

    The registration in ``Job.novel`` is not enough on its own: a job that was requeued has
    ``novel_id`` back to NULL while its old process (a zombie resuming after a freeze) keeps
    writing files, and a freshly claimed job only registers once the crawl found its source.
    The lease says which jobs are running right now; the target URL says where they write.
    Read at most one row per running job, so normalizing the URLs here is cheap.
    """
    wanted: set[tuple[str, str, str]] = set()
    for url in NovelFromSource.objects.filter(novel_id__in=novel_pks).values_list(
        "source_url", flat=True
    ):
        if url:
            wanted.add(_novel_url_key(url))
    if not wanted:
        return False
    for target in Job.objects.filter(lease_until__gt=Now()).values_list(
        "target_url", flat=True
    ):
        if target and _novel_url_key(target) in wanted:
            return True
    return False


def _novel_pks(novels: Iterable[Novel | None]) -> list[UUID]:
    return sorted(
        {novel.pk for novel in novels if novel is not None and novel.pk is not None}
    )


@contextmanager
def locked(*novels: Novel | None) -> Generator[None]:
    """Hold the rows of ``novels`` (blocking wait) without checking for crawls.

    For work that only adds files inside a novel folder and never moves the folder
    itself, such as a source folder placed in a novel: a crawl writing elsewhere in the
    folder does not conflict with it. Leaving the block commits.

    Raises ``Novel.DoesNotExist`` when one of the novels was deleted (a merge removed it):
    the caller re-reads what it needs.
    """
    pks = _novel_pks(novels)
    with transaction.atomic():
        present = lock_pks(Novel, pks)  # ty: ignore[invalid-argument-type]  # ty has no Django plugin: a model class has no `objects` there
        if len(present) != len(pks):
            raise Novel.DoesNotExist(
                f"Novel(s) {sorted(set(pks) - present)} no longer exist"
            )
        yield


@contextmanager
def locked_move(*novels: Novel | None) -> Generator[None]:
    """Hold the rows of ``novels`` for a folder move, and refuse while a crawl is active on them.

    Raises ``FolderBusy`` at once when a row is locked by another transaction, when a crawl
    of one of the novels is active, or when one of the novels no longer exists (a merge
    removed it: the caller's view is stale, so it retries like a busy novel). Leaving the
    block commits. An exception undoes the database work of the block; the caller keeps its
    disk changes in a ``FileJournal`` opened inside the block, so both sides roll back together.

    The caller re-reads ``novel_path`` after entering: a rename or merge may have run
    before the lock was taken.

    A crawl counts as active through its registration (``Job.novel``) *and* through a live
    lease on a job whose target is one of these novels' sources: a requeued job has no
    ``Job.novel`` while its zombie still writes, and a claimed job registers only once the
    crawl has found the source.
    """
    pks = _novel_pks(novels)
    with transaction.atomic():
        try:
            present = lock_pks(Novel, pks, nowait=True)  # ty: ignore[invalid-argument-type]  # ty has no Django plugin: a model class has no `objects` there
        except OperationalError as exc:
            # Postgres: 55P03 lock_not_available, a row held by another transaction.
            raise FolderBusy() from exc
        if len(present) != len(pks):
            raise FolderBusy()
        if Job.objects.filter(
            novel_id__in=pks, status__in=ACTIVE_CRAWL_STATUSES
        ).exists():
            raise FolderBusy()
        if _leased_crawl_targets(pks):
            raise FolderBusy()
        yield
