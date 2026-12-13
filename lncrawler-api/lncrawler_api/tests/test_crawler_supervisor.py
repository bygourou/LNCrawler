"""The crawler supervisor's SQL: leases, fence, requeue, and the folder guard's view of a job.

The supervisor is standalone (no Django), so its SQL is exercised here against the test
database through connections of the same shape it opens at runtime. The warm workers
live in ``lncrawler_api/services/worker_pool.py``: their exit rules, their claim loop and the
per-job cleanup of the command are exercised here too, since they are what replaced the
one-process-per-job supervisor.
"""

import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Never
from unittest import mock
from uuid import UUID

import psycopg
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from lncrawler_api.models import Job, Novel
from lncrawler_api.services import worker_pool
from lncrawler_api.tests.helpers import bare_novel


def _supervisor() -> Any:
    import crawler_supervisor  # the module is standalone: it imports no Django

    return crawler_supervisor


def _connect(autocommit: bool = True) -> psycopg.Connection[Any]:
    """A psycopg connection to the test database: the supervisor's connect() reads .env."""
    params = connection.get_connection_params()
    keys = ("dbname", "user", "password", "host", "port")
    return psycopg.connect(
        **{key: params[key] for key in keys if key in params}, autocommit=autocommit
    )


def _run(sql: str, params: Any = None) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params)


def _job(**fields: Any) -> Job:
    fields.setdefault("job_type", Job.JOB_TYPE_DOWNLOAD)
    return Job.objects.create(**fields)


class ClaimTests(TestCase):
    def setUp(self) -> None:
        self.sup = _supervisor()

    def _claim(self) -> Any:
        with connection.cursor() as cur:
            cur.execute(self.sup.CLAIM_SQL)
            return cur.fetchone()

    def test_claim_takes_the_lease_and_bumps_the_attempt(self) -> None:
        job = _job(status=Job.STATUS_CREATED)
        claimed = self._claim()
        self.assertEqual(str(claimed[0]), str(job.pk))
        self.assertEqual(claimed[3], 1)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_DOWNLOADING)
        assert job.lease_until is not None
        remaining = (job.lease_until - timezone.now()).total_seconds()
        self.assertAlmostEqual(remaining, self.sup.LEASE_SECONDS, delta=10)

    def test_a_requeued_job_gets_a_fresh_lease_and_a_new_attempt(self) -> None:
        job = _job(status=Job.STATUS_CREATED)
        self._claim()
        # A reclaim (the lease expired) then another claim: never the previous lease.
        Job.objects.filter(pk=job.pk).update(
            status=Job.STATUS_CREATED, lease_until=timezone.now() - timedelta(seconds=5)
        )
        claimed = self._claim()
        self.assertEqual(claimed[3], 2)
        job.refresh_from_db()
        assert job.lease_until is not None
        self.assertGreater(job.lease_until, timezone.now() + timedelta(seconds=60))

    def test_the_lease_is_shorter_than_one_allowed_read(self) -> None:
        # Spec: the renewing thread is the lease's only safety.
        self.assertLess(self.sup.LEASE_SECONDS, 301)

    def test_an_older_verify_job_claims_after_a_newer_user_job_but_still_claims(
        self,
    ) -> None:
        # A verify payload is JSON in `query`, not 'harvest:%', so without the
        # job_type bucket an hour-old sweep job would claim ahead of a user job
        # created a minute ago.
        now = timezone.now()
        verify = _job(
            status=Job.STATUS_CREATED,
            job_type=Job.JOB_TYPE_VERIFY,
            query='{"source_key": "a.test", "sweep_date": "2026-12-11", "name": "a.test"}',
            host="a.test",
            created_at=now - timedelta(hours=1),
        )
        download = _job(
            status=Job.STATUS_CREATED,
            host="b.test",
            target_url="https://b.test/novel/x",
            created_at=now,
        )

        claimed = self._claim()
        self.assertEqual(str(claimed[0]), str(download.pk))
        # Nothing else pending: the verify job is still claimed.
        claimed = self._claim()
        self.assertEqual(str(claimed[0]), str(verify.pk))
        verify.refresh_from_db()
        self.assertEqual(verify.status, Job.STATUS_SEARCHING)


