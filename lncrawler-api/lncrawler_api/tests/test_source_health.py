"""Site health at the end of a download job.

The state machine is tested through ``finish_download_job`` (what ``run_crawler_job`` calls),
not only through the writers. One test class runs two real crawl-level failures: a local
HTTP server answering 503, and a host that does not resolve (``.invalid``, RFC 2606).
"""

import http.server
import threading
from datetime import timedelta
from typing import Any
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from lncrawler_api.models import (
    ExternalSource,
    HarvestCandidate,
    Job,
    Novel,
    NovelFromSource,
)
from lncrawler_api.services import harvest_service, source_health
from lncrawler_api.services.importer import _record_anomaly
from lncrawler_api.tests.helpers import bare_novel, make_source
from lncrawler_api.utils.lncrawler_paths import job_host

HTTP_MESSAGE = "HTTP Error 503: Service Unavailable"


class HealthTestCase(TestCase):
    def setUp(self) -> None:
        self.external = ExternalSource.objects.create(
            source_name="site.example", key="site.example"
        )
        self.novel = bare_novel("health-novel")
        self.source = make_source(
            self.novel,
            external=self.external,
            source_url="https://site.example/novel",
        )

    def _job(
        self,
        status: str = Job.STATUS_FAILED,
        message: str | None = HTTP_MESSAGE,
        **fields: Any,
    ) -> Job:
        fields.setdefault("job_type", Job.JOB_TYPE_DOWNLOAD)
        return Job.objects.create(
            status=status,
            target_url="https://site.example/novel",
            host="site.example",
            error_message=message,
            **fields,
        )

    def _finish(self, **kwargs: Any) -> ExternalSource | None:
        job = self._job(**kwargs)
        return source_health.finish_download_job(job.pk)

    def _finish_source(self, **kwargs: Any) -> ExternalSource:
        """``_finish`` for the cases that must land: fails the test if nothing was written."""
        source = self._finish(**kwargs)
        assert source is not None  # narrowing for mypy
        return source

    def _reload(self) -> ExternalSource:
        self.external.refresh_from_db()
        return self.external


class FailureCounterTests(HealthTestCase):
    def test_the_first_failure_counts_and_starts_the_streak(self) -> None:
        source = self._finish_source()
        self.assertEqual(source.consecutive_failures, 1)
        self.assertEqual(source.last_failure_kind, "http")
        self.assertIsNotNone(source.failing_since)
        self.assertIsNone(source.paused_until)
        self.assertIsNone(source.last_success_at)
        self.assertEqual(source.status, "alive")

    def test_two_failures_do_not_pause(self) -> None:
        self._finish()
        source = self._finish_source()
        self.assertEqual(source.consecutive_failures, 2)
        self.assertIsNone(source.paused_until)

    def test_the_third_failure_pauses_for_an_hour(self) -> None:
        self._finish()
        self._finish()
        before = timezone.now()
        source = self._finish_source()
        self.assertEqual(source.consecutive_failures, 3)
        assert source.paused_until is not None  # narrowing for mypy
        self.assertAlmostEqual(
            (source.paused_until - before).total_seconds(), 3600, delta=30
        )

    def test_each_further_failure_doubles_the_pause(self) -> None:
        pauses: list[int | None] = []
        for _ in range(5):
            before = timezone.now()
            source = self._finish_source()
            paused_until = source.paused_until
            if paused_until is None:
                pauses.append(None)
            else:
                pauses.append(round((paused_until - before).total_seconds()))
        self.assertEqual(pauses, [None, None, 3600, 7200, 14400])

    def test_the_pause_is_capped_at_seven_days(self) -> None:
        for _ in range(12):
            source = self._finish_source()
        a_week = timedelta(days=7).total_seconds()
        assert source.paused_until is not None  # narrowing for mypy
        self.assertLessEqual(
            (source.paused_until - timezone.now()).total_seconds(), a_week
        )
        self.assertGreater(
            (source.paused_until - timezone.now()).total_seconds(), a_week - 60
        )

    def test_the_streak_keeps_its_first_failing_since(self) -> None:
        first = self._finish_source()
        failing_since = first.failing_since
        source = self._finish_source()
        self.assertEqual(source.failing_since, failing_since)

    def test_kinds_are_the_five_of_the_spec(self) -> None:
        self.assertEqual(
            set(source_health.FAILURE_KINDS),
            {"dns", "http", "zero_chapters", "anomaly", "other"},
        )


