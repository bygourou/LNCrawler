"""Backoff of the two long-lived loops: the harvest feeder and the supervisor's
job polling wait longer after consecutive errors, up to a ceiling, and go back to their
interval on the first good turn.

The loops are driven with their DB-facing pieces faked: what is under test is the schedule,
not Postgres.
"""

import contextlib
import logging
import os
import subprocess
import sys
import time as real_time
from pathlib import Path
from typing import Any, cast
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase
from loop_backoff import CEILING_SECONDS, Backoff

from lncrawler_api.services import harvest_service


def _supervisor() -> Any:
    import crawler_supervisor  # the module is standalone: it imports no Django

    return crawler_supervisor


def _messages(logs: Any, level: int = logging.INFO) -> list[str]:
    return [r.getMessage() for r in logs.records if r.levelno >= level]


class BackoffTests(SimpleTestCase):
    def test_doubles_per_consecutive_error_and_caps_at_the_ceiling(self) -> None:
        backoff = Backoff(20)
        self.assertEqual(
            [backoff.fail() for _ in range(6)], [20, 40, 80, 160, 300, 300]
        )
        self.assertEqual(CEILING_SECONDS, 300)

    def test_a_success_resets_the_count(self) -> None:
        backoff = Backoff(20)
        backoff.fail()
        backoff.fail()
        self.assertEqual(backoff.succeed(), 20)
        self.assertEqual(backoff.errors, 0)
        self.assertEqual(backoff.fail(), 20)

    def test_a_base_above_the_ceiling_is_clamped_immediately(self) -> None:
        self.assertEqual(Backoff(512).fail(), 300)

    def test_a_loop_that_stays_broken_for_days_does_not_overflow(self) -> None:
        # 2 ** 1025 is not a float: an unguarded shift would raise in a loop that has been
        # failing for days, i.e. exactly when the ceiling is what keeps it alive.
        backoff = Backoff(20)
        delays = [backoff.fail() for _ in range(1100)]
        self.assertEqual(delays[-1], 300)
        self.assertEqual(backoff.errors, 1100)


class _StopEvent:
    """A ``threading.Event`` stand-in: ``max_waits`` iterations, recording each delay."""

    def __init__(self, max_waits: int) -> None:
        self.waits: list[float] = []
        self.max_waits = max_waits

    def is_set(self) -> bool:
        return len(self.waits) >= self.max_waits

    def wait(self, delay: float) -> bool:
        if self.is_set():
            return True
        self.waits.append(delay)
        return False


