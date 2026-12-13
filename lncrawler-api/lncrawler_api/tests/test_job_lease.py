"""The job process's lease renewal and attempt fence."""

import time
from datetime import timedelta

from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from lncrawler_api.models import Job
from lncrawler_api.services import job_lease


def make_job(
    attempt: int = 1, lease_seconds: int = 60, status: str = Job.STATUS_DOWNLOADING
) -> Job:
    return Job.objects.create(
        job_type=Job.JOB_TYPE_DOWNLOAD,
        status=status,
        attempt=attempt,
        lease_until=timezone.now() + timedelta(seconds=lease_seconds),
    )


class RenewTests(TestCase):
    def test_the_owning_attempt_extends_the_lease(self) -> None:
        job = make_job(attempt=3, lease_seconds=10)
        self.assertTrue(job_lease.renew(job.pk, 3, 300))
        job.refresh_from_db()
        assert job.lease_until is not None  # narrowing for mypy; set by make_job
        remaining = (job.lease_until - timezone.now()).total_seconds()
        self.assertAlmostEqual(remaining, 300, delta=10)

    def test_a_reclaimed_attempt_cannot_extend_the_lease(self) -> None:
        job = make_job(attempt=2, lease_seconds=10)
        before = job.lease_until
        self.assertFalse(job_lease.renew(job.pk, 1, 300))
        job.refresh_from_db()
        self.assertEqual(job.lease_until, before)

    def test_current_attempt_reads_the_claim_and_tolerates_a_missing_job(self) -> None:
        job = make_job(attempt=7)
        self.assertEqual(job_lease.current_attempt(job.pk), 7)
        self.assertIsNone(
            job_lease.current_attempt("00000000-0000-0000-0000-000000000000")
        )

    def test_without_a_pin_nothing_is_fenced(self) -> None:
        # API and admin code load the row outside a claim: there is no attempt to fence on,
        # and a "fence" comparing the row against itself would only pretend to guard.
        self.addCleanup(job_lease.unpin)
        job = make_job(attempt=4)
        job_lease.pin(4)
        self.assertEqual(job_lease.load(job.pk).fence_attempt, 4)
        self.assertIsNone(
            job_lease.load_or_none("00000000-0000-0000-0000-000000000000")
        )
        job_lease.unpin()
        self.assertIsNone(job_lease.load(job.pk).fence_attempt)


class FenceTests(TestCase):
    """A write from an attempt that no longer owns the job must not land."""

    def setUp(self) -> None:
        self.addCleanup(job_lease.unpin)

    def _claimed(self, attempt: int = 2) -> Job:
        """A claimed job in this process: the pin is what run_crawler_job did at startup."""
        job = make_job(attempt=attempt)
        job_lease.pin(attempt)
        return job

    def test_a_stale_attempt_cannot_write_the_status(self) -> None:
        job = self._claimed()
        stale = job_lease.load(job.pk)
        Job.objects.filter(pk=job.pk).update(attempt=3)  # reclaimed and claimed again
        stale.update_status(Job.STATUS_FAILED, "zombie")
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_DOWNLOADING)
        self.assertIsNone(job.error_message)

    def test_a_stale_attempt_cannot_write_the_progress(self) -> None:
        job = self._claimed()
        stale = job_lease.load(job.pk)
        Job.objects.filter(pk=job.pk).update(attempt=3)
        stale.update_progress(99, 100)
        stale.save_fenced(["import_message"])
        job.refresh_from_db()
        self.assertEqual(job.progress, 0)
        self.assertEqual(job.total_items, 0)

    def test_a_stale_attempt_cannot_write_the_status_transition(self) -> None:
        # The downloader's own status writes: `filter(..., attempt=job.attempt)` on a fenced
        # instance, which is what makes the guard real (a re-read would match itself).
        job = self._claimed()
        stale = job_lease.load(job.pk)
        Job.objects.filter(pk=job.pk).update(attempt=3)
        written = Job.objects.filter(
            pk=stale.pk, status=Job.STATUS_DOWNLOADING, attempt=stale.attempt
        ).update(status=Job.STATUS_DOWNLOAD_COMPLETED, lease_until=None)
        self.assertEqual(written, 0)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_DOWNLOADING)

    def test_a_stale_attempt_cannot_register_the_crawl(self) -> None:
        # folder_guard.register_crawl writes Job.novel through the fence.
        from lncrawler_api.services.folder_guard import FolderBusy, register_crawl
        from lncrawler_api.tests.helpers import bare_novel

        job = self._claimed()
        stale = job_lease.load(job.pk)
        Job.objects.filter(pk=job.pk).update(attempt=3)
        with self.assertRaises(FolderBusy):
            register_crawl(stale, bare_novel("fenced", "fenced"))
        job.refresh_from_db()
        self.assertIsNone(job.novel_id)

    def test_the_owning_attempt_writes_normally(self) -> None:
        job = self._claimed()
        mine = job_lease.load(job.pk)
        mine.update_progress(5, 10, "chapters")
        mine.update_status(Job.STATUS_DOWNLOAD_COMPLETED)
        job.refresh_from_db()
        self.assertEqual((job.progress, job.total_items), (5, 10))
        self.assertEqual(job.status, Job.STATUS_DOWNLOAD_COMPLETED)

    def test_an_unfenced_instance_still_saves(self) -> None:
        # API and admin code load the row without a claim; their writes must keep working.
        job = make_job(attempt=2)
        job.update_status(Job.STATUS_FAILED, "cancelled by user")
        job.update_search_results({"status": "success"})
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        self.assertEqual(job.error_message, "cancelled by user")
        self.assertEqual(job.search_results, {"status": "success"})


