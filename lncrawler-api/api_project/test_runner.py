"""The Django test runner: the suite writes its data folders nowhere real.

Two settings point at real places on disk: the auto-issue folder (``ISSUE_REPORTS_DIR``, one
Markdown file per error fingerprint) and the log folder (``LOGS_DIR``, whose files rotate at
10 MB, so a test run would push out the history of the logs being debugged). A test that raises
an expected error or logs would write there. For the issue folder that is not only noise in
`git status`: the reporter dedups on the file, so a test's report would then suppress the real
report of the same bug in dev.

So the runner gives the whole run one temporary folder, points the settings at it, and removes
it at teardown; each suite run gets a fresh one.

Two complications, both worth knowing before changing anything here:

* The environment matters as much as the settings. On Python 3.14 ``multiprocessing`` defaults
  to ``forkserver``, so the parallel workers are fresh interpreters that run ``django.setup()``
  and re-read ``api_project/settings.py`` themselves. Django passes the database settings down
  (``ParallelTestSuite.initial_settings``) but nothing else, so a ``settings.X = ...`` here
  never reaches a worker; the sandbox only holds there because the settings module derives
  these from the environment. Hence both: the attribute and the environment variable.
* The logging handlers are not settings-only. ``LOGGING`` is applied by ``django.setup()``,
  before this runner exists, so the file handlers in *this* process are already open on the
  real log files. ``_rebased_logging`` re-arms them from here, and teardown re-arms them again
  from the restored ``LOGS_DIR``; without that, a serial run (``--parallel 1``, how a subset is
  run) keeps appending to the dev's real ``api.log``. The rebased config is also written back
  into ``settings.LOGGING``, because any later ``django.setup()`` — ``downloader_service``
  calls it for real, and its tests reach it — re-applies ``settings.LOGGING`` verbatim: left
  alone, one such call mid-run moves every handler back to the real files and the rest of the
  run (the sandbox tests included) sees the dev's logs again.
"""

import copy
import logging.config
import os
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from django.conf import settings
from pytest_queryguard import django as queryguard_django
from pytest_queryguard.django import QueryGuardParallelTestSuite, QueryGuardRunner
from pytest_queryguard.findings import Finding
from pytest_queryguard.ignores import IgnoreRule

# Setting name -> folder name inside the sandbox. Each is derived from the environment in
# api_project/settings.py, which is what the spawned workers read.
_SANDBOX_FOLDERS = (
    ("ISSUE_REPORTS_DIR", "issue-reports"),
    ("LOGS_DIR", "logs"),
)

# queryguard discards which of its ignore rules matched (its runner keeps only
# ``apply_rules(...)[0]``), so a stale rule would silence nothing yet never be
# noticed. ``_install_used_rules_tracking`` wraps ``apply_rules`` to record
# every rule that matched: in this process's set, and appended to a per-pid
# shard file under the directory in this environment variable (the same
# environment channel the sandbox uses, so forkserver/spawn workers read it).
# The main process unions the shards after the suite; workers are separate
# processes whose sets are never seen by it. Shards are written as rules first
# match, not at exit, so a terminated pool still leaves its matches behind.
_USED_RULES_ENV = "LNCRAWLER_QUERYGUARD_USED_RULES_DIR"
_seen_in_process: set[str] = set()
_wrapped_apply_rules_ids: set[int] = set()


def _record_used_rules(used: Iterable[IgnoreRule]) -> None:
    new = [text for rule in used if (text := str(rule)) not in _seen_in_process]
    _seen_in_process.update(new)
    directory = os.environ.get(_USED_RULES_ENV)
    if not new or directory is None:
        return
    try:
        with open(
            os.path.join(directory, f"{os.getpid()}.txt"), "a", encoding="utf-8"
        ) as shard:
            shard.write("".join(f"{text}\n" for text in new))
    except OSError:
        pass  # tracking must never break a test; a missing shard fails the check loudly


def _install_used_rules_tracking() -> None:
    """Wrap queryguard's ``apply_rules`` once per process to record matched rules."""
    # ``apply_rules`` is imported into queryguard.django but not re-exported:
    # that module's own binding is the one to wrap (see the assignment below).
    original = queryguard_django.apply_rules  # type: ignore[attr-defined]  # patching queryguard.django.apply_rules (above)
    if id(original) in _wrapped_apply_rules_ids:
        return

    def tracking_apply_rules(
        findings: Sequence[Finding], rules: Sequence[IgnoreRule]
    ) -> tuple[list[Finding], set[IgnoreRule]]:
        kept, used = original(findings, rules)
        _record_used_rules(used)
        return kept, used

    _wrapped_apply_rules_ids.add(id(tracking_apply_rules))
    queryguard_django.apply_rules = tracking_apply_rules  # type: ignore[attr-defined]  # ty: ignore[invalid-assignment]  # patching queryguard.django.apply_rules (above)


