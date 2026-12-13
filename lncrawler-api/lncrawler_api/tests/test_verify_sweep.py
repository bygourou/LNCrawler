"""The adapter sweep: enqueueing verify jobs and running them.

Nothing here touches the network: the enqueuer is tested over DB rows with the
source registry faked (or fail-open), and the dispatch is tested with
``verify_live`` mocked at its import site (``lncrawler_api.verify``, fetched by
the dispatch when the job runs) returning a fake scorecard.

Pinned: one job per enabled source and none for a disabled one, ``host`` set at
creation (the per-host claim rule reads it), the payload's one target (a DB
novel URL, lowest pk with a url, else the source name) and its enqueue-fixed
``sweep_date``, an already-active verify job skipping its source, ``--dry-run``
creating nothing, the ``--source`` subset, and at dispatch: the scorecard file
under ``reports/verify/<date>/`` with dirs created, no job deadline, the job
completing — and a verify job never reaching the search fallback.
"""

import io
import json
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock

from django.core.management import call_command
from django.db.models import QuerySet
from django.test import SimpleTestCase, TestCase, override_settings
from PIL import Image

from lncrawler_api.models import ExternalSource, Job, Novel, NovelFromSource
from lncrawler_api.services.downloader_service import DownloaderService
from lncrawler_api.services.source_registry import RegistryEntry
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path
from lncrawler_api.utils.lncrawler_paths import normalize_source_name
from lncrawler_api.verify import VerifyError
from lncrawler_api.verify import sources as verify_sources

ensure_crawler_on_path()
from lncrawl.core.crawler import Crawler
from lncrawl.models import Chapter, SearchResult, Volume

REGISTRY_FAIL_OPEN = (
    "lncrawler_api.management.commands.enqueue_verify_sweep.load_registry"
)


def make_source(
    name: str,
    *,
    key: str | None = None,
    status: str = "alive",
    urls: Iterable[str] = (),
) -> ExternalSource:
    external = ExternalSource.objects.create(source_name=name, key=key, status=status)
    for index, url in enumerate(urls):
        novel = Novel.objects.create(slug=f"{name}-{index}".replace(".", "-"))
        NovelFromSource.objects.create(
            novel=novel,
            title=f"Novel {index}",
            source_url=url,
            external_source=external,
        )
    return external


def verify_jobs() -> QuerySet[Job, Job]:
    return Job.objects.filter(job_type=Job.JOB_TYPE_VERIFY).order_by("pk")


def payload_of(job: Job) -> dict[str, Any]:
    assert job.query is not None  # narrowing for mypy; every caller enqueues a query
    payload: dict[str, Any] = json.loads(job.query)
    return payload


