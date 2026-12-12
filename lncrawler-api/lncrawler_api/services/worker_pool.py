"""Warm workers: one process runs several jobs before it is replaced.

A warm worker keeps the process and bounds the leak
instead: it exits after ``MAX_JOBS`` jobs (50), or as soon as its RSS no longer fits its share
of the container's memory budget,
``(memory_limit - MEMORY_RESERVE_MB) / CRAWLER_CONCURRENCY``, whichever comes first; the
supervisor then starts a new one.

The claim stays where it was. A warm worker claims its own jobs, one at a time, with
``crawler_supervisor.CLAIM_SQL``, so the per-host rule and the claim advisory lock are
untouched, and an idle worker claiming *is* the fair share: a worker holds at most one job, so
there are no slots inside a process to over-claim.

Two consequences of the process now outliving its job, stated where they are decided:

* an exception from a job is caught here: the job is requeued or failed through the
  supervisor's ``FAIL_JOB_SQL`` (the same rules as a crashed job process), and the worker
  takes the next job. A worker killed outright (OOM, ``kill -9``, ``docker stop``) leaves its
  job to the lease, which requeues it after ``LEASE_SECONDS`` without spending a retry
  -- slower than the supervisor's immediate requeue, and cheaper on ``MAX_RETRIES``;
* the lease's renewing thread is started once, for the whole life of the worker, and is told
  which job is running (``LeaseRenewal``); between jobs it has nothing to renew.

The memory limit is the container's cgroup v2 limit, read from ``/sys/fs/cgroup/memory.max``.
``CRAWLER_MEM_LIMIT`` cannot be used: it is a compose interpolation string ("2g") consumed by
``mem_limit`` and is not exported to the container. When the file is missing (no cgroup v2: a
bare process, a test) or holds ``max`` (no limit), there is no budget to divide: the RSS rule
is off, the 50-job rule is the only exit, and the worker says so in its log.

The RSS measured is this process's own (``read_rss_mb`` below). Chromium is a child, but
it is closed after every job, so it is not carried across jobs either.

Nothing in this module runs on import: importing it opens no connection, starts no thread and
reads no cgroup file. Constructing a ``WarmWorker`` also does none of those; ``run()`` is the
only entry point, it is reached only through ``manage.py run_crawler_job --worker`` (which the
command refuses to run without the flag), and only ``crawler_supervisor.Supervisor`` passes
that flag. So no test, management command or ``AppConfig`` can start a claim loop by accident.
"""

import logging
import os
import threading
import time

import crawler_supervisor
import job_lease
import loop_backoff
import psycopg
from django.db import close_old_connections, connections

logger = logging.getLogger("lncrawler_api")

# Exit rule 1: a warm worker is replaced after this many jobs.
MAX_JOBS = 50

# Reserved for the worker's own overhead, out of its container's limit.
MEMORY_RESERVE_MB = 256

# The container's cgroup v2 memory limit: an integer in bytes, or "max" for no limit.
CGROUP_MEMORY_MAX = "/sys/fs/cgroup/memory.max"

# Why a worker exited. Clean exits, both of them: the supervisor starts a new worker.
EXIT_JOBS = "jobs"
EXIT_MEMORY = "memory"


def read_rss_mb():
    """Resident set size of this process in MB, or None when /proc is unavailable."""
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except OSError, ValueError, IndexError:
        pass
    return None


_UNREAD = object()


def read_memory_limit_mb(path=CGROUP_MEMORY_MAX):
    """The container's memory limit in MB, or None when it has none we can read.

    None means "no budget to divide", not an error: the cgroup file is absent outside a
    cgroup v2 container and holds ``max`` in a container with no limit.
    """
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            raw = handle.read().strip()
    except OSError:
        return None
    if not raw or raw == "max":
        return None
    try:
        limit = int(raw)
    except ValueError:
        logger.warning("Unreadable %s=%r; no RSS exit rule", path, raw)
        return None
    if limit <= 0:
        return None
    return limit // (1024 * 1024)


def rss_threshold_mb(memory_limit_mb, concurrency, reserve_mb=MEMORY_RESERVE_MB):
    """The RSS above which one worker exits: its share of the container's budget."""
    if memory_limit_mb is None:
        return None
    slots = max(1, int(concurrency or 1))
    return max(0.0, (memory_limit_mb - reserve_mb) / slots)


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except TypeError, ValueError:
        return default


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except TypeError, ValueError:
        return default


