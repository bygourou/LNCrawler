"""The in-process watchdog of the scheduler and the crawler supervisor.

`os._exit` is patched everywhere except in the one subprocess test, which proves the real
exit: a watchdog that raised would be worse than none.
"""

import os
import subprocess
import sys
import threading
import time
from contextlib import AbstractContextManager
from datetime import timedelta
from pathlib import Path
from typing import Any, Never
from unittest import mock

import watchdog
from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from lncrawler_api.models import ScheduledTask
from lncrawler_api.scheduler import (
    DEFAULT_TASK_MAX_RUNTIME,
    HOUR,
    WEEKLY_TASK_MAX_RUNTIME,
    scheduler,
)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class WatchdogTests(SimpleTestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.fired: list[Any] = []
        self.exited: list[str] = []
        self.dog = watchdog.Watchdog(
            "test", on_fire=self.fired.append, clock=self.clock, hook_timeout=1
        )

    def _die(self) -> AbstractContextManager[Any]:
        return mock.patch.object(watchdog, "die", side_effect=self.exited.append)

    def test_a_freshly_watched_key_is_not_expired(self) -> None:
        self.dog.watch("loop", 600, "the loop")
        self.assertEqual(self.dog.expired(), [])
        self.clock.now += 599
        self.assertEqual(self.dog.expired(), [])

    def test_a_key_past_its_deadline_expires(self) -> None:
        self.dog.watch("loop", 600, "the loop")
        self.clock.now += 600
        self.assertEqual(self.dog.expired(), [("loop", "the loop")])

    def test_refreshing_rearms_the_deadline(self) -> None:
        self.dog.watch("loop", 600, "the loop")
        self.clock.now += 500
        self.dog.watch("loop", 600, "the loop")
        self.clock.now += 500
        self.assertEqual(self.dog.expired(), [])

    def test_release_stops_watching_a_key(self) -> None:
        # A running task is judged by its own budget, never by the loop's silence.
        self.dog.watch("loop", 600, "the loop")
        self.dog.watch("task", 60, "task 'x'")
        self.dog.release("loop")
        self.clock.now += 700
        self.assertEqual(self.dog.expired(), [("task", "task 'x'")])

    def test_firing_names_the_hung_loop_and_runs_the_hook(self) -> None:
        self.dog.watch("loop", 600, "the loop")
        self.clock.now += 600
        with self._die() as die:
            self.assertEqual(self.dog.check(), [("loop", "the loop")])
        self.assertEqual(len(self.fired), 1)
        self.assertIn("test watchdog: the loop stopped ticking", die.call_args[0][0])

    def test_a_failing_hook_still_exits(self) -> None:
        self.dog.on_fire = mock.Mock(side_effect=RuntimeError("db gone"))
        self.dog.watch("loop", 0.0, "the loop")
        with self._die() as die:
            self.dog.check()
        die.assert_called_once()

    def test_a_stuck_hook_does_not_keep_the_process_alive(self) -> None:
        stuck = threading.Event()  # never set: the hook hangs
        self.dog.on_fire = lambda late: stuck.wait(30)
        self.dog.hook_timeout = 0.1
        self.dog.watch("loop", 0.0, "the loop")
        started = time.monotonic()
        with self._die() as die:
            self.dog.check()
        self.assertLess(time.monotonic() - started, 5)
        die.assert_called_once()
        stuck.set()  # let the hook thread end

    def test_a_deadline_rearmed_during_the_check_does_not_fire(self) -> None:
        # The snapshot is up to five seconds old: a task that just finished must not cost
        # a restart.
        with (
            mock.patch.object(
                self.dog, "expired", side_effect=[[("loop", "the loop")], []]
            ),
            self._die() as die,
        ):
            self.dog.check()
        die.assert_not_called()

    def test_start_twice_keeps_one_thread_and_stop_allows_a_restart(self) -> None:
        self.dog.clock = time.monotonic
        self.dog.start(every=0.01)
        first = self.dog._thread
        self.dog.start(every=0.01)
        self.assertIs(self.dog._thread, first)
        self.dog.stop()
        self.dog.start(every=0.01)
        self.assertIsNot(self.dog._thread, first)
        thread = self.dog._thread
        assert thread is not None
        self.assertTrue(thread.is_alive())
        self.dog.stop()

    def test_the_thread_fires_once_the_clock_passes_the_deadline(self) -> None:
        self.dog.clock = time.monotonic
        self.dog.watch("loop", 0.05, "the loop")

        def die(_message: str) -> None:
            self.exited.append(_message)
            self.dog.stopped.set()  # the watchdog thread cannot join itself

        with mock.patch.object(watchdog, "die", side_effect=die):
            self.dog.start(every=0.01)
            deadline = time.monotonic() + 5
            while not self.exited and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(len(self.exited), 1)
        self.dog.stop()


class RealExitTests(SimpleTestCase):
    def test_the_watchdog_exits_the_process_with_code_1(self) -> None:
        # The real thing: os._exit leaves without unwinding, so the container restarts.
        api_dir = str(Path(settings.BASE_DIR))
        code = (
            "import atexit, sys\n"
            "atexit.register(lambda: sys.exit(99))  # must not run\n"
            "import watchdog\n"
            "dog = watchdog.Watchdog('subprocess')\n"
            "dog.watch('loop', 0.1, 'the loop')\n"
            "dog.start(every=0.05)\n"
            "import time; time.sleep(30)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=api_dir,
            capture_output=True,
            text=True,
            env={k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"},
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("subprocess watchdog: the loop stopped ticking", result.stderr)


class TaskBudgetTests(TestCase):
    def test_the_default_budget_is_two_hours_and_six_for_a_weekly_task(self) -> None:
        self.assertEqual(DEFAULT_TASK_MAX_RUNTIME, 2 * HOUR)
        self.assertEqual(scheduler.task_max_runtime["prune_library"], 2 * HOUR)
        self.assertEqual(scheduler.task_max_runtime["refresh_novel_rankings"], 2 * HOUR)
        self.assertEqual(
            scheduler.task_max_runtime["calculate_similarities"],
            WEEKLY_TASK_MAX_RUNTIME,
        )

    def test_an_explicit_budget_wins(self) -> None:
        name = "watchdog-budget-test"

        @scheduler.register_task(60, name=name, max_runtime=42)
        def _task() -> None:
            pass

        try:
            self.assertEqual(scheduler.task_max_runtime[name], 42)
        finally:
            scheduler.registered_tasks.pop(name, None)
            scheduler.task_max_runtime.pop(name, None)
            ScheduledTask.objects.filter(name=name).delete()

    def test_a_running_task_replaces_the_loop_timeout_with_its_own_budget(self) -> None:
        clock = FakeClock()
        dog = scheduler.watchdog
        original = (dog.clock, dog.on_fire)
        dog.clock, dog.on_fire = clock, None
        task = ScheduledTask.get_or_create_task("prune_library", 600)
        ScheduledTask.objects.filter(pk=task.pk).update(
            next_run_at=timezone.now() - timedelta(minutes=1),
            locked_until=None,
            worker_id=None,
            status="pending",
        )
        claimed = ScheduledTask.acquire_lock("prune_library", scheduler.worker_id)
        assert claimed is not None
        seen: dict[str, Any] = {}

        def running_task() -> None:
            seen["deadlines"] = dict(dog._deadlines)
            seen["current_task"] = scheduler.current_task

        real_task = scheduler.registered_tasks["prune_library"]
        scheduler.registered_tasks["prune_library"] = running_task
        try:
            dog.watch("loop", 600, "the scheduler loop")
            scheduler._execute_task(claimed)
            self.assertNotIn(
                "loop", seen["deadlines"]
            )  # the loop is blocked on purpose
            deadline, description = seen["deadlines"]["task"]
            self.assertEqual(description, "task 'prune_library'")
            self.assertEqual(
                deadline - clock.now, 2 * HOUR + watchdog.MAX_SILENCE_SECONDS
            )
            self.assertEqual(seen["current_task"].pk, claimed.pk)
            # Back to the loop's own timeout once the task is over.
            self.assertNotIn("task", dog._deadlines)
            self.assertEqual(
                dog._deadlines["loop"][0] - clock.now, watchdog.MAX_SILENCE_SECONDS
            )
            self.assertIsNone(scheduler.current_task)
        finally:
            scheduler.registered_tasks["prune_library"] = real_task
            dog.clock, dog.on_fire = original
            dog._deadlines.clear()
            task.delete()

    def test_a_task_that_runs_past_its_budget_fires_and_releases_its_lock(self) -> None:
        task = ScheduledTask.get_or_create_task("prune_library", 600)
        ScheduledTask.objects.filter(pk=task.pk).update(
            next_run_at=timezone.now() - timedelta(minutes=1),
            locked_until=None,
            worker_id=None,
            status="pending",
        )
        claimed = ScheduledTask.acquire_lock("prune_library", scheduler.worker_id)
        assert claimed is not None
        clock = FakeClock()
        dog = scheduler.watchdog
        original = (dog.clock, dog.on_fire)
        dog.clock = clock
        real_task = scheduler.registered_tasks["prune_library"]
        fired: list[str] = []

        def hung_task() -> Never:
            # Past 2 h + 10 min: the watchdog fires (in its own thread; the lock release
            # it also runs is covered by the next test, which drives it directly).
            clock.now += 2 * HOUR + watchdog.MAX_SILENCE_SECONDS
            with mock.patch.object(watchdog, "die", side_effect=fired.append):
                dog.check()
            raise RuntimeError("the watchdog exited here")

        scheduler.registered_tasks["prune_library"] = hung_task
        try:
            scheduler._execute_task(claimed)
            self.assertEqual(len(fired), 1)
            self.assertIn("task 'prune_library'", fired[0])
        finally:
            scheduler.registered_tasks["prune_library"] = real_task
            scheduler.registered_tasks["prune_library"] = real_task
            dog.clock, dog.on_fire = original
            dog._deadlines.clear()
            task.delete()

    def test_a_raising_task_still_gives_the_loop_its_timeout_back(self) -> None:
        task = ScheduledTask.get_or_create_task("prune_library", 600)
        ScheduledTask.objects.filter(pk=task.pk).update(
            next_run_at=timezone.now() - timedelta(minutes=1),
            locked_until=None,
            worker_id=None,
            status="pending",
        )
        claimed = ScheduledTask.acquire_lock("prune_library", scheduler.worker_id)
        assert claimed is not None
        dog = scheduler.watchdog
        real_task = scheduler.registered_tasks["prune_library"]

        def boom() -> Never:
            raise RuntimeError("boom")

        scheduler.registered_tasks["prune_library"] = boom
        try:
            scheduler._execute_task(claimed)
            self.assertIsNone(scheduler.current_task)
            self.assertNotIn("task", dog._deadlines)
            self.assertIn("loop", dog._deadlines)
            claimed.refresh_from_db()
            self.assertEqual(claimed.status, "failed")
        finally:
            scheduler.registered_tasks["prune_library"] = real_task
            dog._deadlines.clear()
            task.delete()

    def test_a_disabled_scheduler_keeps_its_loop_watched(self) -> None:
        # SCHEDULER_ENABLED=False keeps the loop turning (stale-lock cleanup), so its
        # watchdog key must stay armed: a hung disabled scheduler is still hung.
        dog = scheduler.watchdog
        dog._deadlines.clear()
        original = scheduler.running
        scheduler.running = True

        def fake_sleep(_seconds: float) -> None:
            scheduler.running = False

        try:
            with (
                mock.patch(
                    "lncrawler_api.scheduler.scheduler_enabled", return_value=False
                ),
                mock.patch("lncrawler_api.scheduler.time.sleep", fake_sleep),
                mock.patch("lncrawler_api.scheduler.close_old_connections"),
                mock.patch.object(scheduler, "_remove_orphan_tasks"),
            ):
                scheduler._run_task_loop()
            self.assertIn("loop", dog._deadlines)
        finally:
            scheduler.running = original
            dog._deadlines.clear()

    def test_a_hung_task_lock_is_released_before_the_exit(self) -> None:
        # Otherwise the retry after the restart waits for the 30 min the lock grants.
        task = ScheduledTask.get_or_create_task("prune_library", 600)
        ScheduledTask.objects.filter(pk=task.pk).update(
            next_run_at=timezone.now() - timedelta(minutes=1),
            locked_until=None,
            worker_id=None,
            status="pending",
        )
        claimed = ScheduledTask.acquire_lock("prune_library", scheduler.worker_id)
        assert claimed is not None
        original, scheduler.current_task = scheduler.current_task, claimed
        try:
            with mock.patch("lncrawler_api.scheduler.close_old_connections"):
                scheduler._release_hung_task_lock([("task", "task 'prune_library'")])
            claimed.refresh_from_db()
            self.assertEqual(claimed.status, "failed")
            self.assertIsNone(claimed.locked_until)
            self.assertIsNone(claimed.worker_id)
            self.assertIn("Watchdog", claimed.error_message)
            self.assertLessEqual(claimed.next_run_at, claimed.updated_at)
        finally:
            scheduler.current_task = original
            task.delete()
