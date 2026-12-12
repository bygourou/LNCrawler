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
from typing import Any

from django.conf import settings
from django.test.runner import DiscoverRunner

# Setting name -> folder name inside the sandbox. Each is derived from the environment in
# api_project/settings.py, which is what the spawned workers read.
_SANDBOX_FOLDERS = (
    ("ISSUE_REPORTS_DIR", "issue-reports"),
    ("LOGS_DIR", "logs"),
)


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


class LncrawlerTestRunner(DiscoverRunner):
    def setup_test_environment(self, **kwargs: Any) -> None:
        super().setup_test_environment(**kwargs)
        self._sandbox = tempfile.TemporaryDirectory(prefix="lncrawler-test-data-")
        folders = {
            name: os.path.join(self._sandbox.name, folder)
            for name, folder in _SANDBOX_FOLDERS
        }
        names = [*folders, "SERVICE_LOG_FILE", "HARVEST_LOG_FILE"]
        # Save everything before changing anything: a failure part-way must not leave a
        # setting pointing into a folder the teardown is about to delete.
        # LOGGING is saved too: see the module docstring, a later django.setup() re-applies it.
        self._saved = {
            "env": {name: os.environ.get(name) for name in names},
            "settings": {name: getattr(settings, name) for name in [*names, "LOGGING"]},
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
