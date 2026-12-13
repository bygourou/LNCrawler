"""Background harvest feeder: discover novels, queue downloads, track results.

The feeder runs as a thread of the scheduler process (``manage.py run_scheduler``) and owns a
singleton PostgreSQL advisory lock. Each loop it:

1. reconciles queued candidates with their Job's terminal status,
2. runs a browse scan in a *short-lived subprocess* (``manage.py harvest_browse``)
   when the pending catalogue runs low, so lncrawl's memory is released on exit,
3. enqueues at most one download Job per non-muted source, up to
   ``HarvestConfig.max_concurrent`` concurrent harvest jobs.

Everything is controlled from the admin via the ``HarvestConfig`` singleton
(start/stop, mute sources, concurrency); the process itself is always up.
"""

import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, cast

from django.conf import settings
from django.db.models import Max
from django.utils import timezone
from loop_backoff import Backoff

from lncrawler_api.utils.lncrawler_paths import job_host, normalize_source_name

# ast-grep-ignore: logger-name -- harvest channel, routed to harvest.log by LOGGING
logger = logging.getLogger("lncrawler_api.harvest")


class _Backoff(Protocol):
    """loop_backoff.Backoff duck type (the package ships no stubs)."""

    def succeed(self) -> float: ...
    def fail(self) -> float: ...


if TYPE_CHECKING:
    from django.db.models import QuerySet

    from lncrawler_api.models import HarvestCandidate, HarvestConfig

HARVEST_QUERY_PREFIX = "harvest:"

# How long a scan wait pass lasts before it stamps another tick: short enough that a live
# scan keeps the watchdog happy, long enough not to spin.
SCAN_WAIT_SECONDS = 30


def harvest_query(source_name: str) -> str:
    return f"{HARVEST_QUERY_PREFIX}{source_name}"


def get_config() -> HarvestConfig:
    from lncrawler_api.models import HarvestConfig

    return HarvestConfig.get_solo()


def _active_source_names() -> set[str]:
    """Sources whose candidate is currently queued (i.e. a job is in flight)."""
    from lncrawler_api.models import HarvestCandidate

    return set(
        HarvestCandidate.objects.filter(
            status=HarvestCandidate.STATUS_QUEUED
        ).values_list("source_name", flat=True)
    )


def reconcile() -> int:
    """Sync queued candidates with their Job result. Returns rows touched."""
    from lncrawler_api.models import HarvestCandidate, Job

    queued = list(
        HarvestCandidate.objects.filter(status=HarvestCandidate.STATUS_QUEUED).exclude(
            job_id__isnull=True
        )
    )
    if not queued:
        return 0
    jobs = {
        str(job.id): job
        for job in Job.objects.filter(id__in=[c.job_id for c in queued])
    }
    touched = 0
    for candidate in queued:
        job = jobs.get(str(candidate.job_id))
        if job is None:
            # Job was pruned/removed; let it be retried.
            candidate.mark_pending()
        elif job.status == Job.STATUS_DOWNLOAD_COMPLETED:
            # output_slug is only written on a successful import, so an empty
            # slug means the novel never reached the library.
            if job.output_slug:
                candidate.mark_done()
            else:
                candidate.mark_failed()
        elif job.status == Job.STATUS_FAILED:
            candidate.mark_failed()
        else:
            continue  # still running
        touched += 1
    return touched


def pending_candidates(
    config: HarvestConfig | None = None,
) -> QuerySet[HarvestCandidate]:
    """Pending, non-muted candidates ordered oldest first."""
    from lncrawler_api.models import HarvestCandidate

    config = config or get_config()
    muted = list(config.muted_sources or [])
    return (
        HarvestCandidate.objects.filter(status=HarvestCandidate.STATUS_PENDING)
        .exclude(source_name__in=muted)
        .order_by("created_at")
    )


def _source_last_enqueued() -> dict[str, datetime]:
    """Most recent harvest Job time per source, so sources rotate by turn.

    Derived from existing Job rows (query = ``harvest:<source>``) instead of a
    new per-source column. ponytail: job retention can prune a source's history,
    which resets it to "never harvested" and jumps it to the front of the queue.
    """
    from lncrawler_api.models import Job

    rows = (
        Job.objects.filter(query__startswith=HARVEST_QUERY_PREFIX)
        .values("query")
        .annotate(last=Max("created_at"))
    )
    return {
        row["query"][len(HARVEST_QUERY_PREFIX) :]: row["last"]
        for row in rows
        if row["query"]
    }


