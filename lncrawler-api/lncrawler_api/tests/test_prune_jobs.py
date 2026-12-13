"""`prune_jobs`: terminal Job rows past the retention window are deleted.

A completed verify job finishes as ``search_completed`` (not
``download_completed``), so it needs its own branch in the stale filter; a
completed *search* job keeps the old behaviour and is kept.
"""

import io
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from lncrawler_api.models import Job


def make_job(job_type: str, status: str, *, age_days: int) -> Job:
    job = Job.objects.create(
        job_type=job_type,
        status=status,
        query="{}",
        search_results={"scorecard_path": "/srv/reports/verify/2026-01-01/a.test.json"},
    )
    # `updated_at` is auto_now on save(); a queryset update sets the age directly.
    Job.objects.filter(pk=job.pk).update(
        updated_at=timezone.now() - timedelta(days=age_days)
    )
    return job


class PruneJobsTests(TestCase):
    def run_prune(self) -> str:
        out = io.StringIO()
        call_command("prune_jobs", "--days", "30", stdout=out)
        return out.getvalue()

    def test_an_old_completed_verify_job_is_deleted(self) -> None:
        job = make_job(Job.JOB_TYPE_VERIFY, Job.STATUS_SEARCH_COMPLETED, age_days=31)

        output = self.run_prune()

        self.assertFalse(Job.objects.filter(pk=job.pk).exists())
        self.assertIn("Deleted 1 old job(s)", output)

    def test_a_recent_completed_verify_job_is_kept(self) -> None:
        job = make_job(Job.JOB_TYPE_VERIFY, Job.STATUS_SEARCH_COMPLETED, age_days=29)

        self.run_prune()

        self.assertTrue(Job.objects.filter(pk=job.pk).exists())

    def test_an_old_completed_search_job_is_kept_as_before(self) -> None:
        job = make_job(Job.JOB_TYPE_SEARCH, Job.STATUS_SEARCH_COMPLETED, age_days=31)

        self.run_prune()

        self.assertTrue(Job.objects.filter(pk=job.pk).exists())

    def test_an_old_download_completed_job_is_still_deleted(self) -> None:
        job = make_job(
            Job.JOB_TYPE_DOWNLOAD, Job.STATUS_DOWNLOAD_COMPLETED, age_days=31
        )

        self.run_prune()

        self.assertFalse(Job.objects.filter(pk=job.pk).exists())