class RequeueTests(TestCase):
    def setUp(self) -> None:
        self.sup = _supervisor()
        self.novel = bare_novel("queued", "queued")

    def _job(
        self,
        status: str,
        retry_count: int = 0,
        lease: datetime | None = None,
        novel: Novel | None = None,
    ) -> Job:
        return Job.objects.create(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status=status,
            retry_count=retry_count,
            lease_until=lease,
            novel=novel,
        )

    def test_requeue_clears_the_novel_and_the_lease_of_an_expired_job(self) -> None:
        job = self._job(
            Job.STATUS_DOWNLOADING,
            novel=self.novel,
            lease=timezone.now() - timedelta(seconds=1),
        )
        _run(self.sup.REQUEUE_SQL)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_CREATED)
        self.assertIsNone(job.novel_id)
        self.assertIsNone(job.lease_until)

    def test_a_lease_reap_does_not_spend_a_retry(self) -> None:
        job = self._job(
            Job.STATUS_DOWNLOADING, lease=timezone.now() - timedelta(seconds=1)
        )
        _run(self.sup.REQUEUE_SQL)
        job.refresh_from_db()
        self.assertEqual(job.retry_count, 0)

    def test_a_lease_reap_fences_out_the_reaped_attempt_at_once(self) -> None:
        # The zombie is still running when the row goes back to the queue: bumping the
        # attempt here, not only at the next claim, stops it writing in that window.
        job = self._job(
            Job.STATUS_DOWNLOADING, lease=timezone.now() - timedelta(seconds=1)
        )
        reaped_attempt = job.attempt
        _run(self.sup.REQUEUE_SQL)
        job.refresh_from_db()
        self.assertEqual(job.attempt, reaped_attempt + 1)
        written = Job.objects.filter(pk=job.pk, attempt=reaped_attempt).update(
            status=Job.STATUS_DOWNLOADING
        )
        self.assertEqual(written, 0)

    def test_a_live_lease_is_left_alone(self) -> None:
        job = self._job(
            Job.STATUS_DOWNLOADING, lease=timezone.now() + timedelta(seconds=120)
        )
        _run(self.sup.REQUEUE_SQL)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_DOWNLOADING)

    def test_a_running_row_without_a_lease_is_treated_as_expired(self) -> None:
        # Claimed by the previous version of the supervisor, which took no lease.
        job = self._job(Job.STATUS_SEARCHING, lease=None)
        _run(self.sup.REQUEUE_SQL)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_CREATED)

    def test_a_finished_job_is_never_requeued(self) -> None:
        job = self._job(Job.STATUS_DOWNLOAD_COMPLETED, lease=None)
        _run(self.sup.REQUEUE_SQL)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_DOWNLOAD_COMPLETED)

    def test_crash_requeue_clears_the_novel_and_the_lease(self) -> None:
        job = self._job(
            Job.STATUS_DOWNLOADING,
            novel=self.novel,
            lease=timezone.now() + timedelta(seconds=120),
        )
        _run(self.sup.FAIL_JOB_SQL, (str(job.pk), job.attempt))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_CREATED)
        self.assertIsNone(job.novel_id)
        self.assertIsNone(job.lease_until)
        self.assertEqual(job.retry_count, 1)

    def test_crash_after_the_last_retry_keeps_the_novel_on_the_failed_job(self) -> None:
        job = self._job(
            Job.STATUS_DOWNLOADING, retry_count=self.sup.MAX_RETRIES, novel=self.novel
        )
        _run(self.sup.FAIL_JOB_SQL, (str(job.pk), job.attempt))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        self.assertEqual(job.novel_id, self.novel.pk)
        self.assertIsNone(job.lease_until)

    def test_the_exit_of_a_reclaimed_zombie_is_ignored(self) -> None:
        # The row is the live attempt's now (attempt 2); the zombie exits with attempt 1.
        job = self._job(
            Job.STATUS_DOWNLOADING,
            novel=self.novel,
            lease=timezone.now() + timedelta(seconds=120),
        )
        Job.objects.filter(pk=job.pk).update(attempt=2)
        _run(self.sup.FAIL_JOB_SQL, (str(job.pk), 1))
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_DOWNLOADING)
        self.assertEqual(job.retry_count, 0)
        self.assertEqual(job.novel_id, self.novel.pk)


class ConcurrentClaimTests(TransactionTestCase):
    """Two supervisors must never run the same job (SKIP LOCKED)."""

    def setUp(self) -> None:
        self.sup = _supervisor()

    def test_a_second_supervisor_cannot_claim_a_job_that_is_being_claimed(self) -> None:
        job = _job(status=Job.STATUS_CREATED)
        conn_a = _connect(autocommit=False)
        try:
            with conn_a.cursor() as cur:
                cur.execute(self.sup.CLAIM_SQL)
                row = cur.fetchone()
                assert row is not None
                self.assertEqual(str(row[0]), str(job.pk))
            # conn_a holds the row lock until it commits: the other claim skips it.
            with _connect() as conn_b, conn_b.cursor() as cur:
                cur.execute(self.sup.CLAIM_SQL)
                self.assertIsNone(cur.fetchone())
        finally:
            conn_a.commit()
            conn_a.close()
        job.refresh_from_db()
        self.assertEqual(job.attempt, 1)


