"""The test run writes into a temp folder, never into the repo or the logs.

Django's runner has already run when these tests do: what is asserted is its effect, plus the
one place where an unexpected error is turned into a file.
"""

import contextlib
import io
import logging
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase
from django.test.runner import DiscoverRunner
from pytest_queryguard import django as queryguard_django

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


def _preserve_queryguard_worker_state(test: SimpleTestCase) -> None:
    """Restore this worker's queryguard state after a nested runner runs.

    Constructing ``LncrawlerTestRunner`` mid-worker runs
    ``QueryGuardRunner.__init__``, which resets the library state and clears
    its CLI overrides, and the nested setup clears the used-rules set this
    worker has been recording. Without restoring them, rules this worker
    matched before the test vanished from the shards and the full-run
    unused-rule check could fail on rules that are alive.
    """
    overrides = getattr(queryguard_django, "_overrides", None)
    saved_overrides = dict(overrides) if isinstance(overrides, dict) else {}
    saved_state = getattr(queryguard_django, "_state", None)
    saved_queryset_len_on = getattr(queryguard_django, "_queryset_len_on", False)
    saved_seen = set(test_runner._seen_in_process)

    def restore() -> None:
        if isinstance(overrides, dict):
            overrides.clear()
            overrides.update(saved_overrides)
        queryguard_django._state = saved_state
        queryguard_django._queryset_len_on = saved_queryset_len_on
        test_runner._seen_in_process.clear()
        test_runner._seen_in_process.update(saved_seen)

    test.addCleanup(restore)


def _bare_runner(
    *, labels: list[str] | None = None, mode: str = "fail"
) -> test_runner.LncrawlerTestRunner:
    """A runner without ``__init__``: no queryguard library state is touched."""
    runner = object.__new__(test_runner.LncrawlerTestRunner)
    runner._test_labels = labels
    runner._queryguard_mode = mode
    runner._unused_rules = []
    runner._qg_used_dir = None
    return runner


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
        _preserve_queryguard_worker_state(self)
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


class QueryGuardDetectorTests(SimpleTestCase):
    """The unused-rule detector in ``api_project.test_runner``.

    Runners are built without ``__init__`` (``_bare_runner``) so these tests
    never reset the worker's queryguard state.
    """

    def _rules(self) -> list[str]:
        config = queryguard_django.read_config(settings.QUERYGUARD)
        return [str(rule) for rule in config.ignore]

    def test_is_full_run_label_variants(self) -> None:
        cases: list[tuple[list[str] | None, bool]] = [
            (None, True),
            ([], True),
            (["."], True),
            (["./"], True),
            (["lncrawler_api", "auth_app"], True),
            (["lncrawler_api/", "auth_app/"], True),
            (["auth_app", "lncrawler_api", "auth_app"], True),
            (["lncrawler_api"], False),
            (["lncrawler_api.tests.test_tags"], False),
            (
                [
                    "lncrawler_api.tests.test_tags",
                    "auth_app.tests.test_something",
                ],
                False,
            ),
            (["lncrawler_api", "lncrawler_api.tests.test_tags"], False),
        ]
        for labels, expected in cases:
            with self.subTest(labels=labels):
                self.assertEqual(_bare_runner(labels=labels)._is_full_run(), expected)

    def test_find_unused_rules_unions_shards_and_seen_set(self) -> None:
        rules = self._rules()
        self.assertGreaterEqual(len(rules), 2)
        with tempfile.TemporaryDirectory() as directory:
            # Every rule except the first two matched in a (fabricated) worker.
            Path(directory, "4242.txt").write_text(
                "".join(f"{rule}\n" for rule in rules[2:]), encoding="utf-8"
            )
            runner = _bare_runner(labels=["lncrawler_api", "auth_app"])
            with (
                mock.patch.dict(os.environ, {test_runner._USED_RULES_ENV: directory}),
                mock.patch.object(test_runner, "_seen_in_process", {rules[1]}),
            ):
                self.assertEqual(runner._find_unused_rules(), [rules[0]])
                # A subset run is never judged, however empty the shards are.
                subset = _bare_runner(labels=["lncrawler_api.tests.test_tags"])
                self.assertEqual(subset._find_unused_rules(), [])

    def test_mode_off_skips_the_check_and_warn_does_not_fail(self) -> None:
        rules = self._rules()
        result = SimpleNamespace(failures=[], errors=[], unexpectedSuccesses=[])
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.dict(os.environ, {test_runner._USED_RULES_ENV: directory}),
            mock.patch.object(test_runner, "_seen_in_process", set()),
        ):
            off = _bare_runner(labels=["lncrawler_api", "auth_app"], mode="off")
            self.assertEqual(off._find_unused_rules(), [])
            warn = _bare_runner(labels=["lncrawler_api", "auth_app"], mode="warn")
            self.assertEqual(warn._find_unused_rules(), rules)
        for mode, expected in (("off", 0), ("warn", 0), ("fail", 1)):
            with self.subTest(mode=mode):
                runner = _bare_runner(labels=["lncrawler_api", "auth_app"], mode=mode)
                runner._unused_rules = [rules[0]]
                self.assertEqual(runner.suite_result(None, result), expected)

    def test_run_suite_warn_prints_unused_rules_without_failing(self) -> None:
        rules = self._rules()
        used_dir = tempfile.TemporaryDirectory()
        self.addCleanup(used_dir.cleanup)
        Path(used_dir.name, "4242.txt").write_text(
            "".join(f"{rule}\n" for rule in rules[1:]), encoding="utf-8"
        )
        runner = _bare_runner(labels=["lncrawler_api", "auth_app"], mode="warn")
        runner._qg_used_dir = used_dir
        runner.logger = None
        runner.verbosity = 2
        stream = io.StringIO()
        sentinel = object()
        with (
            mock.patch.object(test_runner, "_seen_in_process", set()),
            mock.patch.object(
                queryguard_django.QueryGuardRunner,
                "run_suite",
                return_value=sentinel,
            ),
            contextlib.redirect_stdout(stream),
        ):
            self.assertIs(runner.run_suite(None), sentinel)
        output = stream.getvalue()
        self.assertIn(rules[0], output)
        self.assertIn("warning", output)
        self.assertNotIn(rules[1], output)

    def test_used_rules_env_var_is_restored_on_teardown(self) -> None:
        runner = _bare_runner()
        sentinel = "before-the-nested-runner"
        with (
            mock.patch.object(DiscoverRunner, "setup_test_environment"),
            mock.patch.object(DiscoverRunner, "teardown_test_environment"),
            mock.patch.dict(os.environ, {test_runner._USED_RULES_ENV: sentinel}),
            mock.patch.object(test_runner, "_seen_in_process", set()),
        ):
            runner.setup_test_environment()
            try:
                nested = os.environ[test_runner._USED_RULES_ENV]
                self.assertNotEqual(nested, sentinel)
                self.assertTrue(Path(nested).is_dir())
            finally:
                runner.teardown_test_environment()
            self.assertEqual(os.environ[test_runner._USED_RULES_ENV], sentinel)
            self.assertFalse(Path(nested).exists())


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