class SuccessTests(HealthTestCase):
    def test_a_success_resets_the_counters_and_the_pause(self) -> None:
        for _ in range(4):
            self._finish()
        source = self._finish_source(status=Job.STATUS_DOWNLOAD_COMPLETED, message=None)
        self.assertEqual(source.consecutive_failures, 0)
        self.assertIsNone(source.failing_since)
        self.assertIsNone(source.paused_until)
        self.assertIsNotNone(source.last_success_at)
        self.assertEqual(source.status, "alive")

    def test_a_success_revives_a_dead_site(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(status="dead")
        source = self._finish_source(status=Job.STATUS_DOWNLOAD_COMPLETED, message=None)
        self.assertEqual(source.status, "alive")

    def test_a_success_does_not_clear_disabled(self) -> None:
        # `disabled` comes only from the registry, never from health.
        ExternalSource.objects.filter(pk=self.external.pk).update(status="disabled")
        source = self._finish_source(status=Job.STATUS_DOWNLOAD_COMPLETED, message=None)
        self.assertEqual(source.status, "disabled")
        self.assertEqual(source.consecutive_failures, 0)


class FailureKindsTests(HealthTestCase):
    def test_a_dns_message_is_kind_dns_and_logs_the_host(self) -> None:
        # The unresolved host is a log line, not a column on the source.
        with self.assertLogs("lncrawler_api", "INFO") as logs:
            source = self._finish_source(
                message="Failed to perform, curl: (6) Could not resolve host: site.example",
            )
        self.assertEqual(source.last_failure_kind, "dns")
        self.assertTrue(
            any(
                "DNS failure for site.example: site.example did not resolve" in line
                for line in logs.output
            ),
            logs.output,
        )

    def test_an_http_message_is_kind_http(self) -> None:
        source = self._finish_source(
            message="Download process error: HTTP Error 404: Not Found"
        )
        self.assertEqual(source.last_failure_kind, "http")

    def test_an_empty_crawl_is_kind_zero_chapters(self) -> None:
        source = self._finish_source(
            message="Download completed but import failed: nothing",
            selected_novel={"chapters": 0},
        )
        self.assertEqual(source.last_failure_kind, "zero_chapters")

    def test_an_unrecognized_failure_is_kind_other(self) -> None:
        source = self._finish_source(message="Download process error: something odd")
        self.assertEqual(source.last_failure_kind, "other")

    def test_a_status_code_from_a_report_is_kind_http(self) -> None:
        source = self._finish_source(
            message="Download process error: status_code=503 for https://site.example/novel"
        )
        self.assertEqual(source.last_failure_kind, "http")

    def test_a_number_in_a_chapter_url_is_not_kind_http(self) -> None:
        # `\b[45]\d\d\b` read the `404` in this link as an HTTP 4xx and hid the real kind.
        source = self._finish_source(
            message=(
                "Download completed but import failed: the table of contents came back "
                "empty (last page https://site.example/chapter-404)"
            ),
            selected_novel={"chapters": 0},
        )
        self.assertEqual(source.last_failure_kind, "zero_chapters")

    def test_curls_throughput_text_is_not_kind_http(self) -> None:
        # curl: (28) "Less than 400 bytes/sec" is a timeout, not a 4xx from the site.
        source = self._finish_source(
            message="Failed to perform, curl: (28) Operation too slow. Less than 400 bytes/sec"
        )
        self.assertEqual(source.last_failure_kind, "other")

    def test_a_zero_chapter_import_that_completed_is_a_failure(self) -> None:
        source = self._finish_source(
            status=Job.STATUS_DOWNLOAD_COMPLETED,
            message=None,
            selected_novel={"chapters": 0},
        )
        self.assertEqual(source.consecutive_failures, 1)
        self.assertEqual(source.last_failure_kind, "zero_chapters")

    def test_a_cancelled_job_is_not_a_site_failure(self) -> None:
        self.assertIsNone(self._finish(message="Job cancelled by user"))
        self.assertEqual(self._reload().consecutive_failures, 0)

    def test_a_busy_folder_is_not_a_site_failure(self) -> None:
        self.assertIsNone(self._finish(message="This novel is busy, try again later."))
        self.assertEqual(self._reload().consecutive_failures, 0)

    def test_an_unsupported_url_is_not_a_site_failure(self) -> None:
        self.assertIsNone(
            self._finish(message="No crawler available for host: x.example")
        )
        self.assertEqual(self._reload().consecutive_failures, 0)


class AnomalyTests(HealthTestCase):
    def test_the_anomaly_writer_of_the_importer_is_the_one_that_counts(self) -> None:
        # 1.4's guard writes the counter itself (its write has to outlive the rolled-back
        # import); the end-of-job writer must not count the same crawl twice.
        _record_anomaly(self.external.pk)
        source = self._finish_source(
            message=(
                "Download completed but import failed: import skipped by the anomaly "
                "guard: the table of contents came back empty"
            )
        )
        self.assertEqual(source.consecutive_failures, 1)
        self.assertEqual(source.last_failure_kind, "anomaly")

    def test_three_anomalies_pause_the_site(self) -> None:
        for _ in range(3):
            _record_anomaly(self.external.pk)
            source = self._finish_source(
                message="import skipped by the anomaly guard: fewer chapters"
            )
        self.assertEqual(source.consecutive_failures, 3)
        self.assertEqual(source.last_failure_kind, "anomaly")
        self.assertIsNotNone(source.paused_until)

    def test_a_zero_chapter_guard_failure_is_not_double_counted_either(self) -> None:
        _record_anomaly(self.external.pk)
        source = self._finish_source(
            message="import skipped by the anomaly guard: the table of contents came back empty",
            selected_novel={"chapters": 0},
        )
        self.assertEqual(source.consecutive_failures, 1)
        self.assertEqual(source.last_failure_kind, "anomaly")

    def test_an_anomaly_whose_counter_rolled_back_is_counted_once_here(self) -> None:
        # `run_import` wraps the import in a transaction, so the guard's write can roll back
        # with it: the end-of-job writer must then record the failure itself, not skip it.
        source = self._finish_source(
            message="import skipped by the anomaly guard: fewer chapters",
        )
        self.assertEqual(source.consecutive_failures, 1)
        self.assertEqual(source.last_failure_kind, "anomaly")

    def test_an_anomaly_after_http_failures_is_not_taken_for_the_guard_write(
        self,
    ) -> None:
        # A counter above zero is not proof the guard's write landed: two http failures then
        # an anomaly whose write rolled back used to freeze the streak at 2, and the site
        # never reached the pause the third failure earns.
        self._finish()
        self._finish()
        source = self._finish_source(
            message="import skipped by the anomaly guard: fewer chapters",
        )
        self.assertEqual(source.consecutive_failures, 3)
        self.assertEqual(source.last_failure_kind, "anomaly")
        self.assertIsNotNone(source.paused_until)


class DeadRuleTests(HealthTestCase):
    def test_a_week_of_dns_failures_kills_the_site(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(
            status="alive",
            consecutive_failures=1,
            failing_since=timezone.now() - timedelta(days=8),
            last_failure_kind="dns",
        )
        source = self._finish_source(message="Could not resolve host: site.example")
        self.assertEqual(source.status, "dead")

    def test_six_days_of_dns_failure_is_not_yet_dead(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(
            consecutive_failures=1,
            failing_since=timezone.now() - timedelta(days=6),
            last_failure_kind="dns",
        )
        source = self._finish_source(message="Could not resolve host: site.example")
        self.assertEqual(source.status, "alive")

    def test_the_dns_rule_needs_dns_as_the_last_kind(self) -> None:
        # Eight days into a dns streak: the rule has to look at the kind that just failed,
        # not at the one the streak started with, so this http failure keeps the site alive.
        ExternalSource.objects.filter(pk=self.external.pk).update(
            consecutive_failures=1,
            failing_since=timezone.now() - timedelta(days=8),
            last_failure_kind="dns",
        )
        source = self._finish_source(message=HTTP_MESSAGE)
        self.assertEqual(source.last_failure_kind, "http")
        self.assertEqual(source.status, "alive")

    def test_thirty_days_without_a_success_kills_the_site(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(
            last_success_at=timezone.now() - timedelta(days=31)
        )
        for _ in range(3):
            source = self._finish_source()
        self.assertEqual(source.status, "dead")

    def test_twenty_nine_days_without_a_success_is_not_yet_dead(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(
            last_success_at=timezone.now() - timedelta(days=29)
        )
        for _ in range(3):
            source = self._finish_source()
        self.assertEqual(source.status, "alive")

    def test_a_site_never_successful_uses_failing_since(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(
            last_success_at=None,
            consecutive_failures=2,
            failing_since=timezone.now() - timedelta(days=31),
        )
        source = self._finish_source()
        self.assertEqual(source.consecutive_failures, 3)
        self.assertEqual(source.status, "dead")

    def test_a_recent_success_keeps_a_failing_site_alive(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(
            last_success_at=timezone.now() - timedelta(days=1)
        )
        for _ in range(4):
            source = self._finish_source()
        self.assertEqual(source.status, "alive")

    def test_a_disabled_site_is_never_marked_dead(self) -> None:
        ExternalSource.objects.filter(pk=self.external.pk).update(
            status="disabled",
            consecutive_failures=1,
            failing_since=timezone.now() - timedelta(days=8),
            last_failure_kind="dns",
        )
        source = self._finish_source(message="Could not resolve host: site.example")
        self.assertEqual(source.status, "disabled")


class JobLookupTests(HealthTestCase):
    def test_a_stale_attempt_writes_nothing(self) -> None:
        job = self._job(attempt=2)
        self.assertIsNone(source_health.finish_download_job(job.pk, attempt=1))
        self.assertEqual(self._reload().consecutive_failures, 0)

    def test_a_running_job_writes_nothing(self) -> None:
        job = self._job(status=Job.STATUS_DOWNLOADING)
        self.assertIsNone(source_health.finish_download_job(job.pk))

    def test_a_non_download_job_writes_nothing(self) -> None:
        job = self._job(job_type=Job.JOB_TYPE_EPUB)
        self.assertIsNone(source_health.finish_download_job(job.pk))

    def test_a_job_of_no_known_site_writes_nothing(self) -> None:
        job = Job.objects.create(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status=Job.STATUS_FAILED,
            target_url="https://unknown.example/x",
            host="unknown.example",
            error_message=HTTP_MESSAGE,
        )
        self.assertIsNone(source_health.finish_download_job(job.pk))

    def test_the_source_is_found_through_the_imported_slug(self) -> None:
        # A crawl that redirected: target_url differs, but the job knows what it imported.
        job = Job.objects.create(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status=Job.STATUS_DOWNLOAD_COMPLETED,
            target_url="https://redirected.example/novel",
            host="redirected.example",
            output_slug=f"{self.novel.slug}/{self.source.source_slug}",
        )
        source = source_health.finish_download_job(job.pk)
        self.assertIsNotNone(source)
        assert source is not None  # narrowing for mypy
        self.assertEqual(source.pk, self.external.pk)


class HarvestPauseTests(TestCase):
    def setUp(self) -> None:
        from lncrawler_api.models import HarvestCandidate, HarvestConfig

        self.config = HarvestConfig.get_solo()
        self.config.enabled = True
        self.config.max_concurrent = 5
        self.config.muted_sources = []
        self.config.save()
        self.candidates = HarvestCandidate

    def _candidate(self, source: str, url: str) -> HarvestCandidate:
        return self.candidates.objects.create(
            source_name=source, novel_url=url, title=url.rsplit("/", 1)[-1]
        )

    def test_a_paused_site_gets_no_harvest_job(self) -> None:
        ExternalSource.objects.create(
            source_name="paused.example",
            paused_until=timezone.now() + timedelta(hours=1),
        )
        self._candidate("paused.example", "https://paused.example/1")
        self._candidate("fine.example", "https://fine.example/1")

        self.assertEqual(harvest_service.enqueue_ready(self.config), 1)
        self.assertEqual(
            list(
                Job.objects.filter(query__startswith="harvest:").values_list(
                    "query", flat=True
                )
            ),
            ["harvest:fine.example"],
        )

    def test_a_pause_that_has_passed_lets_harvest_through(self) -> None:
        ExternalSource.objects.create(
            source_name="was-paused.example",
            paused_until=timezone.now() - timedelta(minutes=1),
        )
        self._candidate("was-paused.example", "https://was-paused.example/1")
        self.assertEqual(harvest_service.enqueue_ready(self.config), 1)

    def test_a_paused_site_is_matched_by_its_key_too(self) -> None:
        ExternalSource.objects.create(
            source_name="folder-name.example",
            key="paused.example",
            paused_until=timezone.now() + timedelta(hours=1),
        )
        self._candidate("paused.example", "https://paused.example/1")
        self.assertEqual(harvest_service.enqueue_ready(self.config), 0)

    def test_a_user_job_still_runs_on_a_paused_site(self) -> None:
        # A user's own download does not come through the feeder and the claim ignores the
        # pause: only harvest respects it.
        from lncrawler_api.services.downloader_service import DownloaderService

        ExternalSource.objects.create(
            source_name="paused.example",
            paused_until=timezone.now() + timedelta(hours=1),
        )
        result = DownloaderService.start_direct_download(
            "https://paused.example/novel/1"
        )
        self.assertEqual(result["status"], "success")
        job = Job.objects.get(pk=result["job_id"])
        self.assertEqual(job.status, Job.STATUS_CREATED)
        self.assertEqual(job.host, "paused.example")


class _DownHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(503)
        self.end_headers()
        self.wfile.write(b"down")

    def log_message(self, format: str, *args: Any) -> None:
        pass


class FailingSiteEndToEndTests(TestCase):
    """A site that answers 503, then one whose name does not resolve, to `dead`.

    Real: the local HTTP server, curl_cffi's request and HTTPError, the DNS resolver for the
    `.invalid` name (RFC 2606: it can never resolve), the failure message, and every DB write.
    Fake: only the "novel page" (a three-line handler), because the crawl itself needs a
    source whose URLs point at it.
    """

    def setUp(self) -> None:
        from lncrawl.core import taskman
        from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

        ensure_crawler_on_path()
        taskman.reset_slowdown()
        self.addCleanup(taskman.reset_slowdown)
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _DownHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/novel"

    def _failing_message(self, url: str) -> str:
        from lncrawl.core.scraper import Scraper

        scraper = Scraper(url)
        self.addCleanup(scraper.close)
        with (
            mock.patch("lncrawl.core.scraper._host_is_public", return_value=True),
            self.assertRaises(Exception) as caught,
        ):
            scraper.get_response(url, timeout=5, max_retries=0)
        return str(caught.exception)

    def _site(self, slug: str, url: str) -> tuple[ExternalSource, NovelFromSource]:
        host = job_host(url)
        assert host is not None  # narrowing for mypy; test URLs name a host
        external = ExternalSource.objects.create(source_name=host, key=host)
        source = make_source(bare_novel(slug), external=external, source_url=url)
        return external, source

    def _failed_job(self, url: str, message: str, novel: Novel | None = None) -> Job:
        return Job.objects.create(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status=Job.STATUS_FAILED,
            target_url=url,
            host=job_host(url),
            error_message=message,
            novel=novel,
        )

    def test_an_http_503_site_is_paused_and_a_dead_dns_site_is_dead(self) -> None:
        # 1. The site answers 503 to the novel page, three crawls in a row.
        message = self._failing_message(self.url)
        self.assertIn("503", message)
        _external, _source = self._site("http-503", self.url)
        for expected in (1, 2, 3):
            job = self._failed_job(self.url, message)
            updated = source_health.finish_download_job(job.pk)
            assert updated is not None  # narrowing for mypy
            self.assertEqual(updated.consecutive_failures, expected)
            self.assertEqual(updated.last_failure_kind, "http")
        assert (
            updated is not None
        )  # narrowing for mypy (assert inside the loop does not leak out)
        self.assertIsNotNone(updated.paused_until)
        assert updated.paused_until is not None  # narrowing for mypy
        remaining = (updated.paused_until - timezone.now()).total_seconds()
        self.assertAlmostEqual(remaining, 3600, delta=60)

        # 2. The paused site is skipped by harvest, and a success brings it back.
        job = Job.objects.create(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status=Job.STATUS_DOWNLOAD_COMPLETED,
            target_url=self.url,
            host=job_host(self.url),
        )
        updated = source_health.finish_download_job(job.pk)
        assert updated is not None  # narrowing for mypy
        self.assertIsNone(updated.paused_until)
        self.assertEqual(updated.consecutive_failures, 0)

        # 3. A site whose name stops resolving: the real resolver's message, dns kind,
        #    and death after a week of it.
        dead_url = "http://lncrawler-agent13.invalid/novel"
        dns_message = self._failing_message(dead_url)
        self.assertIn("resolve", dns_message.lower())
        dead_external, _dead_source = self._site("dead-dns", dead_url)
        job = self._failed_job(dead_url, dns_message)
        updated = source_health.finish_download_job(job.pk)
        assert updated is not None  # narrowing for mypy
        self.assertEqual(updated.last_failure_kind, "dns")
        self.assertEqual(updated.status, "alive")

        ExternalSource.objects.filter(pk=dead_external.pk).update(
            failing_since=timezone.now() - timedelta(days=8)
        )
        job = self._failed_job(dead_url, dns_message)
        updated = source_health.finish_download_job(job.pk)
        assert updated is not None  # narrowing for mypy
        self.assertEqual(updated.consecutive_failures, 2)
        self.assertEqual(updated.status, "dead")
