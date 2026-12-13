"""The one background runner: the bounded fingerprint backfill.

A scheduler task, every 60 s. The scheduler runs its tasks one after the other in one
loop, so the runner and the purge task never overlap. Each run works for at most
10 minutes, then returns (the cursor makes the next run continue). It processes one
source at a time with a pause between sources — one tunable
(`BACKGROUND_PAUSE_SECONDS`; no MB/s throttle, which would count decompressed bytes,
not disk IO); a single large source is finished before the run returns
(`fingerprinted_at` is set only when the source completes), so a freeze mid-source
re-reads only that one source; it does nothing on a run where the concurrency is full
(fewer than `CRAWLER_CONCURRENCY` free slots, so a busy harvest cannot stall the
backfill indefinitely); it skips sources with an active job.

- **Fingerprints only.** There is no second stage after the fingerprint pass: when no
  source is left this run is a no-op.
- **The cursor is the ``NovelFromSource`` row itself** — one DB row, no cursor file
  like prune's. ``fingerprinted_at`` is set inside the same transaction as the
  source's fingerprint/word-count writes, so a freeze rolls the whole source back
  and the next run re-reads only it; finished sources drop out of the
  ``fingerprinted_at IS NULL`` query, which is what makes the next run continue
  exactly past the last finished source. Sources of novels with at least two sources
  come first (the purge needs those), then by pk — a total, stable order a snapshot
  of pks can be walked in.
- **"Concurrency full" means no free slot**: running jobs (``searching`` /
  ``downloading``, the supervisor's own running count) >= ``CRAWLER_CONCURRENCY``.
  Requiring *every* slot free would let one permanently busy harvest crawl stall
  the backfill for as long as the harvest runs; a busy-but-not-full queue still
  leaves the runner its pause.
- **Skip, plus the shared source lock, is what makes a concurrent crawl safe.**
  A source whose novel has an active job is skipped and retried next run. The skip
  alone has a race (the crawl can register after the check), so the bodies are also
  read under ``source_lock(shared=True)`` — the same lock the crawler's writer
  takes exclusively — and the active-job check is repeated after acquiring it.
  A crawl that starts while we read therefore waits on the writer lock
  instead of mutating the archive under us, and we never read a half-restored
  ``json.7z``; if the writer already holds it, the bounded acquire times out and
  the source is skipped for this run (not counted as a failed read).
- **One read computes both derived values**: a chapter that needs a fingerprint
  (``has_content`` and no ``ChapterFingerprint`` row) or a word count
  (NULL) is read once, by body name, through ``iter_source_chapters`` — loose files
  first, then one streamed archive read under one lock hold. Chapters that already
  have both are never re-read; changed bodies are the importer's job (on-import
  fingerprinting), and a source being imported has an active job, so it is skipped.
"""

import logging
import os
import time
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Case, Count, IntegerField, Value, When
from django.utils import timezone

from ..models import Chapter, ChapterFingerprint, Job, NovelFromSource
from ..utils import chapter_access
from ..utils.chapter_utils import (
    ArchiveStreamError,
    ChapterReadError,
    SourceLockTimeout,
    chapter_dict_has_content,
    iter_source_chapters,
    source_lock,
)
from ..utils.crawler_path import ensure_crawler_on_path
from .folder_guard import ACTIVE_CRAWL_STATUSES

ensure_crawler_on_path()

from lncrawl.core.fingerprint import fingerprint, to_signed
from lncrawl.utils.words import count_words

logger = logging.getLogger("lncrawler_api")

# One invocation's budget: checked between sources, so a single large source
# is always finished (and marked) before the run returns — it may overshoot by that
# one source's read time, never by more.
RUN_BUDGET_SECONDS = 600

# Failed reads before a source is marked done anyway: an unreadable archive
# must not block the backfill exit.
FINGERPRINT_MAX_ATTEMPTS = 3

# The supervisor's default when run standalone is 1, but compose runs the crawler
# with ${CRAWLER_CONCURRENCY:-5} and the scheduler container only sees the variable
# when .env sets it, so the runner's default mirrors compose's.
DEFAULT_CRAWLER_CONCURRENCY = 5

DONE = "done"
FAILED = "failed"
SKIPPED_ACTIVE = "skipped_active"
SKIPPED_LOCK = "skipped_lock"


def _crawler_concurrency(explicit: int | None) -> int:
    """The total crawl slots the free-slot check is measured against."""
    if explicit is not None:
        return max(1, int(explicit))
    raw = os.environ.get("CRAWLER_CONCURRENCY", str(DEFAULT_CRAWLER_CONCURRENCY))
    try:
        return max(1, int(raw))
    except ValueError:
        logger.warning(
            "Invalid CRAWLER_CONCURRENCY=%r; using %s", raw, DEFAULT_CRAWLER_CONCURRENCY
        )
        return DEFAULT_CRAWLER_CONCURRENCY