def claim_connection():
    """An autocommit connection for claiming.

    Django's own connection would do, but the claim runs one autocommit transaction per turn
    with the SQL of the Django-free supervisor.
    """
    params = connections["default"].get_connection_params()
    keys = ("dbname", "user", "password", "host", "port")
    return psycopg.connect(
        **{key: params[key] for key in keys if params.get(key) is not None},
        autocommit=True,
    )


def close_job_connections() -> None:
    """Drop the connections a job opened, so the next job opens its own.

    What a per-job process got for free. The renewing thread reconnects on its next beat.
    """
    connections.close_all()


def _renew_lease(job_id, attempt, seconds):
    """Renew on a connection of the renewal thread's own (a thread gets no request cleanup)."""
    from . import job_lease as lease_service

    close_old_connections()
    return lease_service.renew(job_id, attempt, seconds)


class LeaseRenewal:
    """One renewal thread for the whole life of the worker.

    A thread per job would need starting and stopping 50 times and would leave the previous
    job's stop event behind; this one is told which job is running and renews whatever it is
    pointing at, or nothing between jobs. A job that is no longer the attempt we are running
    (it was reclaimed) stops being renewed: our writes are fenced from that moment.
    """

    def __init__(
        self,
        renew=None,
        every=job_lease.RENEW_EVERY_SECONDS,
        seconds=job_lease.LEASE_SECONDS,
    ) -> None:
        self.renew = renew or _renew_lease
        self.every = every
        self.seconds = seconds
        self._target = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def set_job(self, job_id, attempt) -> None:
        with self._lock:
            self._target = (job_id, attempt)

    def clear_job(self) -> None:
        with self._lock:
            self._target = None

    def current(self):
        with self._lock:
            return self._target

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name="job-lease-renewal", daemon=True
            )
            self._thread.start()
        return self

    def stop(self, timeout=5) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            target = self.current()
            if target is None:
                continue
            try:
                if not self.renew(target[0], target[1], self.seconds):
                    logger.warning(
                        "Job %s is no longer attempt %s (it was reclaimed): "
                        "stopping the lease renewal for it",
                        target[0],
                        target[1],
                    )
                    self.clear_job()
            except Exception:
                logger.exception("Lease renewal failed; retrying at the next beat")
        # The handler is thread-local, so this closes only this thread's connection.
        connections.close_all()


