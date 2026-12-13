"""The window backfill command.

Both commands are idempotent — run twice, same rows — which is what these tests
assert first. The registry is replaced by a hand-built view: its resolution rules are
``test_source_registry``'s, and loading 704 crawlers would only make the suite slow.
"""

import io
from typing import Any
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from lncrawler_api.models import ExternalSource, Job
from lncrawler_api.services.source_registry import RegistryEntry


def _call(command: str, stdout: io.StringIO) -> str:
    call_command(command, stdout=stdout)
    return stdout.getvalue()


class CommandsIdempotentTests(TestCase):
    def setUp(self) -> None:
        self.view = {
            "alive.example": RegistryEntry("alive.example", True),
            "gone.example": RegistryEntry("gone.example", False),
        }
        self.alive = ExternalSource.objects.create(source_name="alive.example")
        self.gone = ExternalSource.objects.create(source_name="gone.example")
        self.back = ExternalSource.objects.create(
            source_name="back.example", status="disabled"
        )
        self.view["back.example"] = RegistryEntry("back.example", True)

    def test_v3_window_backfill_runs_twice_with_the_same_result(self) -> None:
        first = io.StringIO()
        with patch(
            "lncrawler_api.management.commands.v3_window_backfill.load_registry",
            return_value=self.view,
        ):
            first_output = _call("v3_window_backfill", first)
            second_output = _call("v3_window_backfill", io.StringIO())

        self.assertIn("ExternalSource.key filled: 3", first_output)
        self.assertIn("status -> disabled: 1; disabled -> alive: 1", first_output)
        self.assertIn("ExternalSource.key filled: 0", second_output)
        self.assertIn("status -> disabled: 0; disabled -> alive: 0", second_output)

        for row in (self.alive, self.gone, self.back):
            row.refresh_from_db()
        self.assertEqual(self.alive.key, "alive.example")
        self.assertEqual(self.gone.key, "gone.example")
        self.assertEqual(self.back.key, "back.example")
        self.assertEqual(self.gone.status, "disabled")
        self.assertEqual(self.back.status, "alive")

    def test_sync_source_registry_alone_runs_twice(self) -> None:
        with patch(
            "lncrawler_api.management.commands.sync_source_registry.load_registry",
            return_value=self.view,
        ):
            self.assertIn(
                "status -> disabled: 1; disabled -> alive: 1",
                _call("sync_source_registry", io.StringIO()),
            )
            # Alone, this command leaves `key` NULL: the fill is the window's job.
            self.assertIsNone(ExternalSource.objects.get(pk=self.alive.pk).key)
            self.assertIn(
                "status -> disabled: 0; disabled -> alive: 0",
                _call("sync_source_registry", io.StringIO()),
            )

    def test_a_registry_that_cannot_load_changes_no_source(self) -> None:
        with patch(
            "lncrawler_api.management.commands.v3_window_backfill.load_registry",
            return_value=None,
        ):
            output = _call("v3_window_backfill", io.StringIO())

        self.assertIn("registry failed to load", output)
        self.assertIsNone(ExternalSource.objects.get(pk=self.gone.pk).key)
        self.assertEqual(ExternalSource.objects.get(pk=self.gone.pk).status, "alive")

    def test_a_conflict_is_reported_and_left_null(self) -> None:
        # One crawler, two crawled hosts: the key is unique, so one row takes it.
        view = {
            "main.example": RegistryEntry("main.example", True),
            "other.example": RegistryEntry("main.example", True),
        }
        ExternalSource.objects.create(source_name="other.example")
        ExternalSource.objects.create(source_name="main.example")
        with patch(
            "lncrawler_api.management.commands.v3_window_backfill.load_registry",
            return_value=view,
        ):
            output = _call("v3_window_backfill", io.StringIO())

        self.assertIn("key conflict, left NULL: other.example -> main.example", output)
        self.assertIsNone(ExternalSource.objects.get(source_name="other.example").key)


class JobHostBackfillTests(TestCase):
    """Only queued and running download jobs with a URL gain a host."""

    def _job(self, **fields: Any) -> Job:
        return Job.objects.create(**fields)

    def _call(self) -> str:
        with patch(
            "lncrawler_api.management.commands.v3_window_backfill.load_registry",
            return_value={},
        ):
            return _call("v3_window_backfill", io.StringIO())

    def test_queued_and_running_download_jobs_gain_their_host(self) -> None:
        for status in ("created", "searching", "downloading"):
            self._job(
                job_type=Job.JOB_TYPE_DOWNLOAD,
                status=status,
                target_url="https://www.NovelFull.com/novel/x",
            )
        self._call()

        hosts = set(Job.objects.values_list("host", flat=True))
        self.assertEqual(hosts, {"novelfull.com"})

    def test_terminal_and_siteless_jobs_keep_null(self) -> None:
        for status in Job.TERMINAL_STATUSES:
            self._job(
                job_type=Job.JOB_TYPE_DOWNLOAD,
                status=status,
                target_url="https://novelfull.com/novel/old",
            )
        # An epub job fetches from no site, whatever URL an old row carries.
        self._job(
            job_type=Job.JOB_TYPE_EPUB,
            status="created",
            target_url="https://novelfull.com/x",
        )
        self._job(job_type=Job.JOB_TYPE_SEARCH, status="created", query="some query")

        self._call()

        self.assertEqual(Job.objects.exclude(host__isnull=True).count(), 0)

    def test_a_url_without_a_host_and_an_existing_host_are_left_alone(self) -> None:
        bare = self._job(
            job_type=Job.JOB_TYPE_DOWNLOAD, status="created", target_url="not a url"
        )
        kept = self._job(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status="created",
            target_url="https://novelfull.com/novel/y",
            host="already.example",
        )

        self._call()

        bare.refresh_from_db()
        kept.refresh_from_db()
        self.assertIsNone(bare.host)
        self.assertEqual(kept.host, "already.example")

    def test_the_run_reports_how_many_rows_it_changed(self) -> None:
        self._job(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status="created",
            target_url="https://novelfull.com/novel/x",
        )
        self.assertIn("Job.host filled: 1", self._call())
        self.assertIn("Job.host filled: 0", self._call())
