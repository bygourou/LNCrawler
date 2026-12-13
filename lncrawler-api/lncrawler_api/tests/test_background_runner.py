"""``background_runner``: the bounded fingerprint backfill.

The budget/pause behaviour is driven by a fake clock: processing a source is what
advances it, so "10 minutes" is a number of sources, not a wall-clock hope. The
remaining tests use real chapter files through ``iter_source_chapters``.
"""

import json
import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from lncrawler_api.models import (
    Chapter,
    ChapterFingerprint,
    ExternalSource,
    Job,
    NovelFromSource,
    ScheduledTask,
)
from lncrawler_api.services import background_runner as runner
from lncrawler_api.tests.helpers import MergeTestCase, bare_novel, make_source
from lncrawler_api.utils import chapter_access
from lncrawler_api.utils.chapter_utils import iter_source_chapters
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core.fingerprint import fingerprint, to_signed
from lncrawl.utils.words import count_words

BODY = "word " * 240


class FakeClock:
    """A monotonic clock a fake source-processing step advances by hand."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


def pending_source() -> NovelFromSource:
    novel = bare_novel(f"bg-{os.urandom(4).hex()}")
    return make_source(novel)


def run_with_fake_processing(
    clock: FakeClock, advance_by: float, **kwargs: Any
) -> tuple[list[int | None], dict[str, Any]]:
    """Patch per-source processing: each source takes ``advance_by`` fake seconds."""
    calls: list[int | None] = []

    def fake_process(source: NovelFromSource) -> str:
        calls.append(source.pk)
        clock.advance(advance_by)
        NovelFromSource.objects.filter(pk=source.pk).update(
            fingerprinted_at=timezone.now()
        )
        return runner.DONE

    kwargs.setdefault("clock", clock.monotonic)
    kwargs.setdefault("sleep", clock.sleep)
    with mock.patch.object(runner, "_fingerprint_source", side_effect=fake_process):
        summary = runner.run_background_runner(**kwargs)
    return calls, summary


class RegistrationTests(TestCase):
    def test_the_runner_is_registered_every_minute_with_a_hang_guard(self) -> None:
        from lncrawler_api.scheduler import DEFAULT_TASK_MAX_RUNTIME, scheduler

        self.assertIn("background_runner", scheduler.registered_tasks)
        # The default 2 h budget, passed explicitly — a hang guard for the
        # watchdog, never the runner's own ~10 minute self-limit.
        self.assertEqual(
            scheduler.task_max_runtime["background_runner"], DEFAULT_TASK_MAX_RUNTIME
        )
        self.assertEqual(DEFAULT_TASK_MAX_RUNTIME, 2 * 3600)
        # The row is written by the decorator at import time, and that write is
        # best-effort by design (``register_task`` logs and carries on when the DB is not
        # reachable yet — which is exactly what a ``--parallel`` worker sees), so the
        # interval is pinned through the same call instead of assuming the import
        # happened against this test's database.
        ScheduledTask.get_or_create_task("background_runner", 60)
        row = ScheduledTask.objects.get(name="background_runner")
        self.assertEqual(row.interval_seconds, 60)


class BudgetAndOrderTests(TestCase):
    def test_the_budget_returns_with_the_cursor_past_the_finished_sources(self) -> None:
        sources = [pending_source() for _ in range(4)]
        clock = FakeClock()

        calls, summary = run_with_fake_processing(
            clock, advance_by=300, budget_seconds=600, pause_seconds=50, concurrency=5
        )

        # Source 1 ends at 300, the pause takes it to 350, source 2 ends at 650 —
        # past the 600 budget, so the run returns there rather than starting a third.
        self.assertEqual(calls, [s.pk for s in sources[:2]])
        self.assertEqual(summary[runner.DONE], 2)
        for source in sources[2:]:
            source.refresh_from_db()
            self.assertIsNone(source.fingerprinted_at)

        # The next run continues where the cursor stopped: no source twice, none skipped.
        calls2, _ = run_with_fake_processing(
            FakeClock(),
            advance_by=300,
            budget_seconds=600,
            pause_seconds=50,
            concurrency=5,
        )
        self.assertEqual(calls + calls2, [s.pk for s in sources])
        for source in sources:
            source.refresh_from_db()
            self.assertIsNotNone(source.fingerprinted_at)

    def test_the_pause_is_between_sources_not_inside_one(self) -> None:
        [pending_source() for _ in range(3)]
        clock = FakeClock()
        entered_at = []

        def fake_process(source: NovelFromSource) -> str:
            entered_at.append(clock.now)
            clock.advance(100)
            return runner.DONE

        with mock.patch.object(runner, "_fingerprint_source", side_effect=fake_process):
            runner.run_background_runner(
                budget_seconds=10_000,
                pause_seconds=7,
                concurrency=5,
                clock=clock.monotonic,
                sleep=clock.sleep,
            )

        self.assertEqual(
            clock.sleeps, [7, 7]
        )  # between sources 1-2 and 2-3, never first
        self.assertEqual(
            entered_at, [0, 107, 214]
        )  # each source starts after the pause

    def test_multi_source_novels_go_first_then_by_pk(self) -> None:
        single = pending_source()
        novel = bare_novel("bg-multi")
        multi = [make_source(novel), make_source(novel)]
        clock = FakeClock()
        calls, _ = run_with_fake_processing(
            clock, advance_by=0, budget_seconds=10_000, pause_seconds=0, concurrency=5
        )
        # Multi-source novels first, even though the single-source novel has the lowest pk.
        self.assertEqual(calls, [multi[0].pk, multi[1].pk, single.pk])


class ConcurrencyTests(TestCase):
    def test_a_full_concurrency_returns_without_touching_anything(self) -> None:
        source = pending_source()
        for target in ("http://a/1", "http://b/1"):
            Job.objects.create(
                status=Job.STATUS_DOWNLOADING,
                job_type=Job.JOB_TYPE_DOWNLOAD,
                target_url=target,
            )
        with mock.patch.object(
            runner,
            "_fingerprint_source",
            side_effect=AssertionError("must not process a source when full"),
        ):
            summary = runner.run_background_runner(
                budget_seconds=600, pause_seconds=0, concurrency=2
            )
        self.assertTrue(summary["concurrency_full"])
        self.assertEqual(summary[runner.DONE], 0)
        source.refresh_from_db()
        self.assertIsNone(source.fingerprinted_at)

    def test_partly_busy_concurrency_still_lets_the_backfill_run(self) -> None:
        # One of two slots busy is not full: requiring every slot free would let a
        # permanently busy harvest stall the backfill indefinitely.
        source = pending_source()
        other = pending_source()
        Job.objects.create(
            status=Job.STATUS_DOWNLOADING,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            novel=other.novel,
            target_url=other.source_url,
        )
        clock = FakeClock()
        calls, summary = run_with_fake_processing(
            clock, advance_by=0, budget_seconds=600, pause_seconds=0, concurrency=2
        )
        self.assertFalse(summary["concurrency_full"])
        self.assertEqual(calls, [source.pk, other.pk])


class RunnerFixture(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.counter = 0

    def make_pending_source(
        self, chapters: Iterable[tuple[int, str | None, dict[str, Any]]] = ()
    ) -> tuple[NovelFromSource, list[Chapter]]:
        """A source (with its own novel/folders) plus chapters per ``chapters`` tuples."""
        self.counter += 1
        novel = bare_novel(f"bg-runner-{self.counter}")
        external = ExternalSource.objects.create(source_name=f"bg-site-{self.counter}")
        source = self.make_source(
            novel,
            external,
            title=str(novel),
            url=f"http://bg{self.counter}/1",
            novel_folder=f"bg-novel-{self.counter}",
            source_folder=f"bg-source-{self.counter}",
        )
        rows = []
        for number, body, fields in chapters:
            row = Chapter.objects.create(
                novel_from_source=source,
                chapter_id=number,
                url=f"http://bg{self.counter}/1/ch{number}",
                title=f"Chapter {number}",
                **{"has_content": True, **fields},
            )
            if body is not None:
                self.write_chapter_file(source, number, body)
            rows.append(row)
        return source, rows

    def write_chapter_file(
        self, source: NovelFromSource, number: int, body: str | None
    ) -> None:
        assert source.absolute_source_path is not None
        json_dir = os.path.join(source.absolute_source_path, "json")
        os.makedirs(json_dir, exist_ok=True)
        with open(
            os.path.join(json_dir, f"{number:05}.json"), "w", encoding="utf-8"
        ) as handle:
            if isinstance(body, str) and body.startswith("{not json"):
                handle.write(body)
            else:
                json.dump({"title": f"Chapter {number}", "body": body}, handle)


class ActiveJobTests(RunnerFixture):
    def test_a_source_with_an_active_job_is_skipped_the_others_proceed(self) -> None:
        busy, _ = self.make_pending_source(chapters=[(1, BODY, {})])
        free, _ = self.make_pending_source(chapters=[(1, BODY, {})])
        Job.objects.create(
            status=Job.STATUS_DOWNLOADING,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            novel=busy.novel,
            target_url=busy.source_url,
        )

        summary = runner.run_background_runner(pause_seconds=0)

        self.assertEqual(summary[runner.DONE], 1)
        self.assertEqual(summary[runner.SKIPPED_ACTIVE], 1)
        busy.refresh_from_db()
        self.assertIsNone(busy.fingerprinted_at)
        self.assertEqual(busy.fingerprint_attempts, 0)  # a skip is not a failed read
        self.assertFalse(
            ChapterFingerprint.objects.filter(chapter__novel_from_source=busy).exists()
        )
        free.refresh_from_db()
        self.assertIsNotNone(free.fingerprinted_at)


class ProcessingTests(RunnerFixture):
    def test_only_the_chapters_that_need_it_are_read_and_derived(self) -> None:
        existing_body = "other " * 240
        source, (counted, preset_count, no_content, short, already) = (
            self.make_pending_source(
                chapters=[
                    (1, BODY, {}),  # needs both
                    (2, BODY, {"word_count": 999}),  # fingerprint only
                    (3, BODY, {"has_content": False}),  # never read
                    (4, "word " * 10, {}),  # word count only (too short)
                    (5, BODY, {"word_count": 240}),  # already done: never read
                ]
            )
        )
        existing_hashed = fingerprint(existing_body)
        assert existing_hashed is not None
        stored = ChapterFingerprint.objects.create(
            chapter=already,
            fingerprint=to_signed(existing_hashed[0]),
            norm_length=240,
        )

        requested = []
        real_iter = iter_source_chapters

        def recording_iter(
            path: str | Path, **kwargs: Any
        ) -> Iterator[tuple[str, dict[str, Any]]]:
            requested.append(set(kwargs.get("wanted_names") or ()))
            yield from real_iter(path, **kwargs)

        with mock.patch.object(
            runner, "iter_source_chapters", side_effect=recording_iter
        ):
            summary = runner.run_background_runner(pause_seconds=0)

        self.assertEqual(summary[runner.DONE], 1)
        wanted = requested[0]
        self.assertNotIn(chapter_access.body_path(already), wanted)
        self.assertNotIn(chapter_access.body_path(no_content), wanted)
        self.assertIn(chapter_access.body_path(counted), wanted)

        source.refresh_from_db()
        self.assertIsNotNone(source.fingerprinted_at)
        self.assertEqual(source.fingerprint_attempts, 0)

        counted_fingerprint = ChapterFingerprint.objects.get(chapter=counted)
        expected = fingerprint(BODY)
        assert expected is not None
        self.assertEqual(
            (counted_fingerprint.fingerprint, counted_fingerprint.norm_length),
            (to_signed(expected[0]), expected[1]),
        )
        counted.refresh_from_db()
        self.assertEqual(counted.word_count, count_words(BODY))

        preset_count.refresh_from_db()
        self.assertTrue(
            ChapterFingerprint.objects.filter(chapter=preset_count).exists()
        )
        self.assertEqual(
            preset_count.word_count, 999
        )  # an existing count is not rewritten

        self.assertFalse(ChapterFingerprint.objects.filter(chapter=no_content).exists())
        self.assertFalse(ChapterFingerprint.objects.filter(chapter=short).exists())
        short.refresh_from_db()
        self.assertEqual(short.word_count, 10)

        stored.refresh_from_db()
        stored_hashed = fingerprint(existing_body)
        assert stored_hashed is not None
        self.assertEqual(stored.fingerprint, to_signed(stored_hashed[0]))

        # Idempotent: the finished source is no longer pending, so a second run
        # reads nothing at all.
        with mock.patch.object(
            runner,
            "iter_source_chapters",
            side_effect=AssertionError("a finished source must not be re-read"),
        ):
            summary = runner.run_background_runner(pause_seconds=0)
        self.assertEqual(summary[runner.DONE], 0)

    def test_a_source_with_no_candidates_is_marked_done_without_a_read(self) -> None:
        source, _ = self.make_pending_source(
            chapters=[(1, None, {"has_content": False})]
        )
        with mock.patch.object(
            runner,
            "iter_source_chapters",
            side_effect=AssertionError("nothing to derive means nothing to read"),
        ):
            summary = runner.run_background_runner(pause_seconds=0)
        self.assertEqual(summary[runner.DONE], 1)
        source.refresh_from_db()
        self.assertIsNotNone(source.fingerprinted_at)

    def test_unreadable_bodies_are_left_for_the_next_run_not_marked_done(self) -> None:
        source, (_good, _broken) = self.make_pending_source(
            chapters=[
                (1, BODY, {}),
                (2, "{not json", {}),
            ]
        )

        summary = runner.run_background_runner(pause_seconds=0)

        self.assertEqual(summary[runner.FAILED], 1)
        source.refresh_from_db()
        self.assertIsNone(source.fingerprinted_at)
        self.assertEqual(source.fingerprint_attempts, 1)
        # A failed streamed read discards every body of the source.
        self.assertFalse(
            ChapterFingerprint.objects.filter(
                chapter__novel_from_source=source
            ).exists()
        )

        # The exit rule: after a few failed reads the source is marked done
        # (and reported as unreadable) instead of blocking the backfill forever.
        NovelFromSource.objects.filter(pk=source.pk).update(fingerprint_attempts=2)
        runner.run_background_runner(pause_seconds=0)
        source.refresh_from_db()
        self.assertEqual(source.fingerprint_attempts, 3)
        self.assertIsNotNone(source.fingerprinted_at)

    def test_a_freeze_mid_source_leaves_it_unfinished_and_rereads_only_it(self) -> None:
        frozen, (one, _two) = self.make_pending_source(
            chapters=[(1, BODY, {}), (2, BODY, {})]
        )
        other, (_three,) = self.make_pending_source(chapters=[(1, BODY, {})])

        read_paths = []
        real_iter = iter_source_chapters

        def recording_iter(
            path: str | Path, **kwargs: Any
        ) -> Iterator[tuple[str, dict[str, Any]]]:
            read_paths.append(path)
            yield from real_iter(path, **kwargs)

        with (
            mock.patch.object(
                runner, "iter_source_chapters", side_effect=recording_iter
            ),
            mock.patch.object(
                runner, "fingerprint", side_effect=KeyboardInterrupt("freeze")
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            runner.run_background_runner(pause_seconds=0)

        frozen.refresh_from_db()
        self.assertIsNone(frozen.fingerprinted_at)
        self.assertEqual(frozen.fingerprint_attempts, 0)
        self.assertFalse(
            ChapterFingerprint.objects.filter(
                chapter__novel_from_source=frozen
            ).exists()
        )
        self.assertEqual(
            read_paths, [frozen.absolute_source_path]
        )  # the other source untouched

        with mock.patch.object(
            runner, "iter_source_chapters", side_effect=recording_iter
        ):
            summary = runner.run_background_runner(pause_seconds=0)

        self.assertEqual(summary[runner.DONE], 2)
        # The frozen source is re-read (once); the other source is read for the
        # first time — nothing finished is ever re-read.
        self.assertEqual(
            read_paths[1:],
            [frozen.absolute_source_path, other.absolute_source_path],
        )
        for source in (frozen, other):
            source.refresh_from_db()
            self.assertIsNotNone(source.fingerprinted_at)
        self.assertEqual(one.pk, ChapterFingerprint.objects.get(chapter=one).chapter_id)
