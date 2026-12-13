"""The container start scripts refuse to serve on a failed migration.

`start.sh` applies the migrations before it starts gunicorn, under `set -e`, so a migration
that fails leaves the container restarting instead of serving the old schema — that is the
behaviour the restart policy is allowed to loop on. The crawler and the scheduler wait for
`migrate --check` before they start at all.

The migrations themselves are simulated: putting a broken migration in the repo would race
the parallel test suite, and Django's `migrate` exiting non-zero on a failing migration is
its own documented behaviour. What is under test here is the shell: that a failing migrate
aborts the script *before* anything serves, and that the other two scripts check first.
"""

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from subprocess import CompletedProcess

from django.conf import settings
from django.test import SimpleTestCase

BASE_DIR = Path(settings.BASE_DIR)

# One shim for the interpreter, switched by environment: `fail-once` makes
# `migrate --check` fail once, so the wait loop of the crawler/scheduler is exercised.
PYTHON_SHIM = """#!/bin/sh
echo "python $*" >> "$SHIM_LOG"
case "$*" in
  *"manage.py migrate --check"*)
    if [ "$SHIM_MIGRATE_CHECK" = "fail-once" ]; then
      if [ -f "$SHIM_STATE/checked" ]; then exit 0; fi
      touch "$SHIM_STATE/checked"
      exit 1
    fi
    exit "${SHIM_MIGRATE_CHECK:-0}"
    ;;
  *"manage.py migrate"*) exit "${SHIM_MIGRATE_EXIT:-0}" ;;
esac
exit 0
"""

GUNICORN_SHIM = """#!/bin/sh
echo "gunicorn $*" >> "$SHIM_LOG"
exit 0
"""

PG_ISREADY_SHIM = """#!/bin/sh
echo "pg_isready $*" >> "$SHIM_LOG"
exit 0
"""


class StartScriptTests(SimpleTestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="startsh-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        self.log = self.tmp / "calls.log"
        for name, body in (
            ("python", PYTHON_SHIM),
            ("gunicorn", GUNICORN_SHIM),
            ("pg_isready", PG_ISREADY_SHIM),
        ):
            path = bindir / name
            path.write_text(body)
            path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "SHIM_LOG": str(self.log),
            "SHIM_STATE": str(self.tmp),
            "DEBUG": "False",
            "POSTGRES_USER": os.environ.get("POSTGRES_USER", "postgres"),
            "POSTGRES_DB": os.environ.get("POSTGRES_DB", "lncrawler"),
        }

    def _run(self, script: str, **env: str) -> CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(BASE_DIR / script)],
            cwd=BASE_DIR,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def _calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_a_failed_migration_stops_the_api_before_it_serves(self) -> None:
        result = self._run("start.sh", SHIM_MIGRATE_EXIT="1")
        self.assertNotEqual(result.returncode, 0)
        calls = " ".join(self._calls())
        self.assertIn("manage.py migrate", calls)
        self.assertNotIn("gunicorn", calls)
        self.assertNotIn("collectstatic", calls)
        self.assertNotIn("runserver", calls)

    def test_a_healthy_migration_is_applied_before_static_and_gunicorn(self) -> None:
        result = self._run("start.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        self.assertEqual(calls[0].split()[0], "pg_isready")
        migrate = next(i for i, call in enumerate(calls) if "manage.py migrate" in call)
        collect = next(i for i, call in enumerate(calls) if "collectstatic" in call)
        gunicorn = next(
            i for i, call in enumerate(calls) if call.startswith("gunicorn")
        )
        self.assertLess(migrate, collect)
        self.assertLess(collect, gunicorn)

    def test_the_crawler_waits_for_the_migrations_and_starts_nothing_before(
        self,
    ) -> None:
        result = self._run("start_crawler.sh", SHIM_MIGRATE_CHECK="fail-once")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        self.assertEqual(sum("migrate --check" in call for call in calls), 2)
        self.assertTrue(calls[-1].startswith("python crawler_supervisor.py"), calls)

    def test_the_scheduler_waits_for_the_migrations_and_starts_nothing_before(
        self,
    ) -> None:
        result = self._run("start_scheduler.sh", SHIM_MIGRATE_CHECK="fail-once")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        self.assertEqual(sum("migrate --check" in call for call in calls), 2)
        self.assertTrue(calls[-1].endswith("run_scheduler"), calls)