class WorkerFailureTests(TransactionTestCase):
    """A job that raises is released and the worker takes the next one.

    The supervisor used to do this in ``_reap`` when a per-job process exited non-zero; a warm
    worker does it in-process, with the same ``FAIL_JOB_SQL`` and the same attempt fence.
    """

    def setUp(self) -> None:
        self.sup = _supervisor()

    def _worker(
        self, rows: Iterable[Any], runner: Callable[..., Any], **kwargs: Any
    ) -> worker_pool.WarmWorker:
        """A warm worker whose claim hands it ``rows`` once each, on a real connection."""
        pending = list(rows)
        conn = _connect()
        self.addCleanup(conn.close)

        def claim(_conn: Any) -> Any:
            return pending.pop(0) if pending else None

        kwargs.setdefault("max_jobs", 1)  # one job, then the exit rule
        return worker_pool.WarmWorker(
            runner,
            claim=claim,
            connect=lambda: conn,
            between_jobs=lambda: None,
            sleep=lambda _delay: None,
            **kwargs,
        )

    def _claimed(self, **fields: Any) -> Job:
        fields.setdefault("status", Job.STATUS_DOWNLOADING)
        fields.setdefault("attempt", 1)
        fields.setdefault("lease_until", timezone.now() + timedelta(seconds=120))
        return _job(**fields)

    def _raise(self, job_id: UUID, job_type: str, payload: str, attempt: int) -> Never:
        raise RuntimeError("the job blew up")

    def test_a_failed_job_is_requeued_and_the_next_job_runs(self) -> None:
        first = self._claimed()
        second = _job(status=Job.STATUS_CREATED, host="other.example")
        rows = [
            (first.pk, Job.JOB_TYPE_DOWNLOAD, "https://a.example/n", 1),
            (second.pk, Job.JOB_TYPE_DOWNLOAD, "https://b.example/n", 0),
        ]
        ran = []

        def runner(job_id: UUID, job_type: str, payload: str, attempt: int) -> None:
            ran.append(job_id)
            if str(job_id) == str(first.pk):
                raise RuntimeError("the job blew up")

        worker = self._worker(rows, runner, max_jobs=2)
        self.assertEqual(worker.run(), (worker_pool.EXIT_JOBS, 2))

        self.assertEqual([str(job) for job in ran], [str(first.pk), str(second.pk)])
        first.refresh_from_db()
        self.assertEqual(first.status, Job.STATUS_CREATED)  # released at once
        self.assertIsNone(first.lease_until)
        self.assertEqual(first.retry_count, 1)
        # The job that only started never lost a retry.
        second.refresh_from_db()
        self.assertEqual(second.retry_count, 0)

    def test_the_zombie_of_a_reclaimed_job_cannot_fail_the_live_attempt(self) -> None:
        job = self._claimed()
        Job.objects.filter(pk=job.pk).update(attempt=2)  # reclaimed and claimed again
        worker = self._worker(
            [(job.pk, Job.JOB_TYPE_DOWNLOAD, "https://a.example/n", 1)], self._raise
        )
        worker.run()
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_DOWNLOADING)
        self.assertEqual(job.retry_count, 0)

    def test_the_lease_is_renewed_while_the_job_runs(self) -> None:
        # One renewal thread for the whole life of the worker, not one per job:
        # it is told which job is running, and this test does not start any thread itself.
        job = self._claimed(lease_until=timezone.now() + timedelta(seconds=5))
        started = timezone.now()

        def runner(job_id: UUID, job_type: str, payload: str, attempt: int) -> None:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                job.refresh_from_db()
                assert job.lease_until is not None
                if job.lease_until > started + timedelta(seconds=60):
                    return
                time.sleep(0.02)
            raise AssertionError("the lease of the running job was not renewed")

        worker = self._worker(
            [(job.pk, Job.JOB_TYPE_DOWNLOAD, "https://a.example/n", 1)],
            runner,
            renewal=worker_pool.LeaseRenewal(every=0.02),
        )
        worker.run()
        self.assertEqual(worker.jobs, 1)