def _paused_source_names() -> set[str]:
    """Sites whose health has paused them: harvest must not queue them.

    A user-requested job is untouched: it does not come through this feeder, and the claim
    never reads ``paused_until``.
    """
    from lncrawler_api.models import ExternalSource

    names: set[str] = set()
    rows = ExternalSource.objects.filter(paused_until__gt=timezone.now()).values_list(
        "source_name", "key"
    )
    for source_name, key in rows:
        names.add(normalize_source_name(source_name))
        if key:
            names.add(normalize_source_name(key))
    return names


def enqueue_ready(config: HarvestConfig | None = None) -> int:
    """Queue one download Job per idle source, up to the concurrency budget."""
    from lncrawler_api.models import HarvestCandidate, Job

    config = config or get_config()
    if not config.enabled:
        return 0

    # A queued candidate == an in-flight harvest job (mark_queued is set right
    # after the Job is created, and reconcile() clears it on terminal status).
    running = HarvestCandidate.objects.filter(
        status=HarvestCandidate.STATUS_QUEUED
    ).count()
    capacity = max(0, config.max_concurrent - running)
    if capacity <= 0:
        return 0

    # Oldest pending candidate per source. Round-robin is per *source*, so the
    # source's turn decides order, not the candidate's created_at (candidates
    # arrive clustered per source, which made the head source repeat forever).
    oldest: dict[str, HarvestCandidate] = {}
    for candidate in pending_candidates(config).iterator():
        oldest.setdefault(candidate.source_name, candidate)

    active_sources = _active_source_names()
    paused_sources = _paused_source_names()
    last_turn = _source_last_enqueued()
    ordered = sorted(
        (s for s in oldest if s not in active_sources),
        key=lambda s: (
            last_turn.get(s) is not None,
            last_turn.get(s) or timezone.now(),
        ),
    )

    enqueued = 0
    for source_name in ordered:
        if enqueued >= capacity:
            break
        if normalize_source_name(source_name) in paused_sources:
            continue  # health paused the site: no harvest job until `paused_until`
        candidate = oldest[source_name]
        job = Job.objects.create(
            status=Job.STATUS_CREATED,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            target_url=candidate.novel_url,
            # The site's name, for the one-running-job-per-host claim rule.
            host=job_host(candidate.novel_url),
            query=harvest_query(candidate.source_name),
        )
        candidate.mark_queued(job.id)
        enqueued += 1
    return enqueued


def should_scan(config: HarvestConfig) -> bool:
    """True when the pending catalogue is low and the cooldown has elapsed."""
    if not config.enabled:
        return False
    low = pending_candidates(config).count() <= config.max_concurrent
    if not low:
        return False
    cooldown = int(os.environ.get("HARVEST_REFRESH_SECONDS", "3600"))
    if config.last_harvest_at is None:
        return True
    return (timezone.now() - config.last_harvest_at).total_seconds() >= cooldown


