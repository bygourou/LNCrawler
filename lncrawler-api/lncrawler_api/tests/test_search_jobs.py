"""Tests for reading search jobs while they run and downloading from them."""

import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from lncrawler_api.models import ExternalSource, Job, NovelFromSource
from lncrawler_api.serializers.downloader_serializers import SearchStatusSerializer
from lncrawler_api.services import DownloaderService
from lncrawler_api.services.downloader_helpers import _format_search_results
from lncrawler_api.services.downloader_service import (
    InvalidJobInput,
    InvalidJobState,
)
from lncrawler_api.tests.helpers import make_novel, payload

PARTIAL_RESULTS: dict[str, Any] = {
    "status": "success",
    "results": [
        {
            "index": 0,
            "title": "Solo Leveling",
            "sources": [
                {"index": 0, "url": "http://a.invalid/solo"},
                {"index": 1, "url": "http://b.invalid/solo"},
            ],
        },
    ],
    "partial": True,
}


class SearchSnapshotTests(TestCase):
    def setUp(self) -> None:
        self.job = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
            search_results=PARTIAL_RESULTS,
        )

    def test_results_are_readable_while_searching(self) -> None:
        data = DownloaderService.get_search_results(self.job.id)
        assert data is not None

        self.assertEqual(data["status"], "success")
        self.assertTrue(data["partial"])
        expected = [
            {
                **group,
                "sources": [{**source, "added": False} for source in group["sources"]],
            }
            for group in PARTIAL_RESULTS["results"]
        ]
        self.assertEqual(data["results"], expected)

    def test_no_snapshot_yet_returns_empty_list(self) -> None:
        self.job.search_results = None
        self.job.save(update_fields=["search_results"])

        data = DownloaderService.get_search_results(self.job.id)

        self.assertEqual(data, {"status": "success", "results": [], "partial": True})

    def test_status_counts_source_entries(self) -> None:
        status = SearchStatusSerializer(
            DownloaderService.get_search_status(self.job.id)
        ).data
        self.assertEqual(status["result_count"], 2)

    def test_status_count_is_zero_without_results(self) -> None:
        self.job.search_results = {"status": "success", "direct_novel": True}
        self.job.save(update_fields=["search_results"])

        status = SearchStatusSerializer(
            DownloaderService.get_search_status(self.job.id)
        ).data
        self.assertEqual(status["result_count"], 0)


FLAG_RESULTS: dict[str, Any] = {
    "status": "success",
    "results": [
        {
            "index": 0,
            "title": "Solo Leveling",
            "sources": [
                {"index": 0, "url": "http://a.invalid/solo"},
                {"index": 1, "url": "http://b.invalid/solo/"},
                {"index": 2, "url": "http://c.invalid/solo"},
            ],
        },
    ],
    "partial": True,
}


