#!/usr/bin/env python
"""Lightweight crawler worker supervisor (no Django imports).

Runs as the long-lived process of each crawler container. It stays tiny (~18MB)
because it never imports Django or lncrawl: it keeps ``CRAWLER_CONCURRENCY``
**warm workers** (``manage.py run_crawler_job --worker``) running, and starts a new
one whenever one exits. A warm worker claims and runs jobs itself, one
at a time, and exits after 50 jobs or when its RSS outgrows its share of the
container's memory (``lncrawler_api/services/worker_pool.py``),
which is what a per-job process used to give for free. The claim stays here as SQL
(``CLAIM_SQL``), so the per-host rule and its advisory lock are unchanged.

A running job is held by a lease (``Job.lease_until``), not by its row
status: the claim sets it, the worker renews it every minute, and a job whose lease
has expired is put back in the queue without spending a retry. A hung supervisor is
restarted by its own watchdog thread, not by a row an admin page reads.

A poll turn that fails (DB unreachable, a worker that cannot be started) waits
``CRAWLER_POLL`` and doubles per consecutive failure, up to 300 s (``loop_backoff``);
the first good turn resets it. A turn with nothing to do is a good turn: it
waits the plain poll.

Env: POSTGRES_* (connection), CRAWLER_CONCURRENCY (warm workers, default 1),
CRAWLER_POLL (seconds, default 2), CRAWLER_REQUEUE_EVERY (seconds, default 300). The
workers read CRAWLER_CONCURRENCY too, for their RSS share.

Self-check: ``python crawler_supervisor.py --self-check`` (needs the DB; rolls
back its transaction).
"""

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from typing import Any
from uuid import UUID

import job_lease
import loop_backoff
import psycopg
import watchdog

log = logging.getLogger("crawler_supervisor")

TABLE = "lncrawler_api_job"

# The claim's transaction-scoped lock: at most one running download job per host.
# `CLAIM_SQL` alone cannot enforce that, because two supervisors' NOT EXISTS checks run
# before either claim commits and do not see each other; the lock serializes the claims so
# the second one reads the state the first one committed. "LNCL".
CLAIM_LOCK_KEY = 0x4C4E434C

# A crashed or stalled job is requeued at most this many times before it is
# marked failed, so a permanently broken job cannot loop forever. A job whose lease
# expired is not a crash: that requeue does not spend this budget.
MAX_RETRIES = 1

# How long a claim holds a job without a renew; the job process renews it
# five times over that window.
LEASE_SECONDS = job_lease.LEASE_SECONDS

# Claim the oldest queued job that no other running job of the same host blocks. FOR
# UPDATE SKIP LOCKED lets several supervisors claim concurrently without a lost-race retry
# loop. User/foreground jobs are preferred over background harvest jobs (query 'harvest:%')
# and verify sweep jobs (job_type 'verify', whose payload rides in `query` as JSON);
# the COALESCE keeps NULL-query rows (manual/test jobs) in the foreground bucket.
# Download and epub jobs are all long-running builds, so they claim as
# 'downloading' (epub jobs carry their key in `query`, which the payload
# CASE below returns through the ELSE branch).
#
# One running download job per host: a queued job whose host already has a `searching`
# or `downloading` job is skipped, but one further down the queue may be claimed instead.
# Search and epub jobs have host NULL and are exempt (search fans out, the others do
# not fetch). This rule must run under CLAIM_LOCK_KEY (see `claim`) to see a concurrent
# claim; the statement itself stays usable on its own because it is the same predicate.
#
# The claim also takes the lease and bumps `attempt`: the job process renews the lease
# and fences its writes on the attempt, so the zombie of a lease-reclaimed job (a machine
# freeze that resumes later) cannot clobber the live attempt's row.
CLAIM_SQL = (
    """.replace("__TABLE__", TABLE).replace("__LEASE_SECONDS__", str(LEASE_SECONDS)).replace("__MAX_RETRIES__", str(MAX_RETRIES))
WITH next AS (
    SELECT job.id FROM __TABLE__ AS job
    WHERE job.status = 'created'
      AND (
          job.host IS NULL
          OR NOT EXISTS (
              SELECT 1 FROM __TABLE__ AS running
              WHERE running.host = job.host
                AND running.status IN ('searching', 'downloading')
          )
      )
    ORDER BY ((COALESCE(job.query, '') LIKE 'harvest:%') OR job.job_type = 'verify'), job.created_at
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
UPDATE __TABLE__ AS job
SET status = CASE WHEN job.job_type IN ('download', 'epub') THEN 'downloading' ELSE 'searching' END,
    lease_until = now() + make_interval(secs => __LEASE_SECONDS__),
    attempt = job.attempt + 1,
    updated_at = now()
FROM next
WHERE job.id = next.id
RETURNING job.id, job.job_type,
    CASE WHEN job.job_type = 'download'
         THEN COALESCE(job.target_url, '')
         ELSE COALESCE(job.query, '') END,
    job.attempt
""".replace("__TABLE__", TABLE)
    .replace("__LEASE_SECONDS__", str(LEASE_SECONDS))
    .replace("__MAX_RETRIES__", str(MAX_RETRIES))
)