class HostClaimTests(TestCase):
    """At most one running download job per host, at claim time."""

    def setUp(self) -> None:
        self.sup = _supervisor()

    def _claim(self) -> Any:
        with connection.cursor() as cur:
            cur.execute(self.sup.CLAIM_SQL)
            return cur.fetchone()

    def test_a_job_of_a_busy_host_is_skipped(self) -> None:
        _job(status=Job.STATUS_DOWNLOADING, host="busy.example")
        _job(status=Job.STATUS_CREATED, host="busy.example")
        free = _job(status=Job.STATUS_CREATED, host="free.example")

        claimed = self._claim()
        self.assertEqual(str(claimed[0]), str(free.pk))
        # Only the busy host's job is left, and it must wait.
        self.assertIsNone(self._claim())

    def test_a_running_search_job_of_the_host_blocks_it_too(self) -> None:
        _job(status=Job.STATUS_SEARCHING, host="busy.example")
        _job(status=Job.STATUS_CREATED, host="busy.example")
        self.assertIsNone(self._claim())

    def test_a_null_host_job_is_exempt(self) -> None:
        _job(status=Job.STATUS_DOWNLOADING, host="busy.example")
        epub = _job(status=Job.STATUS_CREATED, job_type=Job.JOB_TYPE_EPUB)
        search = _job(status=Job.STATUS_CREATED, job_type=Job.JOB_TYPE_SEARCH)

        claimed = self._claim()
        self.assertEqual(
            str(claimed[0]), str(epub.pk)
        )  # oldest first, host NULL exempt
        claimed = self._claim()
        self.assertEqual(str(claimed[0]), str(search.pk))

    def test_two_hosts_claim_independently(self) -> None:
        first = _job(status=Job.STATUS_CREATED, host="a.example")
        second = _job(status=Job.STATUS_CREATED, host="b.example")
        claimed = {str(self._claim()[0]), str(self._claim()[0])}
        self.assertEqual(claimed, {str(first.pk), str(second.pk)})


class HostClaimConcurrencyTests(TransactionTestCase):
    """Two supervisors, two real Postgres connections: one host, one claim."""

    def setUp(self) -> None:
        self.sup = _supervisor()

    def test_two_concurrent_claims_run_only_one_job_of_a_host(self) -> None:
        import threading

        jobs = [
            _job(status=Job.STATUS_CREATED, host="one-host.example"),
            _job(status=Job.STATUS_CREATED, host="one-host.example"),
        ]
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker() -> None:
            conn = _connect()
            try:
                barrier.wait(
                    10
                )  # both claims enter together; the advisory lock serializes
                results.append(self.sup.claim(conn))
            except Exception as error:  # noqa: BLE001 -- the test asserts that any failure type is contained (surfaced below, not swallowed)
                errors.append(error)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        claimed = [row for row in results if row is not None]
        self.assertEqual(len(claimed), 1, results)
        self.assertIn(str(claimed[0][0]), {str(job.pk) for job in jobs})
        running = Job.objects.filter(
            status__in=(Job.STATUS_SEARCHING, Job.STATUS_DOWNLOADING)
        )
        self.assertEqual(running.count(), 1)
        self.assertEqual(running.get().host, "one-host.example")

    def test_a_claim_waits_on_the_claim_lock(self) -> None:
        job = _job(status=Job.STATUS_CREATED)

        holder = _connect(autocommit=False)
        self.addCleanup(holder.close)
        with holder.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (self.sup.CLAIM_LOCK_KEY,))

        waiter = _connect()
        self.addCleanup(waiter.close)
        with waiter.cursor() as cur:
            cur.execute("SET lock_timeout = '300ms'")
        with self.assertRaises(psycopg.errors.LockNotAvailable):
            self.sup.claim(waiter)

        # The lock holder steps away: the very same claim now runs.
        holder.rollback()
        claimed = self.sup.claim(waiter)
        self.assertEqual(str(claimed[0]), str(job.pk))


class _FakeConn:
    """The parts of a psycopg connection a warm worker touches."""

    closed = False

    def close(self) -> None:
        self.closed = True


def _warm_worker(
    run_job: Callable[..., Any], rows: Iterable[Any] = (), **kwargs: Any
) -> Any:
    """A warm worker on a fake connection: ``rows`` are what each claim returns, in order.

    No DB, no real cgroup and no waiting: what is under test is the loop's decisions.
    ``worker.claimed`` counts the claims, ``worker.pending`` is what is left unclaimed.
    """
    pending = list(rows)
    claimed = []

    def claim(_conn: Any) -> Any:
        claimed.append(len(pending))
        return pending.pop(0) if pending else None

    kwargs.setdefault("connect", _FakeConn)
    kwargs.setdefault("concurrency", 1)
    kwargs.setdefault("rss_mb", lambda: 10)
    kwargs.setdefault("sleep", lambda _delay: None)
    kwargs.setdefault("between_jobs", lambda: None)
    kwargs.setdefault("release_failed", mock.Mock(return_value="created"))
    kwargs.setdefault(
        "renewal", worker_pool.LeaseRenewal(renew=mock.Mock(return_value=True))
    )
    worker: Any = worker_pool.WarmWorker(run_job, claim=claim, **kwargs)
    worker.claimed = claimed
    worker.pending = pending
    return worker


