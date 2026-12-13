import logging
import os
import sys
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

logger = logging.getLogger(__name__)


def _apply_memory_limit() -> None:
    """Optionally cap this process's address space.

    Off by default: RLIMIT_AS also applies to Playwright's Chromium child, which
    reserves large virtual mappings, so a too-low limit breaks browser fallbacks.
    Set CRAWLER_JOB_MEM_LIMIT_MB (e.g. 768) to enable a hard cap per worker.
    """
    limit_mb = int(os.environ.get("CRAWLER_JOB_MEM_LIMIT_MB", "0") or "0")
    if limit_mb <= 0:
        return
    try:
        import resource

        limit = limit_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except ImportError, ValueError, OSError:
        pass


def _close_shared_browser() -> None:
    """Close the process-wide Playwright browser, if this process launched one.

    ``os._exit`` below skips every ``finally`` and destroys the interpreter without asking
    Playwright to stop: Chromium would be left running as an orphan, so it is closed here,
    explicitly, before the exit. Between jobs, the same call is what keeps one job's browser
    from outliving it in a warm worker.
    """
    try:
        from lncrawl.templates.browser.shared import close_shared_browser
    except Exception:  # noqa: BLE001 -- lncrawl was never loaded (or is not installed): nothing to close
        return
    close_shared_browser()


def run_job(
    job_id: str, job_type: str, payload: str, attempt: int | None = None
) -> None:
    """Run one claimed job in this process, and do everything a job owes on its way out.

    Used both by the warm worker (several jobs per process) and by the single-job
    invocation, so the per-job cleanup cannot drift between them: the site's health counters
    are written after the job row is final, the shared browser is closed, and a
    search job leaves through ``os._exit(0)``, which skips the ``finally`` blocks of
    the sources it left running in executor threads.
    """
    from lncrawler_api.models import Job
    from lncrawler_api.services import job_lease
    from lncrawler_api.services.downloader_service import DownloaderService

    if attempt is not None:
        # The attempt the supervisor claimed this job with, not a re-read of the row: a
        # re-read by the zombie of a reclaimed job would fence against the live attempt.
        job_lease.pin(attempt)

    is_download = job_type == Job.JOB_TYPE_DOWNLOAD
    try:
        DownloaderService.run_job(job_id, job_type, payload)
    finally:
        # The end of every download job is where the site's health counters are written.
        # A failure to write them must not change the job's result.
        if is_download:
            try:
                from lncrawler_api.services.source_health import finish_download_job

                finish_download_job(job_id, attempt)
            except Exception:
                logger.exception("Could not record the health of job %s", job_id)

        _close_shared_browser()

        if job_type not in (Job.JOB_TYPE_DOWNLOAD, Job.JOB_TYPE_EPUB):
            # Sources cut off at the search deadline keep running in executor
            # threads, which a normal exit joins; skip that so the slot and
            # memory are freed as soon as the results are saved. The browser is
            # already closed above, because this exit skips `finally` blocks.
            from django.db import connections

            connections.close_all()
            logging.shutdown()
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(0)


class Command(BaseCommand):
    help = (
        "With --worker: a warm crawler worker that claims jobs from the queue "
        "and runs them one after another in this process, then exits after 50 jobs or when "
        "its RSS outgrows its share of the container's memory. With a job id, job type and "
        "payload: run that one already-claimed job and exit. Both reuse "
        "DownloaderService.run_job unchanged."
    )
    requires_system_checks = ()

    def add_arguments(self, parser: CommandParser) -> None:
        # Both are optional so that `--worker` alone can start the loop; a job id without its
        # type, or `--worker` with a job, is refused in handle().
        parser.add_argument("job_id", nargs="?")
        parser.add_argument("job_type", nargs="?")
        parser.add_argument("payload", nargs="?", default="")
        parser.add_argument(
            "--worker",
            action="store_true",
            help=(
                "run the warm worker loop (the crawler supervisor's entry point); "
                "takes no job"
            ),
        )

    def handle(self, *args: str, **options: Any) -> None:
        _apply_memory_limit()
        job_id = options.get("job_id")
        if options.get("worker"):
            if job_id:
                raise CommandError("--worker runs the claim loop; it takes no job id")
            return self._run_worker()

        if not job_id:
            # The loop is opt-in, and this is what keeps it out of everything else: a command
            # started without a job and without --worker refuses instead of claiming, so no
            # caller (a test included) can start a worker against a database by accident.
            raise CommandError(
                "a job id is needed, or --worker to run the warm worker loop"
            )

        job_type = options.get("job_type")
        if not job_type:
            raise CommandError("a job id needs its job type")
        attempt = self._renew_this_job(job_id)
        return run_job(job_id, job_type, options.get("payload") or "", attempt)

    def _renew_this_job(self, job_id: str) -> int | None:
        """Take the lease of the one job this process runs, and return its attempt."""
        from lncrawler_api.services import job_lease

        attempt = job_lease.current_attempt(job_id)
        if attempt is not None:
            job_lease.start_renewal(job_id, attempt)
        return attempt

    def _run_worker(self) -> None:
        """Warm worker: claim, run, clean up, again -- until one of the exit rules fires.

        The only call path into a claim loop: ``crawler_supervisor.Supervisor._spawn_worker``
        runs ``manage.py run_crawler_job --worker`` (no job), and this is what it reaches.
        Nothing else constructs a ``WarmWorker`` -- not at import, not a singleton, not an
        ``AppConfig.ready`` -- and constructing one opens no connection and starts no thread;
        the loop and its lease-renewal thread start here, in ``WarmWorker.run``.
        """
        from lncrawler_api.services.worker_pool import WarmWorker

        worker = WarmWorker(run_job)
        reason, jobs = worker.run()
        logger.info(
            "Warm worker %s stopped after %s job(s) (%s); the supervisor starts a new one",
            os.getpid(),
            jobs,
            reason,
        )