# Reap jobs whose lease expired: whichever process held them is gone (a restart, a hang,
# a kill -9). Keyed on the lease, not on updated_at, so a job that is merely slow is left
# alone as long as its process keeps renewing.
#
# A lease-reap is not a failure: retry_count is untouched, so a routine restart cannot
# spend the MAX_RETRIES budget and permanently fail a healthy job. A row with
# no lease at all was claimed by the previous version of this supervisor, which did not
# take one: it is treated as expired so such a row cannot stay running forever.
#
# A requeued job is queued, not running: novel_id is cleared, since a 'created' job with a
# novel would block folder moves of that novel (folder guard counts created jobs as active).
# `attempt` is bumped here too, so the reaped process's writes are fenced from this moment,
# not only from the next claim (a still-alive zombie would otherwise match the row).
REQUEUE_SQL = (
    """.replace("__TABLE__", TABLE).replace("__LEASE_SECONDS__", str(LEASE_SECONDS)).replace("__MAX_RETRIES__", str(MAX_RETRIES))
UPDATE __TABLE__
SET status = 'created',
    novel_id = NULL,
    lease_until = NULL,
    attempt = attempt + 1,
    updated_at = now()
WHERE status IN ('searching', 'downloading')
  AND (lease_until IS NULL OR lease_until < now())
""".replace("__TABLE__", TABLE)
    .replace("__LEASE_SECONDS__", str(LEASE_SECONDS))
    .replace("__MAX_RETRIES__", str(MAX_RETRIES))
)

# A job that raises (import error, crash) leaves the row in a running state; requeue it
# immediately instead of waiting out the lease, or mark it failed once the retry budget is
# spent. A warm worker runs this itself when its job raises; a worker killed
# outright cannot, and its job waits for the lease. Guarded on the attempt the supervisor claimed the
# job with, so the exit of a zombie that a lease-reap already replaced cannot fail the
# live attempt, and on the running status so a row another worker has since moved is left
# alone. Same as REQUEUE_SQL when the job goes back to the queue; a job that fails for good
# keeps its novel.
FAIL_JOB_SQL = (
    """.replace("__TABLE__", TABLE).replace("__LEASE_SECONDS__", str(LEASE_SECONDS)).replace("__MAX_RETRIES__", str(MAX_RETRIES))
UPDATE __TABLE__
SET status = CASE WHEN retry_count < __MAX_RETRIES__ THEN 'created' ELSE 'failed' END,
    retry_count = retry_count + 1,
    novel_id = CASE WHEN retry_count < __MAX_RETRIES__ THEN NULL ELSE novel_id END,
    lease_until = NULL,
    updated_at = now(),
    error_message = CASE
        WHEN retry_count < __MAX_RETRIES__ THEN error_message
        ELSE COALESCE(error_message, 'Job process crashed and exhausted retries')
    END
WHERE id = %s AND attempt = %s AND status IN ('searching', 'downloading')
RETURNING status
""".replace("__TABLE__", TABLE)
    .replace("__LEASE_SECONDS__", str(LEASE_SECONDS))
    .replace("__MAX_RETRIES__", str(MAX_RETRIES))
)