class ExitRuleTests(SimpleTestCase):
    """The two exit rules of a warm worker."""

    def _cgroup(self, content: str | None = None) -> str:
        """A fixture stand-in for /sys/fs/cgroup/memory.max (never the real one)."""
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        path = Path(directory) / "memory.max"
        if content is not None:
            path.write_text(content)
        return str(path)

    def test_fifty_jobs_run_in_one_process_and_the_next_worker_is_another_process(
        self,
    ) -> None:
        rows = [(uuid.uuid4(), Job.JOB_TYPE_DOWNLOAD, "https://x.example/a", 1)] * 60
        seen = []

        def run_job(job_id: UUID, job_type: str, payload: str, attempt: int) -> None:
            seen.append((os.getpid(), str(job_id)))

        worker = _warm_worker(
            run_job, rows, cgroup_path=self._cgroup()
        )  # no limit: no RSS rule
        self.assertEqual(worker.run(), (worker_pool.EXIT_JOBS, 50))
        self.assertEqual(len(seen), 50)
        self.assertEqual(
            {pid for pid, _job in seen}, {os.getpid()}
        )  # one process, 50 jobs
        # The 51st job is never claimed: the exit rule is asked *before* every claim.
        self.assertEqual(len(worker.claimed), 50)
        self.assertEqual(len(worker.pending), 10)

    def test_the_rss_rule_divides_the_limit_minus_the_reserve(self) -> None:
        # (2 GB - 256 MB) / 2 workers = 896 MB each.
        path = self._cgroup("2147483648\n")
        over = _warm_worker(
            mock.Mock(), cgroup_path=path, concurrency=2, rss_mb=lambda: 897
        )
        self.assertEqual(over.memory_limit_mb(), 2048)
        self.assertEqual(over.threshold_mb(), 896.0)
        self.assertEqual(over.exit_reason(0), worker_pool.EXIT_MEMORY)

        under = _warm_worker(
            mock.Mock(), cgroup_path=path, concurrency=2, rss_mb=lambda: 896
        )
        self.assertIsNone(under.exit_reason(0))

    def test_the_job_cap_is_decided_before_the_rss(self) -> None:
        # A worker at its 50th job exits for that reason even if its RSS is over the line:
        # the cap is checked first, so the log says which rule fired.
        path = self._cgroup("2147483648\n")
        worker = _warm_worker(mock.Mock(), cgroup_path=path, rss_mb=lambda: 10**6)
        self.assertEqual(
            worker.exit_reason(worker_pool.MAX_JOBS), worker_pool.EXIT_JOBS
        )
        self.assertEqual(
            worker.exit_reason(worker_pool.MAX_JOBS - 1), worker_pool.EXIT_MEMORY
        )

    def test_max_means_no_rss_rule(self) -> None:
        path = self._cgroup("max\n")
        worker = _warm_worker(mock.Mock(), cgroup_path=path, rss_mb=lambda: 10**6)
        self.assertIsNone(worker.memory_limit_mb())
        self.assertIsNone(worker.threshold_mb())
        self.assertIsNone(worker.exit_reason(0))
        self.assertEqual(
            worker.exit_reason(50), worker_pool.EXIT_JOBS
        )  # the cap still ends it

    def test_a_missing_cgroup_file_means_no_rss_rule(self) -> None:
        path = self._cgroup()  # the file is never written
        worker = _warm_worker(mock.Mock(), cgroup_path=path, rss_mb=lambda: 10**6)
        self.assertIsNone(worker.threshold_mb())
        self.assertIsNone(worker.exit_reason(0))

    def test_the_fallback_is_logged_when_the_worker_starts(self) -> None:
        worker = _warm_worker(
            mock.Mock(),
            cgroup_path=self._cgroup("max\n"),
            max_jobs=0,
            rss_mb=lambda: 10**6,
        )
        with self.assertLogs("lncrawler_api", "WARNING") as logs:
            self.assertEqual(worker.run(), (worker_pool.EXIT_JOBS, 0))
        self.assertIn("the RSS exit rule is off", logs.output[0])