class FeederLoopTests(SimpleTestCase):
    """``run_feeder``: backoff on error, base interval otherwise."""

    def _run(
        self, max_waits: int, reconnect: Any = None, on_tick: Any = None, **seams: Any
    ) -> tuple[list[float], Any]:
        stop_event = _StopEvent(max_waits)
        with (
            mock.patch("django.db.close_old_connections", reconnect or mock.Mock()),
            mock.patch("django.db.connection"),
            mock.patch.multiple(harvest_service, **seams),
            self.assertLogs("lncrawler_api.harvest", "DEBUG") as logs,
        ):
            harvest_service.run_feeder(
                cast(Any, stop_event), interval=20, on_tick=on_tick
            )
        return stop_event.waits, logs

    def test_a_failing_tick_backs_off_up_to_the_ceiling(self) -> None:
        waits, logs = self._run(
            9,
            tick=mock.Mock(side_effect=RuntimeError("db down")),
            acquire_feeder_lock=mock.Mock(return_value=True),
            release_feeder_lock=mock.Mock(),
        )
        self.assertEqual(waits, [20, 40, 80, 160, 300, 300, 300, 300, 300])
        self.assertIn(
            "tick failed; retrying in 300.0s", _messages(logs, logging.ERROR)[-1]
        )

    def test_a_good_tick_resets_the_backoff_after_the_ceiling(self) -> None:
        errors = [RuntimeError("boom")] * 8
        waits, _logs = self._run(
            11,
            tick=mock.Mock(side_effect=errors + [None] * 3),
            acquire_feeder_lock=mock.Mock(return_value=True),
            release_feeder_lock=mock.Mock(),
        )
        self.assertEqual(waits[:8], [20, 40, 80, 160, 300, 300, 300, 300])
        self.assertEqual(waits[8:], [20, 20, 20])

    def test_the_lock_is_released_even_when_the_tick_raises(self) -> None:
        release = mock.Mock()
        self._run(
            1,
            tick=mock.Mock(side_effect=RuntimeError("boom")),
            acquire_feeder_lock=mock.Mock(return_value=True),
            release_feeder_lock=release,
        )
        release.assert_called_once_with()

    def test_a_failing_reconnect_is_a_failed_turn_not_a_dead_thread(self) -> None:
        # close_old_connections() is the reconnect point. If it escaped the loop the thread
        # would die and harvest would be silently off: the feeder has no supervisor.
        waits, logs = self._run(
            3,
            reconnect=mock.Mock(side_effect=RuntimeError("db is gone")),
            tick=mock.Mock(),
            acquire_feeder_lock=mock.Mock(return_value=True),
            release_feeder_lock=mock.Mock(),
        )
        self.assertEqual(waits, [20, 40, 80])
        self.assertIn(
            "tick failed; retrying in 80.0s", _messages(logs, logging.ERROR)[-1]
        )

    def test_a_lock_held_elsewhere_waits_the_base_interval(self) -> None:
        waits, _logs = self._run(
            3,
            tick=mock.Mock(side_effect=AssertionError("tick must not run")),
            acquire_feeder_lock=mock.Mock(return_value=False),
            release_feeder_lock=mock.Mock(),
        )
        self.assertEqual(waits, [20, 20, 20])

    def test_every_iteration_stamps_the_watchdog_tick(self) -> None:
        # The feeder is a thread of the scheduler process, invisible to the loop watchdog
        # Its tick is what proves it is alive.
        hook = mock.Mock()
        self._run(
            3,
            on_tick=hook,
            tick=mock.Mock(),
            acquire_feeder_lock=mock.Mock(return_value=True),
            release_feeder_lock=mock.Mock(),
        )
        self.assertEqual(hook.call_count, 3)

    def test_a_failed_unlock_is_logged_and_never_raised(self) -> None:
        # A finally that raised would kill the feeder thread, i.e. harvest silently.
        with mock.patch("django.db.connection") as connection:
            connection.cursor.side_effect = RuntimeError("connection is gone")
            with self.assertLogs("lncrawler_api.harvest", "ERROR") as logs:
                harvest_service.release_feeder_lock()
                harvest_service.release_scan_lock()
        self.assertIn("feeder lock", logs.output[0])
        self.assertIn("scan lock", logs.output[1])


class ScanTickTests(SimpleTestCase):
    """A scan lasts up to HARVEST_SCAN_TIMEOUT (30 min), far past the watchdog's ten
    minutes: every wait pass must stamp a tick, and the scan's own timeout still bounds it.
    """

    def _proc(self, expiries: int, returncode: int = 0) -> Any:
        proc = mock.Mock(returncode=returncode)
        proc.communicate.side_effect = [
            subprocess.TimeoutExpired("7z", 30)
        ] * expiries + [("scan output", "")]
        return proc

    def test_each_wait_pass_stamps_the_tick(self) -> None:
        hook = mock.Mock()
        with (
            mock.patch.object(subprocess, "Popen", return_value=self._proc(3)),
            self.assertLogs("lncrawler_api.harvest", "DEBUG"),
        ):
            self.assertEqual(harvest_service.run_scan_subprocess(on_tick=hook), 0)
        self.assertEqual(hook.call_count, 3)

    def test_a_scan_past_its_own_timeout_is_killed(self) -> None:
        # Two wait passes expire, then the kill's own communicate() reaps it.
        proc = self._proc(2)
        with (
            mock.patch.object(subprocess, "Popen", return_value=proc),
            mock.patch.object(real_time, "monotonic", side_effect=[0, 0, 1801]),
            self.assertLogs("lncrawler_api.harvest", "ERROR") as logs,
        ):
            self.assertEqual(
                harvest_service.run_scan_subprocess(on_tick=mock.Mock()), -1
            )
        proc.kill.assert_called_once()
        self.assertIn("timed out after 1800s", logs.output[-1])