def connect(autocommit: bool = True) -> psycopg.Connection[Any]:
    return psycopg.connect(
        dbname=os.environ.get("POSTGRES_DB", "lncrawler"),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "postgres"),
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        autocommit=autocommit,
    )


def claim(conn: psycopg.Connection[Any]) -> tuple[Any, ...] | None:
    """Return (job_id, job_type, payload, attempt) for the next claimable job, or None.

    One transaction, whose first statement takes the claim lock. The lock is what
    makes the per-host NOT EXISTS of ``CLAIM_SQL`` see the claim that is being committed
    right now: without it two supervisors evaluate the predicate on the same committed state
    and each claims a job of the same host. Claims are rare and fast, so serializing them
    costs nothing.
    """
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (CLAIM_LOCK_KEY,))
        cur.execute(CLAIM_SQL)  # ty: ignore[no-matching-overload] -- static module-constant SQL; psycopg QueryNoTemplate is a NewType over str
        return cur.fetchone()


def requeue_stale(conn: psycopg.Connection[Any]) -> int:
    """Put every job whose lease expired back in the queue; return how many."""
    with conn.cursor() as cur:
        cur.execute(REQUEUE_SQL)  # ty: ignore[no-matching-overload] -- static module-constant SQL; psycopg QueryNoTemplate is a NewType over str
        return cur.rowcount


def release_failed_job(
    conn: psycopg.Connection[Any], job_id: UUID | str, attempt: int
) -> str | None:
    """Requeue the job for one more attempt, or fail it; return the new status.

    Called by a warm worker whose job raised; the supervisor's own ``_reap`` used
    to run it for a per-job process that exited non-zero.

    None when the row moved on (it was lease-reaped and claimed again, so ``attempt`` is
    the dead attempt's): the live attempt's row is not touched.
    """
    with conn.cursor() as cur:
        cur.execute(FAIL_JOB_SQL, (str(job_id), attempt))  # ty: ignore[invalid-argument-type] -- static module-constant SQL; psycopg QueryNoTemplate is a NewType over str
        row = cur.fetchone()
        return row[0] if row else None


