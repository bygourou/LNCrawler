import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any, ClassVar, Self, cast

import watchdog
from django.conf import settings
from django.core.management import call_command
from django.db import close_old_connections
from django.utils import timezone

from lncrawler_api.models import ScheduledTask
from lncrawler_api.services import llm_service

logger = logging.getLogger("lncrawler_api")

HOUR = 3600
DAY = 86400
WEEK = 604800

# A task's hang guard: its max_runtime plus the watchdog's own grace period,
# so a task that is merely slow is never killed — only one that stopped responding. Two
# hours covers every task that does not ask for more; the weekly ones may run for much
# longer.
DEFAULT_TASK_MAX_RUNTIME = 2 * HOUR
WEEKLY_TASK_MAX_RUNTIME = 6 * HOUR


def call_command_isolated(*args: str) -> None:
    """Run a management command in a child process.

    Heavy batch jobs (dense similarity matrices, embedding scans) peak at
    hundreds of MB; run in-process, that memory stays with this long-lived
    scheduler after the job ends. A child process gives it back to the OS.
    """
    subprocess.run(  # noqa: S603 -- argv is sys.executable + manage.py + internal command names, no shell
        [sys.executable, "manage.py", *args], cwd=settings.BASE_DIR, check=True
    )


def scheduler_enabled() -> bool:
    """Master switch for automatic maintenance tasks.

    Set SCHEDULER_ENABLED=False to keep the scheduler process running (so it
    still cleans up stale locks) while suppressing every registered task, e.g.
    so they can be triggered manually from the admin instead.
    """
    value = os.environ.get("SCHEDULER_ENABLED", "True").strip().lower()
    return value not in ("0", "false", "no", "off", "")