class LeaseRenewalTests(SimpleTestCase):
    """One renewal thread for the whole life of the worker."""

    def test_it_renews_whatever_job_the_worker_is_running(self) -> None:
        seen = []
        events = {"first": threading.Event(), "second": threading.Event()}

        def renew(job_id: str, attempt: int, seconds: float) -> bool:
            seen.append((threading.current_thread().name, job_id, attempt))
            events[job_id].set()
            return True

        renewal = worker_pool.LeaseRenewal(renew=renew, every=0.01)
        renewal.start()
        try:
            renewal.set_job("first", 1)
            self.assertTrue(events["first"].wait(20))
            renewal.set_job("second", 2)
            self.assertTrue(events["second"].wait(20))
        finally:
            renewal.stop()
        self.assertIn(("first", 1), [(job, attempt) for _name, job, attempt in seen])
        self.assertIn(("second", 2), [(job, attempt) for _name, job, attempt in seen])
        self.assertEqual({name for name, _j, _a in seen}, {"job-lease-renewal"})

    def test_a_reclaimed_job_stops_being_renewed(self) -> None:
        calls = []

        def renew(job_id: str, attempt: int, seconds: float) -> bool:
            calls.append((job_id, attempt))
            return False

        renewal = worker_pool.LeaseRenewal(renew=renew, every=0.01)
        renewal.start()
        try:
            renewal.set_job("reclaimed", 7)
            deadline = time.monotonic() + 20
            while renewal.current() is not None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIsNone(renewal.current())
            seen = len(calls)
            time.sleep(0.2)  # several beats later: nothing is renewed any more
            self.assertEqual(len(calls), seen)
        finally:
            renewal.stop()
        self.assertEqual(calls[0], ("reclaimed", 7))

    def test_stop_closes_the_renewal_threads_connections(self) -> None:
        renewed = threading.Event()

        def renew(job_id: str, attempt: int, seconds: float) -> bool:
            renewed.set()
            return True

        renewal = worker_pool.LeaseRenewal(renew=renew, every=0.01)
        renewal.start()
        renewal.set_job("job", 1)
        self.assertTrue(renewed.wait(20))
        with mock.patch.object(connections, "close_all") as close_all:
            renewal.stop()  # joins the thread, whose exit closes its connection
        close_all.assert_called_once_with()


class WarmWorkerClaimTests(TransactionTestCase):
    """A worker exits between jobs, so no claimed job is left behind."""

    def test_an_rss_exit_leaves_the_next_job_unclaimed(self) -> None:
        for index in range(3):
            _job(status=Job.STATUS_CREATED, host=f"{index}.example")
        conn = _connect()
        self.addCleanup(conn.close)
        state: dict[str, Any] = {"jobs": 0, "peak": None}

        def rss() -> int:
            return state["peak"] if state["peak"] is not None else 10

        def runner(job_id: UUID, job_type: str, payload: str, attempt: int) -> None:
            state["jobs"] += 1
            Job.objects.filter(pk=job_id).update(status=Job.STATUS_DOWNLOAD_COMPLETED)
            if state["jobs"] == 2:
                state["peak"] = 100_000  # over this worker's share

        worker = worker_pool.WarmWorker(
            runner,
            connect=lambda: conn,
            concurrency=1,
            memory_limit_mb=512,  # (512 - 256) / 1 = 256 MB
            rss_mb=rss,
            between_jobs=lambda: None,
            sleep=lambda _delay: None,
            renewal=worker_pool.LeaseRenewal(renew=mock.Mock(return_value=True)),
        )
        self.assertEqual(worker.run(), (worker_pool.EXIT_MEMORY, 2))

        self.assertEqual(
            Job.objects.filter(status=Job.STATUS_DOWNLOAD_COMPLETED).count(), 2
        )
        # Nothing claimed and then dropped: no row is running, and the job left in the queue
        # was never claimed (attempt still 0, no lease) -- the rule is checked before the claim.
        self.assertFalse(
            Job.objects.filter(
                status__in=(Job.STATUS_SEARCHING, Job.STATUS_DOWNLOADING)
            ).exists()
        )
        left = Job.objects.get(status=Job.STATUS_CREATED)
        self.assertEqual((left.attempt, left.lease_until), (0, None))


