"""The per-host slowdown of `domain_gate`.

Driven with a fake clock whose sleep advances it, so the whole ramp (1 s to the 60 s cap and
back to 0) runs in no wall-clock time.
"""

import threading

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()

from lncrawl.core import taskman


class FakeTime:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class HostSlowdownTests(SimpleTestCase):
    def setUp(self) -> None:
        self.time = FakeTime()
        self.slowdown = taskman.HostSlowdown(
            clock=self.time.clock, sleep=self.time.sleep
        )

    def _throttle(self, times: int = 1, host: str = "a.example") -> None:
        for _ in range(times):
            self.slowdown.record(host, 429)

    def _clean(self, times: int = 1, host: str = "a.example") -> None:
        for _ in range(times):
            self.slowdown.record(host, 200)

    def test_a_new_host_waits_nothing(self) -> None:
        self.slowdown.wait("a.example")
        self.assertEqual(self.time.slept, [])
        self.assertEqual(self.slowdown.interval("a.example"), 0.0)

    def test_the_first_429_starts_at_one_second_and_doubles(self) -> None:
        intervals = []
        for _ in range(7):
            self._throttle()
            intervals.append(self.slowdown.interval("a.example"))
        # 1, 2, 4, 8, 16, 32, then the 60 s cap.
        self.assertEqual(intervals, [1, 2, 4, 8, 16, 32, 60])

    def test_the_delay_is_waited_before_the_next_request(self) -> None:
        self._throttle()
        self.slowdown.wait("a.example")
        self.assertEqual(self.time.slept, [1.0])

    def test_ten_clean_responses_halve_the_delay(self) -> None:
        self._throttle(6)  # 32 s
        self._clean(9)
        self.assertEqual(self.slowdown.interval("a.example"), 32)
        self._clean(1)
        self.assertEqual(self.slowdown.interval("a.example"), 16)

    def test_halving_below_one_second_returns_to_zero(self) -> None:
        self._throttle()  # 1 s
        self._clean(10)
        self.assertEqual(self.slowdown.interval("a.example"), 0.0)

    def test_a_decayed_host_is_forgotten(self) -> None:
        self._throttle()
        self._clean(10)
        self.time.now += 5  # past the slot the 429 reserved
        self.slowdown.record("a.example", 200)
        self.assertEqual(len(self.slowdown), 0)

    def test_a_transport_error_changes_nothing(self) -> None:
        self._throttle()
        self.slowdown.record("a.example", None)
        self.assertEqual(self.slowdown.interval("a.example"), 1)
        self._clean(9)
        self.slowdown.record("a.example", None)
        # Nine clean answers and one transport error: the error did not count as the tenth.
        self.assertEqual(self.slowdown.interval("a.example"), 1)
        self._clean(1)
        self.assertEqual(self.slowdown.interval("a.example"), 0.0)

    def test_a_served_404_is_clean(self) -> None:
        self._throttle()
        self._clean(10)
        self.assertEqual(self.slowdown.interval("a.example"), 0.0)

    def test_a_server_error_is_not_a_clean_response(self) -> None:
        # A throttled host that then answers 500s is not getting better: ten of them must
        # not halve the delay the 429s earned.
        self._throttle(7)  # 60 s
        for _ in range(10):
            self.slowdown.record("a.example", 500)
        self.assertEqual(self.slowdown.interval("a.example"), 60)

    def test_a_delayed_request_does_not_hold_the_slot_while_it_waits(self) -> None:
        # One permit: a request that took the slot before waiting out the delay would hold
        # it across the sleep, so every other request to the host would queue behind it.
        semaphore = threading.Semaphore(1)
        free_while_waiting: list[bool] = []

        def sleep(seconds: float) -> None:
            # True when the permit was still there: the gate had not taken it yet.
            free = semaphore.acquire(blocking=False)
            free_while_waiting.append(free)
            if free:
                semaphore.release()
            self.time.sleep(seconds)

        slowdown = taskman.HostSlowdown(clock=self.time.clock, sleep=sleep)
        slowdown.record("a.example", 429)  # a 1 s delay
        with slowdown.gate("a.example", semaphore):
            pass
        self.assertEqual(free_while_waiting, [True])
        # And the gate did take and release the slot around the request itself.
        self.assertTrue(semaphore.acquire(blocking=False))
        semaphore.release()

    def test_hosts_are_independent(self) -> None:
        self._throttle(3, host="a.example")
        self.assertEqual(self.slowdown.interval("b.example"), 0.0)

    def test_the_map_is_bounded(self) -> None:
        for number in range(taskman.MAX_HOST_SLOWDOWNS + 20):
            self.slowdown.record(f"host{number}.example", 429)
        self.assertLessEqual(len(self.slowdown), taskman.MAX_HOST_SLOWDOWNS)
        # The most recent host is still there; the oldest was evicted first.
        self.assertEqual(
            self.slowdown.interval(f"host{taskman.MAX_HOST_SLOWDOWNS + 19}.example"), 1
        )
        self.assertEqual(self.slowdown.interval("host0.example"), 0.0)

    def test_gate_observes_a_throttle_and_a_clean_answer(self) -> None:
        gate = self.slowdown.gate("a.example")

        class _Response:
            status_code = 429

        class _Error(Exception):
            response = _Response()

        with self.assertRaises(_Error), gate:
            raise _Error()
        self.assertEqual(self.slowdown.interval("a.example"), 1)

        with gate:  # a clean answer
            pass
        self.assertEqual(self.slowdown.interval("a.example"), 1)

    def test_the_module_slowdown_is_the_one_the_gate_uses(self) -> None:
        taskman.reset_slowdown()
        self.addCleanup(taskman.reset_slowdown)
        manager = taskman.TaskManager(workers=1)
        self.addCleanup(manager.shutdown)
        gate = manager.domain_gate("module.example")

        class _Response:
            status_code = 503

        class _Error(Exception):
            response = _Response()

        with self.assertRaises(_Error), gate:
            raise _Error()
        self.assertEqual(taskman._SLOWDOWN.interval("module.example"), 1)