class DatabaseScheduler:
    """
    A database-backed scheduler that prevents multiple workers from executing
    the same task simultaneously using database-level locking.
    """

    _instance: ClassVar[DatabaseScheduler | None] = None
    _lock: ClassVar[threading.Lock] = threading.Lock()
    _initialized: bool

    def __new__(cls) -> Self:
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cast(Self, cls._instance)

    def __init__(self) -> None:
        if not self._initialized:
            self.registered_tasks: dict[str, Callable[[], None]] = {}
            # Hang guard per task: the task's own runtime budget, set by
            # register_task from the interval.
            self.task_max_runtime: dict[str, int] = {}
            self.running = False
            self.thread: threading.Thread | None = None
            self.worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"
            # The task whose lock the watchdog must release before it exits.
            self.current_task: ScheduledTask | None = None
            self.watchdog = watchdog.Watchdog(
                "scheduler", on_fire=self._release_hung_task_lock
            )
            self._initialized = True

    def register_task(
        self,
        interval: int,
        name: str | None = None,
        max_runtime: int | None = None,
    ) -> Callable[[Callable[[], None]], Callable[[], None]]:
        """Register a task to run at a specific interval (in seconds).

        ``max_runtime`` is the task's own budget; the watchdog kills the process when a
        task has run longer than it plus the watchdog's grace period. Defaults to
        two hours, six for a task that runs weekly.
        """

        def decorator(func: Callable[[], None]) -> Callable[[], None]:
            task_name = name or func.__name__  # ty: ignore[missing-attribute] -- registered callables are plain functions
            self.registered_tasks[task_name] = func
            self.task_max_runtime[task_name] = (
                max_runtime
                if max_runtime is not None
                else (
                    WEEKLY_TASK_MAX_RUNTIME
                    if interval >= WEEK
                    else DEFAULT_TASK_MAX_RUNTIME
                )
            )

            # Ensure the task exists in the database
            try:
                ScheduledTask.get_or_create_task(task_name, interval)
                logger.info(
                    f"Registered scheduled task: {task_name} (interval: {interval}s)"
                )
            except Exception as e:  # noqa: BLE001 -- registration runs at import time; a DB failure must not abort the import
                logger.error(f"Failed to register task {task_name}: {e!s}")

            return func

        return decorator

    def _release_hung_task_lock(self, late: list[tuple[str, str]]) -> None:
        """Clear the running task's lock before the watchdog exits.

        A killed task's lock would otherwise stay taken for the 30 minutes
        ``acquire_lock`` grants, and ``cleanup_stale_locks`` only reaps locks older than
        an hour: the retry after the restart would find it busy the whole time. Written
        as a bare ``update()``, not ``release_lock()``, because the watchdog must not
        touch a logging handler (the hung task may be holding it); the watchdog bounds
        this hook in time anyway.
        """
        task = self.current_task
        if task is None:
            return
        # This thread's own connection (Django's connections are thread-local), not the
        # hung loop's: it may have been closed for a while.
        close_old_connections()
        now = timezone.now()
        ScheduledTask.objects.filter(
            pk=task.pk, status="running", worker_id=task.worker_id
        ).update(
            status="failed",
            error_message="Watchdog: the task stopped responding; the scheduler restarted",
            locked_until=None,
            worker_id=None,
            next_run_at=now,
            updated_at=now,
        )

    def _remove_orphan_tasks(self) -> None:
        """Delete scheduler rows whose task is no longer registered.

        Removing a command leaves its ScheduledTask row behind; the loop only
        ever executes registered names, so those rows are dead weight.
        """
        deleted, _ = ScheduledTask.objects.exclude(
            name__in=self.registered_tasks.keys()
        ).delete()
        if deleted:
            logger.info("Removed %s orphaned scheduled task row(s)", deleted)

    def _run_task_loop(self) -> None:
        """Main loop that checks for and executes scheduled tasks."""
        logger.info(f"Scheduler worker {self.worker_id} started")
        self._remove_orphan_tasks()

        while self.running:
            try:
                # The loop is alive: the watchdog fires when this stops.
                self.watchdog.watch(
                    "loop", watchdog.MAX_SILENCE_SECONDS, "the scheduler loop"
                )
                # This is a plain background thread, so Django's per-request
                # connection cleanup never runs here. Revalidate the connection
                # each iteration: CONN_MAX_AGE closes it by age and a DB
                # restart/failover leaves a dead wrapper that would otherwise
                # raise "the connection is closed" forever.
                close_old_connections()

                # Clean up stale locks periodically
                ScheduledTask.cleanup_stale_locks()

                # Master switch: when disabled, keep the worker alive (stale-lock
                # cleanup above still runs) but never pick up a task.
                if not scheduler_enabled():
                    time.sleep(5)
                    continue

                # Check each registered task
                for task_name in self.registered_tasks:
                    if not self.running:
                        break

                    # Try to acquire lock on this task
                    task = ScheduledTask.acquire_lock(task_name, self.worker_id)

                    if task:
                        # We got the lock, execute the task
                        self._execute_task(task)

            except Exception:
                logger.exception("Error in scheduler main loop")

            # Sleep for a short while before checking again
            time.sleep(5)  # Check every 5 seconds

        logger.info(f"Scheduler worker {self.worker_id} stopped")

    def _execute_task(self, task: ScheduledTask) -> None:
        """Execute a specific task and handle the result."""
        task_function = self.registered_tasks.get(task.name)

        if not task_function:
            logger.error(f"Task function not found for '{task.name}'")
            task.release_lock(success=False, error_message="Task function not found")
            return

        logger.info(f"Executing task '{task.name}' (worker: {self.worker_id})")

        # The loop is blocked on purpose while the task runs, so the task's own budget is
        # what judges it, never the loop's ten minutes.
        max_runtime = self.task_max_runtime.get(task.name, DEFAULT_TASK_MAX_RUNTIME)
        self.current_task = task
        self.watchdog.release("loop")
        self.watchdog.watch(
            "task",
            max_runtime + watchdog.MAX_SILENCE_SECONDS,
            f"task '{task.name}'",
        )

        # Keep extending the lock while the task runs so another worker cannot
        # reclaim it and run the same task twice concurrently.
        heartbeat_stop = threading.Event()

        def _heartbeat_loop() -> None:
            while not heartbeat_stop.wait(300):
                close_old_connections()
                if not task.heartbeat():
                    logger.warning(
                        f"Task '{task.name}': lost lock while running, stopping heartbeat"
                    )
                    break

        heartbeat_thread = threading.Thread(
            target=_heartbeat_loop, name=f"heartbeat-{task.name}", daemon=True
        )
        heartbeat_thread.start()

        try:
            # Execute the task
            task_function()

            # Mark as successful
            task.release_lock(success=True)
            logger.info(f"Task '{task.name}' completed successfully")

        except Exception as e:
            error_msg = f"Task execution failed: {e!s}"
            logger.exception(f"Error executing task '{task.name}': {error_msg}")
            task.release_lock(success=False, error_message=error_msg)
        finally:
            heartbeat_stop.set()
            self.current_task = None
            self.watchdog.release("task")
            self.watchdog.watch(
                "loop", watchdog.MAX_SILENCE_SECONDS, "the scheduler loop"
            )

    def start(self) -> None:
        """Start the scheduler."""
        if not self.running:
            logger.info(f"Starting database scheduler (worker: {self.worker_id})...")
            self.running = True
            self.thread = threading.Thread(
                target=self._run_task_loop, name=f"DatabaseScheduler-{self.worker_id}"
            )
            self.thread.daemon = True
            self.thread.start()
            # Hang guard for the loop and its task: exits the process, and
            # `restart: unless-stopped` brings the scheduler container back.
            self.watchdog.start()
            logger.info("Database scheduler started")
        else:
            logger.info("Database scheduler is already running")

    def stop(self) -> None:
        """Stop the scheduler."""
        if self.running:
            logger.info("Stopping database scheduler...")
            self.running = False
            if self.thread:
                self.thread.join(timeout=10)
                self.thread = None
            self.watchdog.stop()
            logger.info("Database scheduler stopped")