class CrewTests(SimpleTestCase):
    """The supervisor keeps CRAWLER_CONCURRENCY warm workers running."""

    def setUp(self) -> None:
        self.sup = _supervisor()

    def _proc(self, pid: int, running: bool = True) -> Any:
        proc = mock.Mock(pid=pid, returncode=0)
        proc.poll.return_value = None if running else 0
        return proc

    def test_an_exited_worker_is_replaced_on_the_next_tick(self) -> None:
        sup = self.sup.Supervisor(concurrency=1)
        sup.workers[11] = self._proc(11, running=False)  # it reached its exit rule
        with (
            mock.patch.object(
                self.sup.subprocess, "Popen", return_value=self._proc(12)
            ) as popen,
            self.assertLogs("crawler_supervisor", "INFO") as logs,
        ):
            sup._reap_workers()
            self.assertEqual(sup.workers, {})
            self.assertTrue(sup._ensure_workers())
        popen.assert_called_once()
        self.assertEqual(list(sup.workers), [12])
        self.assertIn("exited cleanly; replacing it", logs.output[0])

    def test_a_crashed_worker_is_replaced_and_its_job_waits_for_the_lease(self) -> None:
        sup = self.sup.Supervisor(concurrency=1)
        proc = self._proc(11, running=False)
        proc.returncode = -9  # OOM-killed, say: it could not release the job it held
        sup.workers[11] = proc
        with self.assertLogs("crawler_supervisor", "WARNING") as logs:
            sup._reap_workers()
        self.assertEqual(sup.workers, {})
        self.assertIn("requeued when its lease expires", logs.output[0])

    def test_a_full_crew_spawns_nothing(self) -> None:
        sup = self.sup.Supervisor(concurrency=2)
        sup.workers = {11: self._proc(11), 12: self._proc(12)}
        with mock.patch.object(self.sup.subprocess, "Popen") as popen:
            self.assertTrue(sup._ensure_workers())
        popen.assert_not_called()
        self.assertEqual(sorted(sup.workers), [11, 12])

    def test_a_missing_worker_is_started(self) -> None:
        sup = self.sup.Supervisor(concurrency=2)
        sup.workers = {11: self._proc(11)}
        with mock.patch.object(
            self.sup.subprocess, "Popen", return_value=self._proc(12)
        ) as popen:
            self.assertTrue(sup._ensure_workers())
        popen.assert_called_once()
        self.assertEqual(sorted(sup.workers), [11, 12])
        # The call path into a claim loop: the flag is what the command insists on, and it is
        # the only argument, so no job can be handed to a process by mistake.
        self.assertEqual(
            popen.call_args.args[0],
            [sys.executable, "manage.py", "run_crawler_job", "--worker"],
        )
        env = popen.call_args.kwargs["env"]
        self.assertEqual(env["DJANGO_SETTINGS_MODULE"], "api_project.settings_crawler")
        self.assertEqual(env["SERVICE_NAME"], "crawler")

    def test_a_worker_that_cannot_start_is_a_failed_turn(self) -> None:
        sup = self.sup.Supervisor(concurrency=1)
        with (
            mock.patch.object(
                self.sup.subprocess, "Popen", side_effect=OSError("no fork for you")
            ),
            self.assertLogs("crawler_supervisor", "ERROR"),
        ):
            self.assertFalse(sup._ensure_workers())
        self.assertEqual(sup.workers, {})


