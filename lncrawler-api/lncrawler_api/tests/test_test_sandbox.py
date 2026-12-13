"""The test run writes into a temp folder, never into the repo or the logs.

Django's runner has already run when these tests do: what is asserted is its effect, plus the
one place where an unexpected error is turned into a file.
"""

import logging
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest import mock
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase
from django.test.runner import DiscoverRunner

from api_project import test_runner

_SANDBOXED = ("ISSUE_REPORTS_DIR", "LOGS_DIR")
# File names settings.py derives from LOGS_DIR, checked with the folders.
_DERIVED = ("SERVICE_LOG_FILE", "HARVEST_LOG_FILE")


def _file_handlers(logger: logging.Logger) -> Iterator[Path]:
    for handler in logger.handlers:
        filename = getattr(handler, "baseFilename", None)
        if filename:
            yield Path(filename).resolve()


def _effective_handlers(name: str) -> list[logging.Handler]:
    """Handlers a record from ``name`` reaches: its own, then each ancestor's
    while propagate is set, root last -- the walk Logger.callHandlers does."""
    handlers: list[logging.Handler] = []
    parts = name.split(".")
    prefixes = [".".join(parts[:i]) for i in range(len(parts), 0, -1)] + [""]
    for prefix in prefixes:
        logger = logging.getLogger(prefix or None)
        handlers.extend(logger.handlers)
        if not logger.propagate:
            break
    return handlers


def _handler_filenames(handlers: list[logging.Handler]) -> set[Path]:
    return {
        Path(filename).resolve()
        for handler in handlers
        if (filename := getattr(handler, "baseFilename", None))
    }