# Get the singleton scheduler instance
scheduler = DatabaseScheduler()


def _run_job(start: str, done: str, failed: str, run: Callable[[], Any]) -> None:
    """Log ``start``, call ``run``, then log ``done``.

    An exception is logged as ``failed`` (formatted with ``error``) with its
    traceback, then re-raised so the task is marked as failed.
    """
    logger.info(start)
    try:
        run()
        logger.info(done)
    except Exception:
        logger.exception(failed.replace(": {error}", "").replace("{error}", ""))
        raise


# Rebuild novel recommendations weekly (heavy O(N^2)-ish sweep; weekly is plenty).
@scheduler.register_task(interval=WEEK, name="calculate_similarities")  # 7 days
def calculate_novel_similarities() -> None:
    """Run the calculate_similarities command to update novel recommendations weekly."""
    _run_job(
        "Starting weekly novel similarity calculation...",
        "Weekly novel similarity calculation completed successfully",
        "Error in weekly novel similarity calculation: {error}",
        lambda: call_command_isolated("calculate_similarities"),
    )


# Rebuild the cross-source duplicate queue weekly, after similarities so the
# text signal is fresh. It only queues; the LLM judge below may merge.
@scheduler.register_task(interval=WEEK, name="find_merge_candidates")  # 7 days
def find_merge_candidates_task() -> None:
    _run_job(
        "Scanning for duplicate novel candidates...",
        "Duplicate novel scan completed successfully",
        "Error scanning for duplicate novels: {error}",
        lambda: call_command_isolated("find_merge_candidates"),
    )


# Drain the candidate queue (services/llm_tasks.py): every LLM workflow takes turns,
# paced by the provider's per-minute and daily limits (llm_service.can_afford), so a
# tick stays short. Only when an LLM is configured.
@scheduler.register_task(interval=60, name="run_llm_queue")
def run_llm_queue_task() -> None:
    if not llm_service.is_configured():
        return  # zero-LLM fallback: review queues still work, nothing is sent.
    _run_job(
        "Running LLM queue...",
        "LLM queue run completed",
        "Error running LLM queue: {error}",
        lambda: call_command("run_llm"),
    )


# Rebuild tag merge clusters daily: embeds new tags and groups likely duplicates.
# Unchanged groups are skipped by signature, so a re-run only adds new work.
@scheduler.register_task(interval=DAY, name="find_tag_merge_candidates")  # daily
def find_tag_merge_candidates_task() -> None:
    _run_job(
        "Scanning for duplicate tag candidates...",
        "Duplicate tag scan completed successfully",
        "Error scanning for duplicate tags: {error}",
        lambda: call_command_isolated("find_tag_merge_candidates"),
    )


# Find duplicate author names daily: merges normalized and mixed-script matches,
# queues cross-source pairs for the LLM judge. Re-runs skip known pairs by signature.
@scheduler.register_task(interval=DAY, name="find_author_candidates")  # daily
def find_author_candidates_task() -> None:
    _run_job(
        "Scanning for duplicate author candidates...",
        "Duplicate author scan completed successfully",
        "Error scanning for duplicate authors: {error}",
        lambda: call_command_isolated("find_author_candidates"),
    )


# Queue non-adult tags for the R18 classifier daily. A tag is queued once, whatever
# its verdict, so a run only picks up tags created since the last one.
@scheduler.register_task(interval=DAY, name="find_r18_candidates")  # daily
def find_r18_candidates_task() -> None:
    _run_job(
        "Queueing tags for the R18 classifier...",
        "R18 tag queueing completed successfully",
        "Error queueing tags for the R18 classifier: {error}",
        lambda: call_command_isolated("find_r18_candidates"),
    )