class WarmWorker:
    """Claim and run jobs in this process until an exit rule fires.

    ``run_job(job_id, job_type, payload, attempt)`` runs one claimed job -- in production the
    command's ``run_job``, which closes the shared browser and writes the health of a download
    job however the job ends. Everything else is injectable so the loop can be driven without
    Postgres, a job, or a real cgroup.
    """

    def __init__(
        self,
        run_job,
        *,
        claim=None,
        release_failed=None,
        connect=None,
        concurrency=None,
        max_jobs=None,
        rss_mb=None,
        cgroup_path=None,
        memory_limit_mb=_UNREAD,
        poll=None,
        sleep=None,
        between_jobs=None,
        renewal=None,
    ) -> None:
        self.run_job = run_job
        self.claim = claim or crawler_supervisor.claim
        self.release_failed = release_failed or crawler_supervisor.release_failed_job
        self.connect = connect or claim_connection
        self.concurrency = (
            concurrency
            if concurrency is not None
            else _env_int("CRAWLER_CONCURRENCY", 1)
        )
        # Read at construction, so a caller (a test) can cap the count without an env var.
        self.max_jobs = MAX_JOBS if max_jobs is None else int(max_jobs)
        self.rss_reader = read_rss_mb if rss_mb is None else rss_mb
        self.cgroup_path = CGROUP_MEMORY_MAX if cgroup_path is None else cgroup_path
        self._memory_limit = memory_limit_mb
        self.poll = _env_float("CRAWLER_POLL", 2.0) if poll is None else float(poll)
        self.sleep = time.sleep if sleep is None else sleep
        self.between_jobs = (
            close_job_connections if between_jobs is None else between_jobs
        )
        self.renewal = LeaseRenewal() if renewal is None else renewal
        self.backoff = loop_backoff.Backoff(self.poll)
        self.conn = None
        self.jobs = 0

    # -- the two exit rules -------------------------------------------------------------

    def memory_limit_mb(self):
        """The container's limit, read once from the cgroup file (None: no limit)."""
        if self._memory_limit is _UNREAD:
            self._memory_limit = read_memory_limit_mb(self.cgroup_path)
        return self._memory_limit

    def threshold_mb(self):
        """The RSS above which this worker exits, or None when there is no budget."""
        return rss_threshold_mb(self.memory_limit_mb(), self.concurrency)

    def rss_mb(self):
        try:
            return self.rss_reader()
        except Exception:
            logger.exception("Could not read this process's RSS; no RSS exit this turn")
            return None

    def exit_reason(self, jobs_done):
        """EXIT_JOBS, EXIT_MEMORY, or None -- asked *before* every claim (never after)."""
        if jobs_done >= self.max_jobs:
            return EXIT_JOBS
        threshold = self.threshold_mb()
        if threshold is None:
            return None
        rss = self.rss_mb()
        if rss is None:
            return None
        return EXIT_MEMORY if rss > threshold else None

    # -- the loop -----------------------------------------------------------------------

    def run(self):
        """Run jobs until an exit rule fires; returns ``(reason, jobs_run)``."""
        threshold = self.threshold_mb()
        if threshold is None:
            logger.warning(
                "No memory limit in %s (missing or 'max'): the RSS exit rule is off and a "
                "warm worker is replaced after %s job(s) only",
                self.cgroup_path,
                self.max_jobs,
            )
        else:
            logger.info(
                "Warm worker %s: exit after %s job(s) or above %.0f MB "
                "(limit %s MB - %s MB reserved, %s worker(s); rss now %s MB)",
                os.getpid(),
                self.max_jobs,
                threshold,
                self.memory_limit_mb(),
                MEMORY_RESERVE_MB,
                self.concurrency,
                self.rss_mb(),
            )
            if threshold <= 0:
                logger.warning(
                    "A limit of %s MB cannot hold %s worker(s) plus the %s MB reserve: "
                    "every job gets a new worker",
                    self.memory_limit_mb(),
                    self.concurrency,
                    MEMORY_RESERVE_MB,
                )
        self.renewal.start()
        try:
            while True:
                reason = self.exit_reason(self.jobs)
                if reason is not None:
                    logger.info(
                        "Warm worker %s exits after %s job(s): %s (rss %s MB, limit %s MB)",
                        os.getpid(),
                        self.jobs,
                        reason,
                        self.rss_mb(),
                        None if threshold is None else "{:.0f}".format(threshold),
                    )
                    return reason, self.jobs
                conn = self._ensure_conn()
                if conn is None:
                    self._sleep(failed=True)
                    continue
                try:
                    row = self.claim(conn)
                except Exception:
                    logger.exception("Claim failed; reconnecting")
                    self._drop_conn()
                    self._sleep(failed=True)
                    continue
                if row is None:
                    self.backoff.succeed()
                    self._sleep()
                    continue
                self.backoff.succeed()
                job_id, job_type, payload, attempt = row
                self.jobs += 1
                self._run_one(conn, job_id, job_type, payload, attempt)
        finally:
            self.renewal.stop()
            self._drop_conn()

    def _run_one(self, conn, job_id, job_type, payload, attempt) -> None:
        logger.info(
            "Worker %s running %s job %s (attempt %s)",
            os.getpid(),
            job_type,
            job_id,
            attempt,
        )
        self.renewal.set_job(job_id, attempt)
        try:
            self.run_job(job_id, job_type, payload, attempt)
        except Exception:
            # A job's error is the job's: this worker takes the next one (the alternative --
            # replacing the worker on every raise -- costs a process per failure and tells
            # the operator nothing more than this line).
            logger.exception(
                "Job %s raised; releasing it and taking the next one", job_id
            )
            try:
                status = self.release_failed(conn, job_id, attempt)
                if status is None:
                    logger.warning(
                        "Job %s moved on (attempt %s is stale); left alone",
                        job_id,
                        attempt,
                    )
                elif status == "failed":
                    logger.error("Job %s exhausted retries; marked failed", job_id)
            except Exception:
                logger.exception("Failed to release job %s after its error", job_id)
        finally:
            self.renewal.clear_job()
            try:
                self.between_jobs()
            except Exception:
                logger.debug("Closing the job's connections failed", exc_info=True)

    # -- connection and waiting ----------------------------------------------------------

    def _ensure_conn(self):
        if self.conn is not None and not self.conn.closed:
            return self.conn
        self._drop_conn()
        try:
            self.conn = self.connect()
        except Exception:
            logger.exception("DB connection for claiming failed")
            self.conn = None
        return self.conn

    def _drop_conn(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def _sleep(self, failed=False) -> None:
        """Wait the poll after a good turn, or the doubled backoff after a failed one."""
        if failed:
            delay = self.backoff.fail()
            logger.warning(
                "Claim loop error #%s; retrying in %ss", self.backoff.errors, delay
            )
        else:
            delay = self.backoff.succeed()
        self.sleep(delay)