def _worker_setup(overrides: dict[str, Any]) -> None:
    """``ParallelTestSuite.process_setup`` for our workers: queryguard's own
    setup (the ``--queryguard-mode`` override), then the tracking wrapper.

    Django calls this in spawn/forkserver workers before ``django.setup()``;
    under fork the wrapper installed in the main process is inherited.
    """
    QueryGuardParallelTestSuite.process_setup(overrides)
    _install_used_rules_tracking()


class _TrackingParallelTestSuite(QueryGuardParallelTestSuite):
    # Assigned, not defined: Django unwraps ``process_setup.__func__`` for the
    # pool initializer, which only exists on a plain function (queryguard
    # does the same). The plain function takes only the overrides dict that
    # QueryGuardRunner puts in ``process_setup_args``.
    process_setup = _worker_setup


def _rebased_logging(logs_dir: str) -> dict[str, Any]:
    """``settings.LOGGING`` with every file handler pointed under ``logs_dir``.

    By name rather than handler by handler: any handler that carries a ``filename`` is a file
    handler, whatever it is called today.
    """
    config: dict[str, Any] = copy.deepcopy(settings.LOGGING)
    for handler in config.get("handlers", {}).values():
        filename = handler.get("filename")
        if filename:
            handler["filename"] = os.path.join(logs_dir, os.path.basename(filename))
    return config