class FlagExistingSourcesTests(TestCase):
    def setUp(self) -> None:
        novel = make_novel("Solo Leveling", "solo-leveling")
        external = ExternalSource.objects.create(source_name="flag-site")
        for slug, url in (
            ("a", "http://a.invalid/solo"),
            ("b", "http://b.invalid/solo"),
        ):
            NovelFromSource.objects.create(
                novel=novel,
                external_source=external,
                title="Solo Leveling",
                source_url=url,
                source_slug=slug,
                language="en",
            )
        self.job = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
            search_results=FLAG_RESULTS,
        )

    def sources_of(self, data: dict[str, Any] | None) -> Any:
        assert data is not None
        return data["results"][0]["sources"]

    def test_known_url_is_flagged_as_added(self) -> None:
        data = DownloaderService.get_search_results(self.job.id)

        self.assertIs(self.sources_of(data)[0]["added"], True)

    def test_trailing_slash_variant_is_flagged_as_added(self) -> None:
        data = DownloaderService.get_search_results(self.job.id)

        self.assertIs(self.sources_of(data)[1]["added"], True)

    def test_unknown_url_is_not_flagged(self) -> None:
        data = DownloaderService.get_search_results(self.job.id)

        self.assertIs(self.sources_of(data)[2]["added"], False)

    def test_completed_search_is_flagged_too(self) -> None:
        self.job.status = Job.STATUS_SEARCH_COMPLETED
        self.job.save(update_fields=["status"])

        data = DownloaderService.get_search_results(self.job.id)

        flags = [source["added"] for source in self.sources_of(data)]
        self.assertEqual(flags, [True, True, False])

    def test_stored_snapshot_is_not_mutated(self) -> None:
        DownloaderService.get_search_results(self.job.id)

        self.job.refresh_from_db()
        self.assertEqual(self.job.search_results, FLAG_RESULTS)
        assert self.job.search_results is not None
        self.assertNotIn("added", self.job.search_results["results"][0]["sources"][0])

    def test_flag_lookup_is_one_query_whatever_the_source_count(self) -> None:
        # One query fetches the job and one covers every source url.
        with self.assertNumQueries(2):
            DownloaderService.get_search_results(self.job.id)

        bulk = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="bulk",
            search_results={
                "status": "success",
                "results": [
                    {
                        "index": 0,
                        "title": "Bulk",
                        "sources": [
                            {"index": i, "url": f"http://bulk{i}.invalid/novel"}
                            for i in range(50)
                        ],
                    }
                ],
                "partial": True,
            },
        )
        with self.assertNumQueries(2):
            DownloaderService.get_search_results(bulk.id)

    def test_no_urls_skips_the_flag_lookup(self) -> None:
        self.job.search_results = None
        self.job.save(update_fields=["search_results"])

        with self.assertNumQueries(1):
            DownloaderService.get_search_results(self.job.id)


class FormatSearchResultsTests(TestCase):
    def test_cover_is_kept_only_when_present(self) -> None:
        app = SimpleNamespace(
            search_results=[
                {
                    "title": "Solo Leveling",
                    "novels": [
                        {
                            "url": "http://a.invalid/solo",
                            "cover": "http://a.invalid/cover.jpg",
                        },
                        {"url": "http://b.invalid/solo", "cover": None},
                    ],
                },
            ]
        )

        results = _format_search_results(app)

        sources = results[0]["sources"]
        self.assertEqual(sources[0]["cover"], "http://a.invalid/cover.jpg")
        self.assertNotIn("cover", sources[1])


class StartDownloadFromSearchTests(TestCase):
    def setUp(self) -> None:
        self.search_job = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
            search_results=PARTIAL_RESULTS,
        )

    def test_url_while_searching_starts_a_new_download_job(self) -> None:
        download = DownloaderService.start_download(
            self.search_job.id, novel_url="http://a.invalid/solo"
        )

        self.assertNotEqual(download.id, self.search_job.id)
        download.refresh_from_db()
        self.assertEqual(download.job_type, Job.JOB_TYPE_DOWNLOAD)
        self.assertEqual(download.status, Job.STATUS_CREATED)
        self.assertEqual(download.query, "solo leveling")
        self.assertEqual(download.target_url, "http://a.invalid/solo")

        self.search_job.refresh_from_db()
        self.assertEqual(self.search_job.status, Job.STATUS_SEARCHING)
        self.assertEqual(self.search_job.search_results, PARTIAL_RESULTS)

    def test_url_not_in_results_is_rejected(self) -> None:
        with self.assertRaises(InvalidJobInput) as ctx:
            DownloaderService.start_download(
                self.search_job.id, novel_url="http://c.invalid/solo"
            )

        self.assertEqual(
            ctx.exception.detail, "Selected novel is not in the search results"
        )
        self.assertEqual(Job.objects.count(), 1)

    def test_indices_while_searching_are_rejected(self) -> None:
        with self.assertRaises(InvalidJobState) as ctx:
            DownloaderService.start_download(self.search_job.id)

        self.assertEqual(
            ctx.exception.detail, "Cannot start download: search not completed"
        )
        self.assertEqual(ctx.exception.context, {"current_status": "Searching"})

    def test_completed_search_with_url_reuses_the_job(self) -> None:
        self.search_job.status = Job.STATUS_SEARCH_COMPLETED
        self.search_job.save(update_fields=["status"])

        download = DownloaderService.start_download(
            self.search_job.id, novel_url="http://b.invalid/solo"
        )

        self.assertEqual(download.id, self.search_job.id)
        self.search_job.refresh_from_db()
        self.assertEqual(self.search_job.target_url, "http://b.invalid/solo")
        self.assertEqual(self.search_job.job_type, Job.JOB_TYPE_DOWNLOAD)