class EnqueueSweepTests(TestCase):
    def run_command(self, *args: str) -> str:
        out = io.StringIO()
        call_command("enqueue_verify_sweep", *args, stdout=out)
        return out.getvalue()

    def test_one_job_per_enabled_source_with_host_and_one_target(self) -> None:
        make_source(
            "a.test",
            key="a.test",
            urls=("", "https://a.test/novel/first", "https://a.test/novel/second"),
        )
        make_source("b.test", key="b.test")
        make_source("off.test", key="off.test", status="disabled")

        with mock.patch(REGISTRY_FAIL_OPEN, return_value=None):
            output = self.run_command("--date", "2026-12-11")

        jobs = list(verify_jobs())
        self.assertEqual(len(jobs), 2)
        by_key = {payload_of(job)["source_key"]: job for job in jobs}

        with_url = by_key["a.test"]
        self.assertEqual(with_url.status, Job.STATUS_CREATED)
        self.assertEqual(with_url.host, "a.test")
        self.assertEqual(with_url.target_url, "https://a.test/novel/first")
        # Lowest-pk row with a url: the leading empty-url row is skipped, the
        # first real URL wins over the later one.
        self.assertEqual(
            payload_of(with_url),
            {
                "source_key": "a.test",
                "sweep_date": "2026-12-11",
                "url": "https://a.test/novel/first",
            },
        )

        with_name = by_key["b.test"]
        self.assertEqual(with_name.host, "b.test")
        self.assertIsNone(with_name.target_url)
        self.assertEqual(
            payload_of(with_name),
            {"source_key": "b.test", "sweep_date": "2026-12-11", "name": "b.test"},
        )

        self.assertIn("enqueued=2 skipped-active=0 no-target=0 date=2026-12-11", output)

    def test_a_registry_disabled_source_is_excluded_even_when_alive_in_db(self) -> None:
        make_source("a.test", key="a.test")
        make_source("off.test", key="off.test")
        registry = {
            normalize_source_name("a.test"): RegistryEntry(key="a.test", enabled=True),
            normalize_source_name("off.test"): RegistryEntry(
                key="off.test",
                enabled=False,
                disable_kind="dead",
                disable_reason="gone",
            ),
        }
        with mock.patch(REGISTRY_FAIL_OPEN, return_value=registry):
            self.run_command("--date", "2026-12-11")

        self.assertEqual(
            [payload_of(job)["source_key"] for job in verify_jobs()], ["a.test"]
        )

    def test_an_active_verify_job_skips_its_source_but_a_finished_one_does_not(
        self,
    ) -> None:
        make_source("a.test", key="a.test")
        make_source("b.test", key="b.test")
        Job.objects.create(
            job_type=Job.JOB_TYPE_VERIFY,
            status=Job.STATUS_SEARCHING,
            query=json.dumps(
                {"source_key": "a.test", "sweep_date": "2026-12-10", "name": "a.test"}
            ),
            host="a.test",
        )
        Job.objects.create(
            job_type=Job.JOB_TYPE_VERIFY,
            status=Job.STATUS_FAILED,
            query=json.dumps(
                {"source_key": "b.test", "sweep_date": "2026-12-10", "name": "b.test"}
            ),
            error_message="boom",
        )

        with mock.patch(REGISTRY_FAIL_OPEN, return_value=None):
            output = self.run_command("--date", "2026-12-11")

        self.assertIn("enqueued=1 skipped-active=1 no-target=0", output)
        new_jobs = verify_jobs().exclude(status=Job.STATUS_FAILED)
        self.assertEqual(
            [
                payload_of(job)["source_key"]
                for job in new_jobs
                if job.status == Job.STATUS_CREATED
            ],
            ["b.test"],
        )

    def test_dry_run_creates_nothing_and_prints_the_list(self) -> None:
        make_source("a.test", key="a.test", urls=("https://a.test/novel/x",))

        with mock.patch(REGISTRY_FAIL_OPEN, return_value=None):
            output = self.run_command("--date", "2026-12-11", "--dry-run")

        self.assertEqual(verify_jobs().count(), 0)
        self.assertIn(
            "would enqueue a.test host=a.test target=https://a.test/novel/x", output
        )
        self.assertIn("would-enqueue=1 skipped-active=0 no-target=0", output)

    def test_the_source_subset_is_honoured(self) -> None:
        make_source("a.test", key="a.test")
        make_source("b.test", key="b.test")

        with mock.patch(REGISTRY_FAIL_OPEN, return_value=None):
            output = self.run_command(
                "--date", "2026-12-11", "--source", "b.test", "--source", "missing.test"
            )

        self.assertEqual(
            [payload_of(job)["source_key"] for job in verify_jobs()], ["b.test"]
        )
        self.assertIn("enqueued=1", output)


class FakeScorecard:
    def __init__(self, verdict: str = "pass") -> None:
        self._verdict = verdict

    @property
    def passes(self) -> bool:
        return self._verdict == "pass"

    def to_json(self) -> dict[str, Any]:
        return {
            "source": "a.test",
            "mode": "live",
            "verdict": self._verdict,
            "checks": [],
        }


def make_verify_job(payload: dict[str, Any], **kwargs: Any) -> Job:
    return Job.objects.create(
        job_type=Job.JOB_TYPE_VERIFY,
        status=Job.STATUS_SEARCHING,
        query=json.dumps(payload),
        **kwargs,
    )