def run_scan_subprocess(on_tick: Callable[[], None] | None = None) -> int:
    """Run one browse scan in a short-lived subprocess (memory isolation).

    A scan may legitimately run for up to ``HARVEST_SCAN_TIMEOUT`` (30 min by default),
    much longer than the scheduler watchdog's ten minutes of silence, so every wait pass
    stamps a tick: the watchdog must see the feeder alive while the scan runs, and the
    scan's own timeout is what bounds it.
    """
    cmd = [sys.executable, "manage.py", "harvest_browse"]
    env = dict(os.environ)
    # Force the tag even though the parent process is the scheduler, so the
    # scan's logs/issues are attributed to harvest.
    env["SERVICE_NAME"] = "harvest"
    timeout = int(os.environ.get("HARVEST_SCAN_TIMEOUT", "1800"))
    logger.info("Starting harvest scan subprocess: %s", " ".join(cmd))
    proc = subprocess.Popen(  # noqa: S603 -- fixed argv built above, no shell
        cmd,
        cwd=str(settings.BASE_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + timeout
    while True:
        try:
            # Retrying communicate() after a TimeoutExpired keeps the output: nothing is
            # lost by waiting in passes.
            stdout, stderr = proc.communicate(timeout=SCAN_WAIT_SECONDS)
            break
        except subprocess.TimeoutExpired:
            if on_tick is not None:
                on_tick()
            if time.monotonic() >= deadline:
                proc.kill()
                proc.communicate()
                logger.error("Harvest scan timed out after %ss", timeout)
                return -1
    if stdout:
        logger.info("Harvest scan output:\n%s", stdout.strip())
    if proc.returncode != 0:
        logger.error("Harvest scan failed (rc=%s): %s", proc.returncode, stderr.strip())
    return cast(int, proc.returncode)


def tick(
    config: HarvestConfig | None = None, on_tick: Callable[[], None] | None = None
) -> None:
    """One feeder iteration: reconcile results, scan if stale, enqueue jobs."""
    config = config or get_config()
    if not config.enabled:
        return

    touched = reconcile()
    if touched:
        logger.info("Harvest: reconciled %s candidate(s)", touched)

    if should_scan(config):
        # Same lock as the admin "Run scan now": never two scans at once.
        if not acquire_scan_lock():
            logger.info("Harvest: a scan is already running, skipping this one")
            return
        try:
            run_scan_subprocess(on_tick=on_tick)
        finally:
            release_scan_lock()
        # Record the attempt even when the scan failed, so a broken scan is
        # retried after the normal cooldown instead of every tick.
        config.refresh_from_db()
        config.last_harvest_at = timezone.now()
        config.save(update_fields=["last_harvest_at", "updated_at"])

    enqueued = enqueue_ready(config)
    if enqueued:
        logger.info("Harvest: queued %s download(s)", enqueued)


def run_feeder(
    stop_event: threading.Event,
    interval: int | None = None,
    on_tick: Callable[[], None] | None = None,
) -> None:
    """Feeder loop, run in a thread of the scheduler process (``run_scheduler``).

    ``stop_event`` is a ``threading.Event``; the loop exits promptly when set.
    ``on_tick`` is called once per iteration and during a long scan: it is the scheduler
    watchdog's only view of this thread.
    """
    if interval is None:
        try:
            interval = int(os.environ.get("HARVEST_INTERVAL", "20"))
        except TypeError, ValueError:
            interval = 20
    # A failing tick (DB down, scan crash) waits 20 s, then 40 s, ... up to the ceiling,
    # instead of retrying the same broken thing every interval.
    backoff: _Backoff = cast(_Backoff, Backoff(interval))
    logger.info("Harvest feeder started (interval=%ss)", interval)
    try:
        while not stop_event.is_set():
            if on_tick is not None:
                # Proof of life for the watchdog: stamped before the work, so a hung tick
                # is what gets noticed, not a slow one.
                on_tick()
            try:
                # Long-lived thread: no request cycle revalidates the connection, so
                # drop a dead/aged one here before touching the DB. Inside the try: a
                # reconnect that raises is a failed turn like any other.
                from django.db import close_old_connections

                close_old_connections()
                if not acquire_feeder_lock():
                    # Another feeder owns the lock. Wait instead of exiting, so
                    # a stray replica does not restart-loop under
                    # `restart: unless-stopped`.
                    delay = backoff.succeed()
                    logger.info("Harvest lock held elsewhere; retrying in %ss", delay)
                    stop_event.wait(delay)
                    continue
                try:
                    tick(on_tick=on_tick)
                finally:
                    release_feeder_lock()
            except Exception:
                # The feeder has no supervisor now that it runs inside the
                # scheduler, so any error (lock/DB failure included) must be
                # swallowed and retried next iteration rather than kill the
                # thread — which would silently disable harvest.
                delay = backoff.fail()
                logger.exception("Harvest feeder tick failed; retrying in %ss", delay)
            else:
                delay = backoff.succeed()
            stop_event.wait(delay)
    finally:
        from django.db import connection

        try:
            connection.close()
        except Exception:
            # The thread is ending; nothing above can catch this anymore, and an escaped
            # error here would replace the loop's own exit reason.
            logger.exception("Failed to close the harvest feeder connection")
        logger.info("Harvest feeder stopped")


def acquire_feeder_lock() -> bool:
    """Try to become the single feeder. Uses a session-level advisory lock."""
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(hashtext('lncrawler_harvest_feeder'))")
        return bool(cur.fetchone()[0])


def release_feeder_lock() -> None:
    from django.db import connection

    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_unlock(hashtext('lncrawler_harvest_feeder'))"
            )
    except Exception:
        # A lock that cannot be released is held until the connection closes, so the
        # next tick's reconnect frees it; the failure itself must never escape a
        # finally and kill the feeder.
        logger.exception("Failed to release the harvest feeder lock")


def acquire_scan_lock() -> bool:
    """Try to become the only manual scan across all API workers. Session-level advisory lock."""
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(hashtext('lncrawler_harvest_scan'))")
        return bool(cur.fetchone()[0])


def release_scan_lock() -> None:
    from django.db import connection

    try:
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(hashtext('lncrawler_harvest_scan'))")
    except Exception:
        # Same as above: a failed unlock must never be raised out of the finally that
        # guards the scan.
        logger.exception("Failed to release the harvest scan lock")