class LncrawlerTestRunner(QueryGuardRunner):
    parallel_test_suite = _TrackingParallelTestSuite

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        queryguard_mode = kwargs.get("queryguard_mode")
        super().__init__(*args, **kwargs)
        _install_used_rules_tracking()
        self._qg_used_dir: tempfile.TemporaryDirectory[str] | None = None
        self._unused_rules: list[str] = []
        self._test_labels: list[str] | None = None
        # The effective mode (``--queryguard-mode`` over ``QUERYGUARD['mode']``
        # over the library default): the unused-rule check below must follow
        # it, not the settings value alone.
        self._queryguard_mode = queryguard_django.read_config(
            getattr(settings, "QUERYGUARD", None),
            {"mode": queryguard_mode} if queryguard_mode is not None else None,
        ).mode

    def _effective_queryguard_mode(self) -> str:
        mode = getattr(self, "_queryguard_mode", None)
        if isinstance(mode, str) and mode:
            return mode
        return queryguard_django.read_config(getattr(settings, "QUERYGUARD", None)).mode

    def _ensure_used_rules_dir(self) -> None:
        if self._qg_used_dir is None:
            self._qg_used_dir = tempfile.TemporaryDirectory(
                prefix="lncrawler-queryguard-used-"
            )
            _seen_in_process.clear()
        os.environ[_USED_RULES_ENV] = self._qg_used_dir.name

    def setup_test_environment(self, **kwargs: Any) -> None:
        super().setup_test_environment(**kwargs)
        self._sandbox = tempfile.TemporaryDirectory(prefix="lncrawler-test-data-")
        folders = {
            name: os.path.join(self._sandbox.name, folder)
            for name, folder in _SANDBOX_FOLDERS
        }
        names = [*folders, "SERVICE_LOG_FILE", "HARVEST_LOG_FILE", _USED_RULES_ENV]
        # Save everything before changing anything: a failure part-way must not leave a
        # setting pointing into a folder the teardown is about to delete.
        # LOGGING is saved too: see the module docstring, a later django.setup() re-applies it.
        self._saved = {
            "env": {name: os.environ.get(name) for name in names},
            # The env-only tracker name is not a setting; save settings separately.
            "settings": {
                name: getattr(settings, name)
                for name in [
                    *folders,
                    "SERVICE_LOG_FILE",
                    "HARVEST_LOG_FILE",
                    "LOGGING",
                ]
            },
        }
        for name, path in folders.items():
            os.environ[name] = path
            setattr(settings, name, path)
        # The two file names settings.py derives from LOGS_DIR are import-time constants; move
        # them too, or a log viewer reading them during a run names the dev's real files.
        for name in ("SERVICE_LOG_FILE", "HARVEST_LOG_FILE"):
            setattr(
                settings,
                name,
                os.path.join(
                    folders["LOGS_DIR"], os.path.basename(getattr(settings, name))
                ),
            )
        # settings.py creates the real logs folder at import; the handlers need theirs to exist.
        os.makedirs(folders["LOGS_DIR"], exist_ok=True)
        # Both: apply now, and leave settings.LOGGING rebased so a mid-run django.setup()
        # re-applies the sandbox rather than the real files. Two calls, because dictConfig
        # rewrites the mapping it is handed.
        settings.LOGGING = _rebased_logging(folders["LOGS_DIR"])
        logging.config.dictConfig(_rebased_logging(folders["LOGS_DIR"]))
        self._ensure_used_rules_dir()

    def teardown_test_environment(self, **kwargs: Any) -> None:
        try:
            super().teardown_test_environment(**kwargs)
        finally:
            try:
                saved: dict[str, Any] = getattr(self, "_saved", {})
                for name, value in saved.get("env", {}).items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value
                for name, value in saved.get("settings", {}).items():
                    setattr(settings, name, value)
                # Re-arm from the restored LOGS_DIR, so a teardown in the middle of a run (a
                # test doing its own setup/teardown) leaves the handlers where the run is.
                # Not when that folder was deleted: the handler would recreate the log files.
                if os.path.isdir(settings.LOGS_DIR):
                    logging.config.dictConfig(_rebased_logging(settings.LOGS_DIR))
            finally:
                sandbox = getattr(self, "_sandbox", None)
                if sandbox is not None:
                    sandbox.cleanup()
                qg_used_dir = getattr(self, "_qg_used_dir", None)
                if qg_used_dir is not None:
                    qg_used_dir.cleanup()
                    self._qg_used_dir = None

    def run_tests(self, test_labels: Iterable[str], **kwargs: Any) -> int:
        labels = [str(label) for label in test_labels or []]
        self._test_labels = labels
        return super().run_tests(labels, **kwargs)

    def build_suite(self, *args: Any, **kwargs: Any) -> Any:
        if args and self._test_labels is None:
            self._test_labels = [str(label) for label in args[0] or []]
        return super().build_suite(*args, **kwargs)

    def run_suite(self, suite: Any, **kwargs: Any) -> Any:
        _install_used_rules_tracking()
        self._ensure_used_rules_dir()
        result = super().run_suite(suite, **kwargs)
        self._unused_rules = self._find_unused_rules()
        warning = self._effective_queryguard_mode() == "warn"
        for rule in self._unused_rules:
            prefix = "queryguard: warning: " if warning else "queryguard: "
            self.log(f"{prefix}unused ignore rule, remove it: {rule}")
        return result

    def suite_result(self, suite: Any, result: Any, **kwargs: Any) -> int:
        # One extra failure for the unused-rules verdict computed in
        # ``run_suite`` (the result itself was already printed by then):
        # only in fail mode. In warn mode the rules were printed above as a
        # warning; in off mode ``_find_unused_rules`` returned none at all.
        extra = bool(self._unused_rules) and self._effective_queryguard_mode() == "fail"
        return super().suite_result(suite, result, **kwargs) + extra

    def _is_full_run(self) -> bool:
        """Whether this run covers the whole suite, the only run an unused
        rule can be judged on: a subset run never exercises most rules.

        Full means no labels (discovery), the ``.`` discovery label alone,
        or exactly both apps as app-level labels (as check.sh runs it). A
        dotted subset label of an app (``lncrawler_api.tests.…``) is not
        app-level, so naming subsets of both apps is still not a full run.
        """
        labels = self._test_labels
        if not labels:
            return True
        normalised = {
            label.strip().replace("/", ".").replace("\\", ".").strip(".")
            for label in labels
        }
        if normalised == {""}:
            return True
        return normalised == {"lncrawler_api", "auth_app"}

    def _find_unused_rules(self) -> list[str]:
        if self._effective_queryguard_mode() == "off":
            return []
        if not self._is_full_run():
            return []
        config = queryguard_django.read_config(getattr(settings, "QUERYGUARD", None))
        rules = list(dict.fromkeys(str(rule) for rule in config.ignore))
        if not rules:
            return []
        used = set(_seen_in_process)
        directory = os.environ.get(_USED_RULES_ENV)
        if directory is not None and os.path.isdir(directory):
            for shard in Path(directory).glob("*.txt"):
                used.update(
                    line.strip()
                    for line in shard.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                )
        return [rule for rule in rules if rule not in used]