class VerifyDispatchTests(TestCase):
    def run_dispatch(
        self, job: Job, payload: Any, verify_live: Callable[..., Any]
    ) -> None:
        with (
            mock.patch.object(DownloaderService, "_setup_django", lambda: None),
            mock.patch.object(DownloaderService, "_run_search_process") as search,
            mock.patch("lncrawler_api.verify.verify_live", verify_live),
        ):
            DownloaderService.run_job(str(job.pk), Job.JOB_TYPE_VERIFY, payload)
        search.assert_not_called()

    def test_a_verify_job_writes_its_scorecard_and_completes(self) -> None:
        fake = mock.Mock(return_value=FakeScorecard())
        payload = {
            "source_key": "a.test",
            "sweep_date": "2026-12-11",
            "url": "https://a.test/novel/x",
        }
        job = make_verify_job(
            payload, host="a.test", target_url="https://a.test/novel/x"
        )
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=tmp):
                self.run_dispatch(job, json.dumps(payload), fake)

            scorecard = Path(tmp) / "reports" / "verify" / "2026-12-11" / "a.test.json"
            self.assertTrue(scorecard.is_file())
            self.assertEqual(
                json.loads(scorecard.read_text(encoding="utf-8"))["verdict"], "pass"
            )

        fake.assert_called_once_with(
            "a.test",
            url="https://a.test/novel/x",
            query=None,
            name=None,
            job_deadline=0,
        )
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_SEARCH_COMPLETED)
        self.assertIsNone(job.lease_until)
        assert job.search_results is not None  # narrowing for mypy
        self.assertEqual(job.search_results["verdict"], "pass")
        self.assertTrue(job.search_results["scorecard_path"].endswith("a.test.json"))

    def test_the_name_target_reaches_verify_without_a_url(self) -> None:
        fake = mock.Mock(return_value=FakeScorecard(verdict="fail"))
        payload = {"source_key": "b.test", "sweep_date": "2026-12-11", "name": "b.test"}
        job = make_verify_job(payload, host="b.test")
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=tmp):
                self.run_dispatch(job, payload, fake)
            # A gate-failed scorecard is still the sweep's evidence: the file is
            # written and the job completes (only could-not-run fails it).
            self.assertTrue(
                (
                    Path(tmp) / "reports" / "verify" / "2026-12-11" / "b.test.json"
                ).is_file()
            )

        fake.assert_called_once_with(
            "b.test", url=None, query=None, name="b.test", job_deadline=0
        )
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_SEARCH_COMPLETED)
        assert job.search_results is not None  # narrowing for mypy
        self.assertEqual(job.search_results["verdict"], "fail")

    def test_a_payload_with_no_target_fails_the_job_without_verifying(self) -> None:
        fake = mock.Mock(return_value=FakeScorecard())
        job = make_verify_job({"source_key": "c.test", "sweep_date": "2026-12-11"})
        self.run_dispatch(job, job.query, fake)

        fake.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        assert job.error_message is not None  # narrowing for mypy
        self.assertIn("exactly one", job.error_message)

    def test_an_overlong_url_rides_in_target_url_and_reaches_verify(self) -> None:
        # The >255-char URL cannot ride in the `query` payload, so the enqueue
        # stores it in `target_url` and keeps only the fallback name in the
        # payload; the dispatch must recover the URL from there.
        fake = mock.Mock(return_value=FakeScorecard())
        long_url = "https://a.test/novel/" + "x" * 260
        self.assertGreater(len(long_url), 255)
        payload = {"source_key": "a.test", "sweep_date": "2026-12-11", "name": "a.test"}
        job = make_verify_job(payload, host="a.test", target_url=long_url)
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=tmp):
                self.run_dispatch(job, json.dumps(payload), fake)
            self.assertTrue(
                (
                    Path(tmp) / "reports" / "verify" / "2026-12-11" / "a.test.json"
                ).is_file()
            )

        fake.assert_called_once_with(
            "a.test", url=long_url, query=None, name="a.test", job_deadline=0
        )
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_SEARCH_COMPLETED)

    def test_a_bad_or_missing_sweep_date_fails_the_job_and_writes_nothing(self) -> None:
        payloads = [
            {
                "source_key": "a.test",
                "sweep_date": "../../etc",
                "url": "https://a.test/novel/x",
            },
            {"source_key": "a.test", "url": "https://a.test/novel/x"},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                fake = mock.Mock(return_value=FakeScorecard())
                job = make_verify_job(payload, host="a.test")
                with tempfile.TemporaryDirectory() as tmp:
                    with override_settings(BASE_DIR=tmp):
                        self.run_dispatch(job, json.dumps(payload), fake)
                    # No report folder for the traversal date, and nothing
                    # written anywhere else under BASE_DIR either.
                    self.assertEqual(list(Path(tmp).rglob("*")), [])

                fake.assert_not_called()
                job.refresh_from_db()
                self.assertEqual(job.status, Job.STATUS_FAILED)
                assert job.error_message is not None  # narrowing for mypy
                self.assertIn("sweep_date", job.error_message)

    def test_a_run_that_could_not_be_made_fails_the_job_and_writes_nothing(
        self,
    ) -> None:
        fake = mock.Mock(side_effect=VerifyError("site unreachable"))
        payload = {
            "source_key": "a.test",
            "sweep_date": "2026-12-11",
            "url": "https://a.test/novel/x",
        }
        job = make_verify_job(payload, host="a.test")
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(BASE_DIR=tmp):
                self.run_dispatch(job, json.dumps(payload), fake)
            self.assertFalse(
                (
                    Path(tmp) / "reports" / "verify" / "2026-12-11" / "a.test.json"
                ).exists()
            )

        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        assert job.error_message is not None  # narrowing for mypy
        self.assertIn("site unreachable", job.error_message)


BODY = "word " * 120


class DeadlineCrawler(Crawler):
    base_url: ClassVar[str | list[str]] = ["https://fake.test/"]
    language = "en"
    instances: ClassVar[list[DeadlineCrawler]] = []

    def __init__(self) -> None:
        super().__init__()
        type(self).instances.append(self)

    def search_novel(self, query: str) -> list[SearchResult]:
        return [
            SearchResult(title="The Storm", url="https://fake.test/novel/the-storm")
        ]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> list[SearchResult]:
        return [
            SearchResult(title="The Storm", url="https://fake.test/novel/the-storm")
        ]

    def read_novel_info(self) -> None:
        self.novel_title = "The Storm"
        self.novel_author = "A. Writer"
        self.novel_cover = ""
        self.novel_synopsis = ""
        self.volumes = [Volume(id=1, title="Volume 1")]
        for index in range(1, 4):
            self.chapters.append(
                Chapter(
                    id=index,
                    url=f"https://fake.test/novel/the-storm/{index}",
                    title=f"Chapter {index}: The Storm",
                    volume=1,
                )
            )

    def download_chapter_body(self, chapter: Chapter) -> str:
        return BODY

    def download_image(
        self, url: str, headers: Any = None, **kwargs: Any
    ) -> Image.Image:
        return Image.new("RGB", (400, 600))


class RunLiveDeadlineTests(SimpleTestCase):
    """The no-deadline choice reaches the crawler instance `run_live` drives."""

    def setUp(self) -> None:
        DeadlineCrawler.instances = []

    def run_it(self, **kwargs: Any) -> DeadlineCrawler:
        with mock.patch.object(
            verify_sources,
            "build_crawler_class",
            lambda source, name=None: DeadlineCrawler,
        ):
            verify_sources.run_live(
                "fake.test", url="https://fake.test/novel/the-storm", **kwargs
            )
        return DeadlineCrawler.instances[-1]

    def test_job_deadline_zero_disables_the_class_deadline(self) -> None:
        crawler = self.run_it(job_deadline=0)
        self.assertEqual(crawler.job_deadline, 0)
        self.assertFalse(crawler.deadline_exceeded())

    def test_the_default_keeps_the_class_deadline(self) -> None:
        crawler = self.run_it()
        self.assertEqual(crawler.job_deadline, 21600)