class CommandWorkerTests(TestCase):
    """The command's warm loop, with the per-job cleanup on every job.

    The loop is opt-in: ``call_command("run_crawler_job", worker=True)`` is the supervisor's
    ``--worker``, and it is the only thing that starts one.
    """

    def setUp(self) -> None:
        from lncrawler_api.services import job_lease
        from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

        self.addCleanup(job_lease.unpin)
        ensure_crawler_on_path()
        self.order: list[tuple[Any, ...]] = []

    def test_the_browser_is_closed_and_the_health_written_between_jobs(self) -> None:
        rows = [
            (uuid.uuid4(), Job.JOB_TYPE_DOWNLOAD, "https://a.example/n", 1),
            (uuid.uuid4(), Job.JOB_TYPE_DOWNLOAD, "https://b.example/n", 2),
        ]
        pending = list(rows)
        order = self.order

        def claim(_conn: Any) -> Any:
            return pending.pop(0) if pending else None

        def runner(job_id: UUID, job_type: str, payload: str) -> None:
            order.append(("job", str(job_id)))

        def health(job_id: UUID, attempt: int) -> None:
            order.append(("health", str(job_id), attempt))

        patches: list[Any] = [
            mock.patch("crawler_supervisor.claim", claim),
            mock.patch(
                "lncrawler_api.services.worker_pool.claim_connection",
                side_effect=lambda *_args: _FakeConn(),
            ),
            mock.patch("lncrawler_api.services.worker_pool.MAX_JOBS", 2),
            # Never the real container's limit in a unit test.
            mock.patch(
                "lncrawler_api.services.worker_pool.read_memory_limit_mb",
                return_value=None,
            ),
            mock.patch(
                "lncrawler_api.services.worker_pool.close_job_connections",
                lambda: order.append(("connections",)),
            ),
            mock.patch(
                "lncrawler_api.services.downloader_service.DownloaderService.run_job",
                runner,
            ),
            mock.patch(
                "lncrawler_api.services.source_health.finish_download_job", health
            ),
            mock.patch(
                "lncrawl.templates.browser.shared.close_shared_browser",
                lambda: order.append(("close",)),
            ),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        call_command("run_crawler_job", worker=True)  # a warm worker, on purpose

        self.assertEqual(
            order,
            [
                ("job", str(rows[0][0])),
                ("health", str(rows[0][0]), 1),
                ("close",),
                ("connections",),
                ("job", str(rows[1][0])),
                ("health", str(rows[1][0]), 2),
                ("close",),
                ("connections",),
            ],
        )

    def test_a_search_job_still_leaves_through_os_exit(self) -> None:
        # The exit is kept: a search job ends the worker process (exit 0), and the
        # supervisor starts a new one. The browser is closed before the exit skips finallys.
        row = (uuid.uuid4(), Job.JOB_TYPE_SEARCH, "some query", 1)
        order = self.order

        def _exit(code: int) -> Never:
            order.append(("exit", code))
            raise SystemExit(code)

        patches: list[Any] = [
            mock.patch("crawler_supervisor.claim", lambda _conn: row),
            mock.patch(
                "lncrawler_api.services.worker_pool.claim_connection",
                side_effect=lambda *_args: _FakeConn(),
            ),
            mock.patch(
                "lncrawler_api.services.worker_pool.read_memory_limit_mb",
                return_value=None,
            ),
            mock.patch(
                "lncrawler_api.services.downloader_service.DownloaderService.run_job",
                lambda *args: order.append(("job", str(row[0]))),
            ),
            mock.patch(
                "lncrawl.templates.browser.shared.close_shared_browser",
                lambda: order.append(("close",)),
            ),
            mock.patch("django.db.connections.close_all"),
            mock.patch("logging.shutdown"),
            mock.patch("os._exit", side_effect=_exit),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        with self.assertRaises(SystemExit):
            call_command("run_crawler_job", worker=True)  # a warm worker, on purpose
        # The search job ends the worker: no second job is claimed.
        self.assertEqual(order, [("job", str(row[0])), ("close",), ("exit", 0)])


class InertWorkerTests(SimpleTestCase):
    """Nothing starts a claim loop by itself: it is opt-in, per process.

    The loop reaches the database, so a test process that starts one by accident retries
    against ``POSTGRES_DB`` -- which is not the ``test_*`` database the runner created -- for
    minutes. These tests pin the entry point: importing the pool and building a worker do
    nothing, and the command refuses without ``--worker``.
    """

    def setUp(self) -> None:
        self._threads = {
            thread
            for thread in threading.enumerate()
            if thread.name == "job-lease-renewal"
        }

    def _new_renewal_threads(self) -> list[threading.Thread]:
        return [
            thread
            for thread in threading.enumerate()
            if thread.name == "job-lease-renewal" and thread not in self._threads
        ]

    def test_importing_the_module_and_building_a_worker_opens_nothing(self) -> None:
        with (
            mock.patch("psycopg.connect") as connect,
            mock.patch.object(worker_pool, "claim_connection") as factory,
            mock.patch.object(worker_pool, "read_memory_limit_mb") as limit,
        ):
            worker = worker_pool.WarmWorker(mock.Mock())
            self.assertEqual(worker.jobs, 0)
            self.assertIsNone(worker.conn)
        # No connection, no cgroup read, no thread: constructing a worker is inert.
        connect.assert_not_called()
        factory.assert_not_called()
        limit.assert_not_called()
        self.assertEqual(self._new_renewal_threads(), [])

    def test_the_command_without_a_job_or_the_worker_flag_refuses_and_opens_nothing(
        self,
    ) -> None:
        with (
            mock.patch("psycopg.connect") as connect,
            mock.patch("crawler_supervisor.connect") as supervisor_connect,
            mock.patch("crawler_supervisor.claim") as claim,
            mock.patch.object(worker_pool, "WarmWorker") as warm,
            self.assertRaises(CommandError),
        ):
            call_command("run_crawler_job")
        warm.assert_not_called()
        claim.assert_not_called()
        connect.assert_not_called()
        supervisor_connect.assert_not_called()
        self.assertEqual(self._new_renewal_threads(), [])

    def test_the_worker_flag_takes_no_job(self) -> None:
        with (
            mock.patch.object(worker_pool, "WarmWorker") as warm,
            self.assertRaises(CommandError),
        ):
            call_command("run_crawler_job", "some-job-id", "download", worker=True)
        warm.assert_not_called()

    def test_the_renewal_thread_is_a_daemon_and_stop_joins_it(self) -> None:
        renewal = worker_pool.LeaseRenewal(
            renew=mock.Mock(return_value=True), every=0.01
        )
        renewal.start()
        thread = renewal._thread
        assert thread is not None
        self.assertTrue(thread.daemon)  # a stuck beat cannot hold the process open
        renewal.stop()
        self.assertFalse(thread.is_alive())
        self.assertEqual(self._new_renewal_threads(), [])

    def test_run_joins_the_renewal_thread_even_when_it_exits_at_once(self) -> None:
        worker = _warm_worker(
            mock.Mock(), cgroup_path="/nonexistent/memory.max", max_jobs=0
        )
        self.assertEqual(worker.run(), (worker_pool.EXIT_JOBS, 0))
        self.assertEqual(self._new_renewal_threads(), [])