class SupervisorPollTests(SimpleTestCase):
    """``Supervisor.run``: backoff on a failing turn, plain poll on an idle one."""

    def _run(
        self,
        turns: int,
        module_seams: dict[str, Any] | None = None,
        instance_seams: dict[str, Any] | None = None,
        requeue_every: float = 0,
        workers: int = 0,
        concurrency: int = 1,
        spawn: Any = None,
    ) -> tuple[Any, list[float], Any]:
        mod = _supervisor()
        sup = mod.Supervisor(
            concurrency=concurrency, poll=2.0, requeue_every=requeue_every
        )
        waits: list[float] = []
        stopped = mock.Mock()

        def record(delay: float) -> None:
            waits.append(delay)
            if len(waits) >= turns:
                sup.running = False

        stopped.wait.side_effect = record
        for pid in range(workers):
            # A running worker: its poll() reports no exit until the supervisor is asked to
            # stop, so the crew stays full and the drain reaps it cleanly.
            proc = mock.Mock(pid=pid, returncode=0)
            proc.poll.side_effect = lambda: None if sup.running else 0
            sup.workers[pid] = proc
        spawn_mock = spawn or mock.Mock(side_effect=lambda: mock.Mock(pid=99))

        def spawn_worker() -> Any:
            """Never a real worker, and one whose poll() says when it is still running."""
            proc = spawn_mock()
            if proc is not None:
                proc.returncode = 0
                proc.poll.side_effect = lambda: None if sup.running else 0
            return proc

        seams: dict[str, Any] = {
            "stopped": stopped,
            "_ensure_conn": mock.Mock(return_value=mock.Mock()),
            "_spawn_worker": spawn_worker,
        }
        seams.update(instance_seams or {})
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(mod, "signal", mock.Mock()))
            # Draining a fake child would signal a real pid.
            stack.enter_context(mock.patch.object(mod.os, "killpg"))
            stack.enter_context(mock.patch.object(mod.os, "getpgid", return_value=1))
            for name, value in dict(
                {
                    "requeue_stale": mock.Mock(return_value=0),
                },
                **(module_seams or {}),
            ).items():
                stack.enter_context(mock.patch.object(mod, name, value))
            for name, value in seams.items():
                stack.enter_context(mock.patch.object(sup, name, value))
            logs = stack.enter_context(self.assertLogs("crawler_supervisor", "DEBUG"))
            sup.run()
        return sup, waits, logs

    def test_consecutive_connection_errors_back_off_up_to_the_ceiling(self) -> None:
        _sup, waits, logs = self._run(
            9, instance_seams={"_ensure_conn": mock.Mock(return_value=None)}
        )
        self.assertEqual(waits, [2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0, 300.0])
        self.assertIn(
            "Poll loop error #9; retrying in 300.0s",
            _messages(logs, logging.WARNING)[-1],
        )

    def test_two_failed_spawns_back_off_and_the_good_turn_resets_it(self) -> None:
        spawn = mock.Mock(side_effect=[None, None, mock.Mock(pid=99)])
        _sup, waits, logs = self._run(4, spawn=spawn)
        self.assertEqual(waits, [2.0, 4.0, 2.0, 2.0])
        warnings = _messages(logs, logging.WARNING)
        self.assertIn("Poll loop error #1; retrying in 2.0s", warnings)
        self.assertIn("Poll loop error #2; retrying in 4.0s", warnings)
        self.assertEqual(len(warnings), 2)

    def test_a_full_crew_waits_the_plain_poll(self) -> None:
        # Every slot has a worker: a good turn, not a failure.
        _sup, waits, logs = self._run(2, workers=1)
        self.assertEqual(waits, [2.0, 2.0])
        self.assertEqual(_messages(logs, logging.WARNING), [])

    def test_a_failed_requeue_backs_off(self) -> None:
        # The interval is tiny rather than 1 s: the requeue has to be due on the first turn,
        # and the clock is the real one (a fake clock would leak into the whole process).
        _sup, waits, _logs = self._run(
            2,
            module_seams={"requeue_stale": mock.Mock(side_effect=RuntimeError("boom"))},
            requeue_every=1e-6,
        )
        self.assertEqual(waits, [2.0, 4.0])

    def test_the_watchdog_is_armed_every_turn_and_stopped_on_exit(self) -> None:
        sup, _waits, _logs = self._run(3, workers=1)
        deadline, description = sup.watchdog._deadlines["loop"]
        self.assertEqual(description, "the job polling loop")
        self.assertGreater(deadline, real_time.monotonic())
        self.assertTrue(sup.watchdog.stopped.is_set())


class StandaloneTests(SimpleTestCase):
    def test_the_supervisor_imports_without_django(self) -> None:
        # The supervisor's small footprint depends on this: importing Django would load the
        # ORM (and lncrawl, through settings) in the long-lived container process.
        code = (
            "import sys, crawler_supervisor\n"
            "loaded = sorted(m for m in sys.modules if m.split('.')[0] == 'django')\n"
            "assert not loaded, loaded\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(settings.BASE_DIR)),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