# Task to compress low traffic novels weekly.
# Guardrails live in the command itself: single-threaded 7z (-mmt=1), low CPU
# priority (nice), a pause between sources, and an id-batched scan. It targets
# cold novels only and is allowed to run for a long time.
@scheduler.register_task(interval=WEEK, name="compress_low_traffic")  # 7 days
def compress_low_traffic_novels() -> None:
    """Run the compress_low_traffic_novels command to compress novels with low weekly views."""
    # Bound each run so a cold catalogue can never turn the first execution
    # into a multi-day job; leftovers are picked up on the next weekly run.
    _run_job(
        "Starting compression of low traffic novels...",
        "Compression of low traffic novels completed successfully",
        "Error in compression task: {error}",
        lambda: call_command("compress_low_traffic_novels", max_sources=500),
    )


# Roll daily view buckets older than the retention window into weekly buckets.
# Daily granularity only matters for the rolling 7-day display; older history
# is kept as one row per ISO week so the table doesn't grow forever.
@scheduler.register_task(interval=WEEK, name="consolidate_source_views")  # 7 days
def consolidate_source_views() -> None:
    """Run the consolidate_source_views command to roll old daily views into weekly buckets."""
    _run_job(
        "Starting consolidation of old daily view buckets...",
        "Daily view bucket consolidation completed successfully",
        "Error consolidating daily view buckets: {error}",
        lambda: call_command("consolidate_source_views"),
    )


# The library's single prune task: prune phases 0-2 (unregistered folders, orphan
# novels, empty sources) and then Purge v2, which evaluates every source and, with
# the kill-switch on, carries its delete decisions out.
# One task, one name: this one. The destructive half is the `--apply` of `purge_library`; the
# phases keep their own command, bounded by --limit so a 40k-novel pass spreads over many runs.
@scheduler.register_task(interval=600, name="prune_library")
def prune_library_task() -> None:
    # The permanent operator kill-switch. Off, nothing is deleted and no folder moves:
    # phases 0-2 are skipped outright and Purge v2 only writes its decision table, so the
    # owner's spot-check still has a report during a report week.
    apply = os.getenv("LNCRAWL_PRUNE_APPLY", "1").lower() not in ("0", "false", "no")
    from lncrawler_api.services.novel_deletion import sweep_stale_quarantine

    def run() -> None:
        if apply:
            sweep_stale_quarantine()
            call_command("prune_library", apply=True, limit=200)
        call_command("purge_library", **({"apply": True} if apply else {}))

    _run_job(
        "Pruning library (bounded batch, then Purge v2)...",
        "Library prune batch completed",
        "Error pruning library: {error}",
        run,
    )


# Trim terminal Job rows so a continuously running harvest feeder cannot grow
# the job table without bound. Keeps jobs still referenced by queued candidates.
@scheduler.register_task(interval=DAY, name="prune_jobs")  # daily
def prune_jobs_task() -> None:
    _run_job(
        "Pruning old finished jobs...",
        "Old job prune completed",
        "Error pruning old jobs: {error}",
        lambda: call_command("prune_jobs"),
    )


@scheduler.register_task(interval=DAY, name="prune_epub_cache")  # daily
def prune_epub_cache_task() -> None:
    _run_job(
        "Pruning expired EPUB cache files...",
        "EPUB cache prune completed",
        "Error pruning EPUB cache: {error}",
        lambda: call_command("prune_epub_cache"),
    )


# The daily live check: one `verify --live` per source of
# sources/live_check.txt, its scorecards and a one-screen summary in
# reports/live-check/<date>/. Registered hourly, not daily: the scheduler has no
# "at 06:00" primitive and a daily interval drifts by the run's own length.
# The task is a no-op before 06:00 (local time) and
# once today's summary exists, so a failed run is retried on the next tick and a
# completed one never is. The list itself is regenerated monthly by hand (it is a
# committed file; see the command's docstring). The 6 h budget covers a slow morning
# over ~130 sources; a gate failure exits non-zero and fails the task.
@scheduler.register_task(interval=HOUR, name="live_check", max_runtime=6 * HOUR)
def live_check_task() -> None:
    from lncrawler_api.management.commands.live_check import (
        LIVE_CHECK_HOUR,
        default_reports_dir,
        summary_path,
    )

    now = timezone.localtime()
    if now.hour < LIVE_CHECK_HOUR:
        return
    if summary_path(default_reports_dir(), now.date()).exists():
        return
    _run_job(
        "Starting daily live check...",
        "Daily live check completed",
        "Error in daily live check: {error}",
        lambda: call_command_isolated("live_check"),
    )