def _free_slots(concurrency: int) -> int:
    """Free crawl slots: capacity minus the jobs a supervisor would count running.

    The running count is the rows in `searching`/`downloading`, whatever their lease state.
    """
    running = Job.objects.filter(
        status__in=(Job.STATUS_SEARCHING, Job.STATUS_DOWNLOADING)
    ).count()
    return concurrency - running


def _has_active_job(source: NovelFromSource) -> bool:
    """Whether this source's novel has an active crawl job (folder_guard's rule)."""
    return Job.objects.filter(
        novel_id=source.novel_id, status__in=ACTIVE_CRAWL_STATUSES
    ).exists()


def _pending_source_pks() -> list[int]:
    """Multi-source novels first (the purge needs them), then by pk."""
    pending = (
        NovelFromSource.objects.filter(fingerprinted_at__isnull=True)
        .annotate(_source_count=Count("novel__sources", distinct=True))
        .order_by(
            Case(
                When(_source_count__gte=2, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            "pk",
        )
    )
    return list(pending.values_list("pk", flat=True))


def _record_read_failure(source: NovelFromSource, exc: BaseException) -> None:
    """Count a failed read against the source; give up on it after a few."""
    with transaction.atomic():
        locked = NovelFromSource.objects.select_for_update().get(pk=source.pk)
        locked.fingerprint_attempts = (locked.fingerprint_attempts or 0) + 1
        fields = ["fingerprint_attempts"]
        if locked.fingerprint_attempts >= FINGERPRINT_MAX_ATTEMPTS:
            locked.fingerprinted_at = timezone.now()
            fields.append("fingerprinted_at")
            logger.error(
                "Background runner: giving up on source %s after %s failed reads (%s); "
                "marked done so the backfill can finish",
                source.pk,
                locked.fingerprint_attempts,
                exc,
            )
        locked.save(update_fields=fields)


def _write_results(
    source: NovelFromSource,
    fingerprints: dict[int, tuple[int, int]],
    word_counts: dict[int, int],
) -> None:
    """Write one source's derived data and mark it done, in one transaction.

    The `NovelFromSource` row lock is the one the importer takes, taken per
    batch here — after the (possibly long) read, never during it. Setting
    ``fingerprinted_at`` in the same transaction is the cursor advance: a freeze
    anywhere above rolls every row of this source back.
    """
    with transaction.atomic():
        locked = NovelFromSource.objects.select_for_update().get(pk=source.pk)
        if locked.fingerprinted_at is not None:
            return  # another pass finished it meanwhile; nothing to redo
        existing = set(
            ChapterFingerprint.objects.filter(chapter_id__in=fingerprints).values_list(
                "chapter_id", flat=True
            )
        )
        create = [
            ChapterFingerprint(
                chapter_id=chapter_pk,
                fingerprint=to_signed(value),  # type: ignore[no-untyped-call]  # to_signed is untyped in lncrawl.core.fingerprint (cross-group)
                norm_length=norm_length,
            )
            for chapter_pk, (value, norm_length) in fingerprints.items()
            if chapter_pk not in existing
        ]
        if create:
            ChapterFingerprint.objects.bulk_create(create)
        if word_counts:
            # Only rows still uncounted: an import that landed meanwhile wins.
            pending = {
                pk: count
                for pk, count in Chapter.objects.filter(pk__in=word_counts).values_list(
                    "pk", "word_count"
                )
                if count is None
            }
            rows = [Chapter(pk=pk, word_count=word_counts[pk]) for pk in pending]
            if rows:
                Chapter.objects.bulk_update(rows, ["word_count"])
        locked.fingerprinted_at = timezone.now()
        locked.fingerprint_attempts = 0
        locked.save(update_fields=["fingerprinted_at", "fingerprint_attempts"])


def _fingerprint_source(source: NovelFromSource) -> str:
    """Fingerprint (and word-count) one source end to end. Returns an outcome string."""
    if _has_active_job(source):
        return SKIPPED_ACTIVE

    chapters = list(source.chapters.filter(has_content=True).order_by("chapter_id"))  # ty: ignore[missing-attribute]  # reverse FK/M2M relation (django-stubs knows it; ty has no Django plugin)
    have_fingerprint = set(
        ChapterFingerprint.objects.filter(
            chapter__novel_from_source=source
        ).values_list("chapter_id", flat=True)
    )
    candidates = [
        chapter
        for chapter in chapters
        if chapter.pk not in have_fingerprint or chapter.word_count is None
    ]
    if not candidates:
        _write_results(source, {}, {})
        return DONE

    by_name = {chapter_access.body_path(chapter): chapter for chapter in candidates}
    fingerprints: dict[int, tuple[int, int]] = {}
    word_counts: dict[int, int] = {}
    try:
        path = source.absolute_source_path
        # One shared lock hold for the listing and the streamed read, with
        # the active-job check repeated inside it: a crawl that registered
        # after the first check is seen here, before any body is read.
        with source_lock(path, shared=True):
            if _has_active_job(source):
                return SKIPPED_ACTIVE
            seen = set()
            for name, data in iter_source_chapters(  # type: ignore[no-untyped-call]  # iter_source_chapters is untyped in utils.chapter_utils (cross-group)
                path, wanted_names=set(by_name), strict=True
            ):
                seen.add(name)
                chapter = by_name[name]
                if not chapter_dict_has_content(data):
                    continue  # a placeholder body has nothing to derive
                body = data.get("body")
                if chapter.pk not in have_fingerprint:
                    result = fingerprint(body)  # type: ignore[no-untyped-call]  # fingerprint is untyped in lncrawl.core.fingerprint (cross-group)
                    if result is not None:
                        fingerprints[chapter.pk] = result
                if chapter.word_count is None:
                    word_counts[chapter.pk] = count_words(body)  # type: ignore[no-untyped-call]  # count_words is untyped in lncrawl.utils.words (cross-group)
        missing = set(by_name) - seen
        if missing:
            raise ChapterReadError(
                f"no body on disk for {len(missing)} chapter(s) of source {source.pk}: "
                f"{min(missing)}"
            )
    except SourceLockTimeout:
        logger.info(
            "Background runner: source %s is locked by a crawl; skipping this run",
            source.pk,
        )
        return SKIPPED_LOCK
    except (ChapterReadError, ArchiveStreamError, OSError, ValueError) as e:
        logger.warning("Background runner: cannot read source %s: %s", source.pk, e)
        _record_read_failure(source, e)
        return FAILED
    except (
        Exception
    ) as e:  # a body that will not parse into derived data is a failed read
        logger.warning(
            "Background runner: cannot process source %s: %s",
            source.pk,
            e,
            exc_info=True,
        )
        _record_read_failure(source, e)
        return FAILED

    _write_results(source, fingerprints, word_counts)
    return DONE


def run_background_runner(
    *,
    budget_seconds: float = RUN_BUDGET_SECONDS,
    pause_seconds: float | None = None,
    concurrency: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """One bounded pass of the fingerprint backfill. Returns a summary dict.

    ``clock``/``sleep`` are the only time sources, so a test can drive the budget
    and the pause with a fake clock. The budget and the full-concurrency check are
    consulted between sources only: the source in hand always finishes.
    """
    if pause_seconds is None:
        pause_seconds = settings.BACKGROUND_PAUSE_SECONDS
    pause = max(0.0, float(pause_seconds))
    capacity = _crawler_concurrency(concurrency)

    summary: dict[str, Any] = {
        DONE: 0,
        FAILED: 0,
        SKIPPED_ACTIVE: 0,
        SKIPPED_LOCK: 0,
        "concurrency_full": False,
        "elapsed_seconds": 0.0,
        "sources_per_hour": 0.0,
    }
    started = clock()

    if _free_slots(capacity) < 1:
        summary["concurrency_full"] = True
        logger.info(
            "Background runner: crawl concurrency %s is full; doing nothing this run",
            capacity,
        )
        return summary

    worked = 0
    for pk in _pending_source_pks():
        if worked:
            if clock() - started >= budget_seconds:
                break
            if pause:
                sleep(pause)
            if clock() - started >= budget_seconds:
                break
        if _free_slots(capacity) < 1:
            summary["concurrency_full"] = True
            logger.info(
                "Background runner: crawl concurrency %s became full; stopping this run",
                capacity,
            )
            break
        source = NovelFromSource.objects.filter(pk=pk).first()
        if source is None:
            continue
        outcome = _fingerprint_source(source)
        summary[outcome] += 1
        if outcome != SKIPPED_ACTIVE:
            worked += 1

    elapsed = clock() - started
    summary["elapsed_seconds"] = elapsed
    if elapsed > 0:
        summary["sources_per_hour"] = summary[DONE] / elapsed * 3600
    logger.info(
        "Background runner: %s done, %s failed, %s skipped (active job), %s skipped "
        "(locked) in %.1fs (%.1f sources/hour)",
        summary[DONE],
        summary[FAILED],
        summary[SKIPPED_ACTIVE],
        summary[SKIPPED_LOCK],
        elapsed,
        summary["sources_per_hour"],
    )
    return summary