class Supervisor:
    def __init__(
        self, concurrency: int = 1, poll: float = 2.0, requeue_every: float = 300.0
    ) -> None:
        self.concurrency = max(1, concurrency)
        self.poll = poll
        self.requeue_every = requeue_every
        # A failing turn (DB unreachable, claim error) waits poll, then 2x, ... up to the
        # ceiling, instead of retrying a broken DB every 2 s.
        self.backoff = loop_backoff.Backoff(poll)
        self.running = True
        self.conn: psycopg.Connection[Any] | None = None
        # Set on SIGTERM/SIGINT: the loop's wait returns at once instead of sleeping out a
        # backoff delay of up to 300 s, so a restart still drains its children.
        self.stopped = threading.Event()
        # Hang guard: the loop is short, so the watchdog exits the process when it
        # has not ticked for ten minutes and `restart: unless-stopped` brings it back.
        self.watchdog = watchdog.Watchdog("supervisor")
        # pid -> Popen of a warm worker. Each worker runs one job at a time, so this many
        # processes is this many simultaneous jobs.
        self.workers: dict[int, subprocess.Popen[Any]] = {}
        self.last_requeue = 0.0

    def _sleep(self, failed: bool = False) -> None:
        """Wait before the next turn: the poll (and a reset) after a good one, doubled
        after a failed one."""
        if failed:
            delay = self.backoff.fail()
            log.warning(
                "Poll loop error #%s; retrying in %ss", self.backoff.errors, delay
            )
        else:
            delay = self.backoff.succeed()
        self.stopped.wait(delay)

    def _ensure_conn(self) -> psycopg.Connection[Any] | None:
        if self.conn is not None and not self.conn.closed:
            return self.conn
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001, S110 -- best-effort close of a dead connection
                pass
            self.conn = None
        try:
            self.conn = connect()
        except Exception:
            # The caller sleeps (with backoff): this returns None without waiting.
            log.exception("DB connection failed")
            self.conn = None
        return self.conn

    def _reap_workers(self) -> None:
        """Notice the workers that exited, and say why they are replaced.

        A worker exits by itself on its own rules (50 jobs, its RSS share) or when a
        search job took the ``os._exit(0)`` path; both are clean, and the next tick starts a
        replacement. A non-zero exit is a crash (OOM kill, segfault, ``kill -9``): the job it
        was running is left to its lease, which requeues it without spending a retry -- the
        worker cannot release a job it no longer has.
        """
        for pid in [
            pid for pid, proc in self.workers.items() if proc.poll() is not None
        ]:
            proc = self.workers.pop(pid)
            if proc.returncode == 0:
                log.info("Warm worker %s exited cleanly; replacing it", pid)
            else:
                log.warning(
                    "Warm worker %s exited with code %s; a job it was running is requeued "
                    "when its lease expires",
                    pid,
                    proc.returncode,
                )

    def _spawn_worker(self) -> subprocess.Popen[Any] | None:
        """Start one warm worker; return its process, or None when it could not start."""
        env = dict(
            os.environ,
            SERVICE_NAME="crawler",
            DJANGO_SETTINGS_MODULE="api_project.settings_crawler",
        )
        # `--worker` is the explicit opt-in for the claim loop: without it the
        # command refuses, so nothing else can start a worker.
        cmd = [sys.executable, "manage.py", "run_crawler_job", "--worker"]
        try:
            proc = subprocess.Popen(cmd, env=env, start_new_session=True)  # noqa: S603 -- fixed argv (manage.py run_crawler_job --worker), no shell
        except Exception:
            log.exception("Failed to spawn a warm worker")
            return None
        log.info("Started warm worker %s", proc.pid)
        # Best-effort: prefer OOM-killing a runaway worker over this supervisor.
        try:
            with open(f"/proc/{proc.pid}/oom_score_adj", "w") as handle:
                handle.write("500")
        except OSError:
            pass
        return proc

    def _ensure_workers(self) -> bool:
        """Top the crew up to the concurrency; False when one could not be started.

        Bounded by the number of missing workers, not by a condition on ``self.workers``: a
        spawn that returns a process it did not register would otherwise loop forever.
        """
        for _ in range(self.concurrency - len(self.workers)):
            if not self.running:
                break
            proc = self._spawn_worker()
            if proc is None:
                return False
            self.workers[proc.pid] = proc
        return True

    def _on_signal(self, signum: int, frame: Any) -> None:
        log.info("Received signal %s; draining %s worker(s)", signum, len(self.workers))
        self.running = False
        self.stopped.set()

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)
        log.info(
            "Crawler supervisor started (concurrency=%s, poll=%ss, lease=%ss)",
            self.concurrency,
            self.poll,
            LEASE_SECONDS,
        )
        self.watchdog.watch(
            "loop", watchdog.MAX_SILENCE_SECONDS, "the job polling loop"
        )
        self.watchdog.start()

        conn = self._ensure_conn()
        if conn is not None:
            try:
                n = requeue_stale(conn)
                if n:
                    log.warning("Processed %s stale job(s) at startup", n)
            except Exception:
                log.exception("Startup requeue failed")
            self.last_requeue = time.monotonic()

        while self.running:
            self.watchdog.watch(
                "loop", watchdog.MAX_SILENCE_SECONDS, "the job polling loop"
            )
            self._reap_workers()
            conn = self._ensure_conn()
            if conn is None:
                self._sleep(failed=True)
                continue

            if (
                self.requeue_every > 0
                and (time.monotonic() - self.last_requeue) >= self.requeue_every
            ):
                try:
                    n = requeue_stale(conn)
                    if n:
                        log.warning("Processed %s stale job(s)", n)
                    self.last_requeue = time.monotonic()
                except Exception:
                    log.exception("Requeue failed; reconnecting")
                    self.conn = None
                    self._sleep(failed=True)
                    continue

            # A warm worker claims when it is idle, so an idle worker claiming is the fair
            # share: the crew is the concurrency, and the slots cannot be over-claimed.
            if not self._ensure_workers():
                self._sleep(failed=True)
                continue

            self.backoff.succeed()
            self._sleep()

        self.watchdog.stop()
        self._drain()

    def _drain(self) -> None:
        for pid in list(self.workers):
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except OSError:
                pass
        deadline = time.monotonic() + 30
        while self.workers and time.monotonic() < deadline:
            self._reap_workers()
            if self.workers:
                time.sleep(0.5)
        for pid, proc in list(self.workers.items()):
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                pass
            proc.wait()
            self.workers.pop(pid, None)
        log.info("Supervisor stopped")