# Keep the catalog caches of sources with a warm_catalog() warm, so a user search
# never waits on a cold build. Each source rebuilds only when its cache is stale,
# so a run against a warm cache is cheap.
# 6 h budget: the first cold run warms every source, which can outlast the 2 h
# default even though the task runs twice a day rather than weekly.
@scheduler.register_task(
    interval=12 * HOUR, name="warm_catalogs", max_runtime=6 * HOUR
)  # 12 hours
def warm_catalogs_task() -> None:
    _run_job(
        "Warming source catalog caches...",
        "Source catalog cache warm completed",
        "Error warming source catalog caches: {error}",
        lambda: call_command_isolated("warm_catalogs"),
    )


# Refresh the projected ranking columns that search sorts read, and the tag/author novel counts
# that autocomplete reads. Set-based UPDATEs; only rows whose values changed are written, so
# frequent runs are cheap.
@scheduler.register_task(interval=300, name="refresh_novel_rankings")  # 5 minutes
def refresh_novel_rankings_task() -> None:
    from lncrawler_api.services.novel_rankings import (
        refresh_name_counts,
        refresh_novel_rankings,
    )

    logger.info("Refreshing novel ranking projections...")
    try:
        updated = refresh_novel_rankings()
        name_counts = refresh_name_counts()
        logger.info(
            "Novel ranking refresh completed: %s row(s) updated, %s name count row(s) updated",
            updated,
            name_counts,
        )
    except Exception:
        logger.exception("Error refreshing novel rankings")
        raise  # Re-raise to mark task as failed


# Make each novel's slug and folder follow its canonical source (services/novel_naming.py). At most 5
# folder renames per run.
@scheduler.register_task(interval=300, name="sync_novel_naming")  # 5 minutes
def sync_novel_naming_task() -> None:
    from lncrawler_api.services.novel_naming import (
        DEFAULT_RENAME_LIMIT,
        sync_novel_naming,
    )

    _run_job(
        "Syncing novel names and folders...",
        "Novel name and folder sync completed",
        "Error syncing novel names and folders: {error}",
        lambda: sync_novel_naming(limit=DEFAULT_RENAME_LIMIT),
    )


# Safety net for the stored chapter stats (services/chapter_stats.py): the writers
# refresh the sources they change, this catches a write path that does not. Batched
# and skip_locked, so it never waits on an import that is refreshing its own source.
@scheduler.register_task(interval=HOUR, name="refresh_chapter_stats")  # hourly
def refresh_chapter_stats_task() -> None:
    from lncrawler_api.services.chapter_stats import refresh_chapter_stats

    logger.info("Refreshing chapter stats...")
    try:
        updated = refresh_chapter_stats(skip_locked=True)
        logger.info("Chapter stats refresh completed: %s row(s) updated", updated)
    except Exception:
        logger.exception("Error refreshing chapter stats")
        raise  # Re-raise to mark task as failed


# Hourly repair of the adult flags. The writes refresh what they touch synchronously; this repairs the drift
# a write missed. Novels first (novel-only drift), then the sources (refresh_adult also refreshes the novels
# it changes, which it does not report), then every novel once more for convergence. A non-zero count means
# a write path skipped its refresh.
@scheduler.register_task(interval=HOUR, name="reconcile_novel_adult")  # hourly
def reconcile_novel_adult_task() -> None:
    from lncrawler_api.models.sources_models import refresh_adult, refresh_novel_adult

    logger.info("Reconciling adult flags...")
    try:
        novels_before = refresh_novel_adult()
        flagged, cleared = refresh_adult()
        novels_after = refresh_novel_adult()
        if novels_before or flagged or cleared or novels_after:
            logger.warning(
                "Adult flags reconciled: %s novel(s) corrected, %s source(s) flagged, %s cleared, "
                "%s novel(s) corrected after the sources",
                novels_before,
                flagged,
                cleared,
                novels_after,
            )
        else:
            logger.info("Adult flags reconciled: nothing to correct")
    except Exception:
        logger.exception("Error reconciling novel adult flags")
        raise  # Re-raise to mark task as failed


# The one background runner: the fingerprint backfill, one
# source at a time with a pause between them. It self-limits to ~10 minutes per run
# and returns; the 2 h max_runtime is only the watchdog's hang guard (the default,
# passed explicitly so the budget is visible here), never a per-source budget.
@scheduler.register_task(
    interval=60, name="background_runner", max_runtime=DEFAULT_TASK_MAX_RUNTIME
)
def background_runner_task() -> None:
    from lncrawler_api.services.background_runner import run_background_runner

    _run_job(
        "Running background fingerprint backfill...",
        "Background fingerprint backfill completed",
        "Error in background fingerprint backfill: {error}",
        lambda: run_background_runner(),
    )


def start_scheduler() -> None:
    """Start the scheduler if it's not already running."""
    if not scheduler.running:
        scheduler.start()
