"""``Job.host`` is set when a download job is created.

The claim rule runs at most one download job per host, and reads this column; the v3
backfill fills the rows that predate it, so everything created from now on must
carry it. Search and epub jobs fetch from no site and stay NULL.
"""

from django.test import TestCase

from lncrawler_api.models import HarvestCandidate, Job
from lncrawler_api.services import harvest_service
from lncrawler_api.services.downloader_service import DownloaderService


class DirectDownloadHostTests(TestCase):
    def test_a_direct_download_names_its_host(self) -> None:
        result = DownloaderService.start_direct_download(
            "https://www.NovelFull.com/novel/x"
        )
        job = Job.objects.get(id=result["job_id"])
        self.assertEqual(job.job_type, Job.JOB_TYPE_DOWNLOAD)
        self.assertEqual(job.host, "novelfull.com")

    def test_a_search_job_turned_into_a_download_gains_the_host(self) -> None:
        # The same row changes job type (a search result the user chose), so the host must be
        # written on that path too, not only on creation.
        job = Job.objects.create(job_type=Job.JOB_TYPE_SEARCH, query="some query")
        DownloaderService.start_direct_download(
            "https://ranobes.example/novel/y", job=job
        )
        job.refresh_from_db()
        self.assertEqual(job.job_type, Job.JOB_TYPE_DOWNLOAD)
        self.assertEqual(job.host, "ranobes.example")

    def test_a_url_without_a_host_leaves_it_null(self) -> None:
        # NULL means "fetches from no site" to the claim rule; an empty string would look like
        # a host of its own and never be claimed.
        result = DownloaderService.start_direct_download("not a url")
        self.assertIsNone(Job.objects.get(id=result["job_id"]).host)

    def test_a_search_job_has_no_host(self) -> None:
        job = DownloaderService.start_search("some query")
        self.assertEqual(job.job_type, Job.JOB_TYPE_SEARCH)
        self.assertIsNone(job.host)


class HarvestJobHostTests(TestCase):
    def test_a_harvested_job_names_its_host(self) -> None:
        config = harvest_service.get_config()
        config.enabled = True
        config.max_concurrent = 2
        config.save()
        HarvestCandidate.objects.create(
            source_name="nineheavens.org",
            novel_url="https://nineheavens.org/novel/z",
            title="z",
        )
        self.assertEqual(harvest_service.enqueue_ready(config), 1)
        job = Job.objects.get(query__startswith="harvest:")
        self.assertEqual(job.host, "nineheavens.org")