class SandboxTests(SimpleTestCase):
    def test_the_data_folders_point_into_a_temporary_folder(self) -> None:
        tempdir = Path(tempfile.gettempdir()).resolve()
        for name in _SANDBOXED:
            path = Path(getattr(settings, name)).resolve()
            self.assertTrue(path.is_relative_to(tempdir), name)
            self.assertFalse(
                path.is_relative_to(Path(settings.BASE_DIR).resolve()), name
            )
        # One sandbox for the whole run, not two unrelated temp folders.
        self.assertEqual(
            len({Path(getattr(settings, name)).parent for name in _SANDBOXED}), 1
        )

    def test_the_sandbox_is_in_the_environment_for_the_parallel_workers(self) -> None:
        """A worker is a fresh interpreter that re-reads settings.py (forkserver on 3.14), so
        the sandbox has to be in os.environ, not only in this process's settings."""
        for name in _SANDBOXED:
            self.assertEqual(os.environ.get(name), getattr(settings, name), name)

    def test_the_file_handlers_write_into_the_sandbox(self) -> None:
        """LOGGING is applied by django.setup(), before the runner exists: this is what the
        runner's re-arm is for, and it is what rotates the dev's api.log when it is missing."""
        logs_dir = Path(settings.LOGS_DIR).resolve()
        found = 0
        for name in cast(dict[str, Any], settings.LOGGING)["loggers"]:
            for filename in _file_handlers(logging.getLogger(name)):
                found += 1
                self.assertTrue(
                    filename.is_relative_to(logs_dir), f"{name}: {filename}"
                )
        self.assertGreaterEqual(found, 1)

    def test_a_record_lands_in_the_sandbox_log_files(self) -> None:
        """The handlers are re-armed, not only the paths: a record emitted here must land in
        the sandbox files. Handler.handle() skips the configured levels on purpose — this is
        about the destination, and the suite must pass whatever LOG_LEVEL says."""
        marker = f"sandbox-probe-{uuid4().hex}"
        record = logging.LogRecord(
            "lncrawler_api", logging.WARNING, __file__, 0, marker, None, None
        )
        for logger_name in ("lncrawler_api", "lncrawler_api.harvest"):
            for handler in logging.getLogger(logger_name).handlers:
                if hasattr(handler, "baseFilename"):
                    handler.handle(record)
        logs_dir = Path(settings.LOGS_DIR).resolve()
        for name in _DERIVED:
            path = Path(getattr(settings, name))
            self.assertTrue(path.resolve().is_relative_to(logs_dir), name)
            self.assertIn(marker, path.read_text(encoding="utf-8"), name)

    def test_module_loggers_route_by_package_prefix(self) -> None:
        """Module loggers are named after their module (getLogger(__name__)), so
        routing is by package prefix: every first-party name, and the root
        catch-all for anything else, must reach the service file -- except the
        harvest channel, which has harvest.log instead."""
        from api_project.logging_handlers import GitHubIssueHandler

        service_file = Path(settings.SERVICE_LOG_FILE).resolve()
        harvest_file = Path(settings.HARVEST_LOG_FILE).resolve()
        for name in (
            "lncrawler_api.services.merge_service",
            "auth_app.views",
            "api_project.github_issues",
            "lncrawl.core.crawler",
            "some_third_party.module",
        ):
            with self.subTest(name=name):
                self.assertIn(
                    service_file, _handler_filenames(_effective_handlers(name))
                )
        # The issue reporter must not re-enter its own handler (see settings.py).
        self.assertFalse(
            any(
                isinstance(handler, GitHubIssueHandler)
                for handler in _effective_handlers("api_project.github_issues")
            )
        )
        harvest_filenames = _handler_filenames(
            _effective_handlers("lncrawler_api.harvest")
        )
        self.assertIn(harvest_file, harvest_filenames)
        self.assertNotIn(service_file, harvest_filenames)

    def test_a_fresh_interpreter_reads_the_sandbox_from_the_environment(self) -> None:
        """What a parallel worker sees: the exact settings a worker process would load."""
        code = (
            "import django; django.setup();"
            "from django.conf import settings as s;"
            "print('SANDBOX:', s.ISSUE_REPORTS_DIR, s.LOGS_DIR)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env={**os.environ, "DJANGO_SETTINGS_MODULE": "api_project.settings"},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("SANDBOX:")]
        self.assertEqual(len(line), 1, proc.stdout)
        self.assertEqual(
            line[0].removeprefix("SANDBOX:").split(),
            [getattr(settings, name) for name in _SANDBOXED],
        )

    def test_the_runner_cleans_its_folder_up_and_restores_what_it_changed(self) -> None:
        before = {
            name: (os.environ.get(name), getattr(settings, name))
            for name in (*_SANDBOXED, *_DERIVED)
        }
        before_handlers = {
            name: sorted(str(p) for p in _file_handlers(logging.getLogger(name)))
            for name in cast(dict[str, Any], settings.LOGGING)["loggers"]
        }
        runner = test_runner.LncrawlerTestRunner()
        # This nested runner re-configures logging for real, which closes handlers this worker
        # already had (a test module's basicConfig, say). Accepted: its teardown re-arms them
        # and nothing here asserts on a handler created by an import.
        with (
            mock.patch.object(DiscoverRunner, "setup_test_environment"),
            mock.patch.object(DiscoverRunner, "teardown_test_environment"),
        ):
            runner.setup_test_environment()
            folder = Path(runner._sandbox.name)
            try:
                for name in (*_SANDBOXED, *_DERIVED):
                    self.assertTrue(
                        Path(getattr(settings, name)).is_relative_to(folder), name
                    )
                for name in _SANDBOXED:
                    self.assertEqual(os.environ[name], getattr(settings, name), name)
                self.assertTrue(folder.is_dir())
                logs_dir = Path(settings.LOGS_DIR).resolve()
                for name in cast(dict[str, Any], settings.LOGGING)["loggers"]:
                    for filename in _file_handlers(logging.getLogger(name)):
                        self.assertTrue(
                            filename.is_relative_to(logs_dir), f"{name}: {filename}"
                        )
            finally:
                runner.teardown_test_environment()
            self.assertFalse(folder.exists())
            for name, (env_value, setting) in before.items():
                self.assertEqual(os.environ.get(name), env_value, name)
                self.assertEqual(getattr(settings, name), setting, name)
            for name, filenames in before_handlers.items():
                self.assertEqual(
                    sorted(str(p) for p in _file_handlers(logging.getLogger(name))),
                    filenames,
                    name,
                )


class IssueReportTargetTests(SimpleTestCase):
    def test_an_unexpected_error_is_reported_into_the_sandbox(self) -> None:
        from api_project import github_issues

        target = Path(settings.ISSUE_REPORTS_DIR) / "sandbox-test-fingerprint.md"
        target.unlink(missing_ok=True)
        with mock.patch.object(github_issues, "_disk_enabled", return_value=True):
            github_issues.create_issue(
                "Boom", "a test error", "sandbox-test-fingerprint"
            )
        self.assertTrue(target.exists())
        target.unlink()