def self_check() -> None:
    """Insert a probe job older than any real one, claim it, verify, roll back."""
    conn = connect(autocommit=False)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO {TABLE} "  # noqa: S608 -- fixed SQL with module-constant table name; values are bound parameters
                "(id, status, job_type, query, created_at, updated_at, progress, "
                "total_items, progress_unit, retry_count, attempt, lease_until) "
                "VALUES (gen_random_uuid(), 'created', 'search', 'selfcheck', "
                "now() - interval '100 years', now(), 0, 0, 'chapters', 0, 0, NULL) "
                "RETURNING id"
            )
            fetched_id = cur.fetchone()
            assert fetched_id is not None  # noqa: S101 -- self-check assertions are the check itself
            job_id = fetched_id[0]
        row = claim(conn)
        assert row is not None and str(row[0]) == str(job_id), f"claim returned {row}"  # noqa: S101 -- self-check assertions are the check itself
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT status, lease_until FROM {TABLE} WHERE id = %s",  # noqa: S608 -- fixed SQL with module-constant table name; values are bound parameters
                (job_id,),
            )
            fetched_row = cur.fetchone()
            assert fetched_row is not None  # noqa: S101 -- self-check assertions are the check itself
            status, lease_until = fetched_row
            assert status == "searching", "status not set to searching"  # noqa: S101 -- self-check assertions are the check itself
            assert lease_until is not None, "claim did not take a lease"  # noqa: S101 -- self-check assertions are the check itself
            cur.execute(f"SELECT attempt FROM {TABLE} WHERE id = %s", (job_id,))  # noqa: S608 -- fixed SQL with module-constant table name; values are bound parameters
            attempt_row = cur.fetchone()
            assert attempt_row is not None and attempt_row[0] == 1, (  # noqa: S101 -- self-check assertions are the check itself
                "claim did not bump the attempt"
            )
        print("self-check OK")  # noqa: T201 -- CLI status output
    finally:
        conn.rollback()
        conn.close()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except TypeError, ValueError:
        log.warning("Invalid %s=%r; using %s", name, os.environ.get(name), default)
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except TypeError, ValueError:
        log.warning("Invalid %s=%r; using %s", name, os.environ.get(name), default)
        return default


def main() -> None:
    # Configured here, not at import: the warm workers import this module for its SQL from a
    # Django process whose logging is already configured by the settings, and a module-level
    # basicConfig would add a second root handler there.
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="[CRAWLER] %(asctime)s %(levelname)s %(message)s",
    )
    if "--self-check" in sys.argv:
        self_check()
        return
    Supervisor(
        concurrency=_env_int("CRAWLER_CONCURRENCY", 1),
        poll=_env_float("CRAWLER_POLL", 2.0),
        requeue_every=_env_float("CRAWLER_REQUEUE_EVERY", 300),
    ).run()


if __name__ == "__main__":
    main()