FAKE_SOURCES = [
    {"url": "http://a.invalid/solo", "info": "Webnovel", "title": "Solo Leveling"},
    {"url": "http://b.invalid/solo", "info": "NovelUpdates", "title": "Solo Leveling"},
    {"url": "http://c.invalid/solo", "info": "Mirror", "title": "Solo Leveling"},
]


class FakeApp:
    """Stands in for the crawler App and finds one source per step."""

    def __init__(self) -> None:
        self.progress = 0
        self.crawler = None
        self.crawler_links: list[Any] = []
        self.search_results: list[Any] = []
        # Set by the test when the monitor thread has written a partial snapshot. The search
        # waits on it between steps instead of sleeping past the monitor's interval: on a
        # loaded box a fixed 1.3 s sometimes elapsed before the thread was scheduled at all.
        self.partial_written = threading.Event()

    def prepare_search(self) -> None:
        self.crawler = None
        self.crawler_links = [1, 2, 3]

    def search_novel(self) -> None:
        for step in range(1, len(FAKE_SOURCES) + 1):
            self.progress = step
            self.search_results = [
                {"title": "Solo Leveling", "novels": FAKE_SOURCES[:step]}
            ]
            if step < len(FAKE_SOURCES):
                # The monitor writes the partial snapshot from its own thread; the deadline
                # only keeps a broken monitor from hanging the run.
                self.partial_written.wait(timeout=30)

    def cancel(self) -> None:
        pass

    def destroy(self) -> None:
        pass