class RenewalStopsAfterTests(TestCase):
    def test_a_finished_attempt_cannot_renew_its_lease(self) -> None:
        for status in Job.TERMINAL_STATUSES:
            with self.subTest(status=status):
                job = make_job(attempt=1, lease_seconds=-5, status=status)
                self.assertFalse(job_lease.renew(job.pk, 1, 300))
                job.refresh_from_db()
                assert (
                    job.lease_until is not None
                )  # narrowing for mypy; set by make_job
                self.assertLess(job.lease_until, timezone.now())


class LeaseReleaseTests(TestCase):
    def test_a_finished_job_releases_its_lease(self) -> None:
        job = make_job()
        job.update_status(Job.STATUS_DOWNLOAD_COMPLETED)
        job.refresh_from_db()
        self.assertIsNone(job.lease_until)

    def test_a_failed_job_releases_its_lease(self) -> None:
        job = make_job()
        job.update_status(Job.STATUS_FAILED, "boom")
        job.refresh_from_db()
        self.assertIsNone(job.lease_until)

    def test_a_running_job_keeps_its_lease(self) -> None:
        job = make_job()
        before = job.lease_until
        job.update_status(Job.STATUS_DOWNLOADING)
        job.refresh_from_db()
        self.assertEqual(job.lease_until, before)


class RenewalThreadTests(TransactionTestCase):
    def setUp(self) -> None:
        # `start_renewal` pins the claim attempt process-wide, and nothing unpins it: left
        # set, every later `job_lease.load()` in this process would answer with this test's
        # job (attempt=1), so a fenced write on a fresh job would match nothing.
        self.addCleanup(job_lease.unpin)

    def test_the_thread_extends_the_lease_until_it_is_stopped(self) -> None:
        job = make_job(attempt=1, lease_seconds=-5)  # already expired
        stop = job_lease.start_renewal(job.pk, 1, every=0.01, seconds=600)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job.refresh_from_db()
                assert (
                    job.lease_until is not None
                )  # narrowing for mypy; set by make_job
                if job.lease_until > timezone.now() + timedelta(seconds=60):
                    break
                time.sleep(0.02)
            assert job.lease_until is not None  # narrowing for mypy; set by make_job
            self.assertGreater(job.lease_until, timezone.now() + timedelta(seconds=60))
        finally:
            stop.set()

    def test_the_thread_stops_when_the_attempt_is_reclaimed(self) -> None:
        job = make_job(attempt=1, lease_seconds=-5)
        Job.objects.filter(pk=job.pk).update(attempt=2)
        with self.assertLogs("lncrawler_api", level="WARNING") as logs:
            stop = job_lease.start_renewal(job.pk, 1, every=0.01, seconds=600)
            time.sleep(0.2)
            stop.set()
        self.assertTrue(any("no longer attempt" in line for line in logs.output))
        job.refresh_from_db()
        assert job.lease_until is not None  # narrowing for mypy; set by make_job
        self.assertLess(job.lease_until, timezone.now())