class DownloaderViewShapeTests(TestCase):
    """The downloader endpoints return serializers, not envelopes."""

    def test_list_jobs_returns_the_paginated_envelope(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        response = self.client.get(reverse("api:list_jobs"))
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(
            set(body), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(body["count"], 1)
        self.assertEqual([item["id"] for item in body["results"]], [str(job.id)])

    def test_list_jobs_bad_page_size_is_400_and_past_last_page_404(self) -> None:
        Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        url = reverse("api:list_jobs")
        self.assertEqual(self.client.get(url, {"page_size": 101}).status_code, 400)
        self.assertEqual(self.client.get(url, {"page": 2}).status_code, 404)

    def test_job_details_returns_the_job(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        response = self.client.get(reverse("api:job_details", args=[job.id]))
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(body["id"], str(job.id))
        self.assertEqual(body["status"], Job.STATUS_CREATED)
        self.assertNotIn("job", body)

    def test_cancel_job_is_204_with_no_body(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        response = self.client.post(reverse("api:cancel_job", args=[job.id]))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)

    def test_search_status_and_results_shapes(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
            search_results=PARTIAL_RESULTS,
        )
        status_response = self.client.get(
            reverse("api:get_search_status", args=[job.id])
        )
        self.assertEqual(status_response.status_code, 200)
        status_body = payload(status_response)
        self.assertEqual(status_body["status"], Job.STATUS_SEARCHING)
        self.assertEqual(status_body["result_count"], 2)
        self.assertFalse(status_body["search_completed"])

        results_response = self.client.get(
            reverse("api:get_search_results", args=[job.id])
        )
        self.assertEqual(results_response.status_code, 200)
        results_body = payload(results_response)
        self.assertNotIn("status", results_body)
        self.assertTrue(results_body["is_partial"])
        self.assertEqual(
            results_body["results"][0]["sources"][0]["url"],
            "http://a.invalid/solo",
        )
        self.assertFalse(results_body["results"][0]["sources"][0]["added"])

    def test_download_status_and_results_shapes(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_DOWNLOAD_COMPLETED,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            selected_novel={"title": "Solo", "chapters": 3},
            output_path="solo-out",
            output_files=[],
            output_slug="solo/site",
        )
        status_response = self.client.get(
            reverse("api:get_download_status", args=[job.id])
        )
        self.assertEqual(status_response.status_code, 200)
        status_body = payload(status_response)
        self.assertNotIn("status", status_body)
        self.assertEqual(status_body["job_status"], Job.STATUS_DOWNLOAD_COMPLETED)
        self.assertTrue(status_body["download_completed"])

        results_response = self.client.get(
            reverse("api:get_download_results", args=[job.id])
        )
        self.assertEqual(results_response.status_code, 200)
        results_body = payload(results_response)
        self.assertNotIn("status", results_body)
        self.assertEqual(results_body["output_slug"], "solo/site")
        self.assertEqual(results_body["selected_novel"]["title"], "Solo")


class SearchMonitorTests(TransactionTestCase):
    """Runs the whole search, so the monitor thread must see committed rows."""

    def setUp(self) -> None:
        self.job = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
        )

    def test_monitor_writes_partial_snapshots_during_search(self) -> None:
        original_update = Job.update_search_results
        written = []

        app = FakeApp()

        def record(job: Job, results: dict[str, Any]) -> None:
            written.append(results)
            if results.get("partial"):
                app.partial_written.set()
            return original_update(job, results)

        with (
            patch(
                "lncrawler_api.services.downloader_service._load_app",
                return_value=lambda: app,
            ),
            patch.object(DownloaderService, "_setup_django"),
            patch.object(Job, "update_search_results", record),
        ):
            DownloaderService._run_search_process(self.job.id, "solo leveling")

        self.job.refresh_from_db()
        partial = [results for results in written if results.get("partial")]
        self.assertTrue(any(results["results"] for results in partial))

        self.assertEqual(self.job.status, Job.STATUS_SEARCH_COMPLETED)
        self.assertNotIn("partial", written[-1])
        assert self.job.search_results is not None
        self.assertNotIn("partial", self.job.search_results)
        self.assertEqual(
            len(self.job.search_results["results"][0]["sources"]), len(FAKE_SOURCES)
        )


class SlowSearchApp:
    """Finds one source per second until cancelled."""

    def __init__(self) -> None:
        self.progress = 0
        self.crawler = None
        self.crawler_links: list[Any] = []
        self.search_results: list[Any] = []
        self.cancel_calls = 0
        self._cancelled = threading.Event()
        # Set as soon as the search is in its loop: the test cancels from that point instead of
        # sleeping a fixed 1.5 s, which under load could land after the search had finished.
        self.started = threading.Event()

    def prepare_search(self) -> None:
        self.crawler_links = [1, 2, 3]

    def search_novel(self) -> None:
        for step in range(1, len(FAKE_SOURCES) + 1):
            self.started.set()
            if self._cancelled.wait(1.0):
                return
            self.progress = step
            self.search_results = [
                {"title": "Solo Leveling", "novels": FAKE_SOURCES[:step]}
            ]

    def cancel(self) -> None:
        self.cancel_calls += 1
        self._cancelled.set()

    def destroy(self) -> None:
        pass


class SearchCancelTests(TransactionTestCase):
    """A search cancelled mid-run must stop the app and keep its FAILED status."""

    def test_cancel_stops_the_app_and_keeps_failed_status(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_CREATED,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
        )
        app = SlowSearchApp()
        original_update = Job.update_search_results
        written = []

        def record(job: Job, results: dict[str, Any]) -> None:
            written.append(results)
            original_update(job, results)

        with (
            patch(
                "lncrawler_api.services.downloader_service._load_app",
                return_value=lambda: app,
            ),
            patch.object(DownloaderService, "_setup_django"),
            patch.object(Job, "update_search_results", record),
        ):
            worker = threading.Thread(
                target=DownloaderService._run_search_process,
                args=(job.id, "solo leveling"),
            )
            worker.start()
            self.assertTrue(app.started.wait(30), "the search never started")
            Job.objects.filter(pk=job.id).update(status=Job.STATUS_FAILED)
            # The monitor is what cancels the app, one poll later; wait for it rather
            # than hoping a fixed sleep outlasted it.
            self.assertTrue(
                app._cancelled.wait(30),
                "the monitor never cancelled the search",
            )
            worker.join(timeout=30)

        self.assertFalse(worker.is_alive())
        self.assertGreaterEqual(app.cancel_calls, 1)
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        self.assertTrue(all(results.get("partial") for results in written))
