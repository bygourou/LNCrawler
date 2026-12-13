"""The daily live check: the list, the gate, the report.

Nothing here touches the network: the per-source runner is faked with scorecard JSONs
written the way `verify --json` writes them, and the registry is faked with classes
whose template ancestor carries the `is_template` mark the real templates carry.

What is pinned: the list's ranking (count desc, identifier asc tie-break), the
2-per-family additions after it, both deduplicated and stable under input shuffling;
The classification (passed / info-only / gate-failed / could-not-run, the gate
failure named with its check); a timed-out source reported as could-not-run without
stopping the rest; the four exit-code cases; and the report layout, including that a
completed day refuses a second run unless `--force` says otherwise.
"""

import io
import json
import subprocess
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from lncrawler_api.management.commands.live_check import (
    FALLBACK_NOTE,
    SourceRow,
    best_crawled_novel,
    build_live_check_list,
    classify_run,
    crawled_novel_url,
    dedupe_sources,
    default_runner,
    run_source,
    scorecard_filename,
    template_family,
)
from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    Novel,
    NovelFromSource,
    ReadingHistory,
)
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path
from lncrawler_api.verify.checks import GATE_SET

ensure_crawler_on_path()


def row(
    identifier: str, count: int, family: str | None = None, enabled: bool = True
) -> SourceRow:
    return {
        "identifier": identifier,
        "count": count,
        "enabled": enabled,
        "family": family,
    }


def payload(
    source: str = "src.test", chapters: int = 3, **check_overrides: tuple[str, str]
) -> dict[str, Any]:
    """A passing live scorecard JSON, as `verify --json` writes it, with overrides."""
    checks: dict[str, tuple[str, str]] = {
        "record": ("pass", "a v2 meta.json, mapped to a valid record"),
        "title": ("pass", "a title and 3 chapter(s) listed"),
        "volumes": ("pass", "1 volume(s), need 1"),
        "genres": ("pass", "2 genre(s), need 1"),
        "groups": ("pass", "1 group(s), need 1"),
        "volume_covers": ("pass", "1 of 1 volume(s) have a cover_url, need 1"),
        "chapter_numbers": (
            "pass",
            "100.0% of 3 main chapters have a site number, need 90%",
        ),
        "search": ("n/a", "no --query was given"),
        "browse": ("pass", "3 browse result(s), need 1"),
        "order": (
            "pass",
            "100.0% of 2 adjacent main pairs are non-decreasing, need 95%",
        ),
        "number_parse": (
            "pass",
            "100.0% of 3 main chapters have a number (en), need 80%",
        ),
        "gaps": ("pass", "0 of 3 integers missing across 1 volume(s), need <5%"),
        "duplicate_bodies": ("pass", "0 of 3 fingerprinted bodies are near-duplicates"),
        "footer_line": ("pass", "no line in ≥80% of 3 bodies"),
        "short_chapters": ("pass", "3 main bodies, none under 50 words"),
        "language": ("pass", "3/3 samples read en (need 2), detected: en, en, en"),
        "cover": ("pass", "600x800 JPEG (need ≥100x100)"),
        "locked": ("n/a", "no locked chapter"),
        "mtl_flags": (
            "info",
            "chapters=3 disclosure=0 cjk_residue=0 llm_leftover=0 flagged=no",
        ),
    }
    for name, verdict_detail in check_overrides.items():
        checks[name] = verdict_detail

    def scorecard_check(name: str, threshold: str, detail: str) -> dict[str, Any]:
        # As `verify --json` writes it: gate/threshold alongside verdict,
        # where a non-gate check reports `info` whatever its threshold did.
        gate = name in GATE_SET
        verdict = threshold if gate or threshold in ("n/a", "info") else "info"
        return {
            "name": name,
            "verdict": verdict,
            "threshold": threshold,
            "gate": gate,
            "detail": detail,
            "value": None,
        }

    return {
        "source": source,
        "mode": "live",
        "record": f"https://{source}/novel/x",
        "language": "en",
        "chapters": chapters,
        "bodies_read": 3,
        "verdict": "fail"
        if any(
            name in GATE_SET and threshold == "fail"
            for name, (threshold, _detail) in checks.items()
        )
        else "pass",
        "counts": {},
        "checks": [
            scorecard_check(name, threshold, detail)
            for name, (threshold, detail) in checks.items()
        ],
        "mtl_flags": {},
    }


class _FakeRunner:
    """A runner(source, json_path, timeout) driven by a {source: behaviour} table.

    A behaviour is a payload dict (written to json_path, exit 0 or 1 as its verdict
    says), the string 'timeout', the string 'exit2', or a callable taking the json
    path for anything else. The calls are recorded on the instance.
    """

    def __init__(self, behaviour: dict[str, Any]) -> None:
        self.behaviour = behaviour
        self.calls: list[tuple[str, Path, float, str | None]] = []

    def __call__(
        self,
        source: str,
        json_path: str | Path,
        timeout: float,
        novel_url: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((source, Path(json_path), timeout, novel_url))
        action = self.behaviour[source]
        if action == "timeout":
            raise subprocess.TimeoutExpired(cmd="verify", timeout=timeout)
        if action == "exit2":
            return subprocess.CompletedProcess(
                args=[],
                returncode=2,
                stdout="",
                stderr=f"verify: cannot reach {source}\n",
            )
        if callable(action):
            return cast(subprocess.CompletedProcess[str], action(Path(json_path)))
        Path(json_path).write_text(json.dumps(action), encoding="utf-8")
        return subprocess.CompletedProcess(
            args=[],
            returncode=1 if action["verdict"] == "fail" else 0,
            stdout="",
            stderr="",
        )


def fake_runner(behaviour: dict[str, Any]) -> _FakeRunner:
    return _FakeRunner(behaviour)


class ListBuildingTests(TestCase):
    def test_top_by_count_then_two_per_family_not_already_present(self) -> None:
        rows = [
            row("mad-a.test", 1, "lncrawl.templates.madara"),
            row("big.test", 50),
            row("mad-b.test", 2, "lncrawl.templates.madara"),
            row("wp-a.test", 3, "lncrawl.templates.wpcom_api"),
            row("second.test", 40),
            row("mad-c.test", 5, "lncrawl.templates.madara"),
            row("third.test", 30),
            row("wp-b.test", 4, "lncrawl.templates.wpcom_api"),
            row("wp-c.test", 6, "lncrawl.templates.wpcom_api"),
            row("off.test", 999, "lncrawl.templates.madara", enabled=False),
        ]
        self.assertEqual(
            build_live_check_list(rows, top=3, per_family=2),
            [
                "big.test",
                "second.test",
                "third.test",  # the top 3
                "mad-c.test",
                "mad-b.test",  # madara's 2 (mad-a.test is 3rd)
                "wp-c.test",
                "wp-b.test",  # wpcom_api's 2
            ],
        )

    def test_family_already_covered_by_the_top_gets_no_duplicate(self) -> None:
        rows = [
            row("mad-top.test", 10, "lncrawl.templates.madara"),
            row("mad-2.test", 2, "lncrawl.templates.madara"),
            row("mad-3.test", 1, "lncrawl.templates.madara"),
            row("other.test", 5),
        ]
        result = build_live_check_list(rows, top=2, per_family=2)
        self.assertEqual(
            result, ["mad-top.test", "other.test", "mad-2.test", "mad-3.test"]
        )
        self.assertEqual(len(result), len(set(result)))

    def test_ties_break_on_identifier_and_shuffled_rows_give_the_same_list(
        self,
    ) -> None:
        rows = [row("b.test", 7), row("a.test", 7), row("c.test", 7)]
        expected = ["a.test", "b.test", "c.test"]
        self.assertEqual(build_live_check_list(rows, top=100, per_family=2), expected)
        self.assertEqual(
            build_live_check_list(list(reversed(rows)), top=100, per_family=2), expected
        )
        self.assertEqual(build_live_check_list(rows, top=100, per_family=2), expected)

    def test_template_family_is_the_first_marked_ancestor(self) -> None:
        class GenericBase:
            pass

        class MadaraTemplate(GenericBase):
            is_template = True

        class MadaraTLTemplate(MadaraTemplate):
            is_template = True

        class Source(MadaraTLTemplate):
            pass

        class PlainSource(GenericBase):
            pass

        self.assertEqual(template_family(Source), MadaraTLTemplate.__module__)
        self.assertIsNone(template_family(PlainSource))
        self.assertIsNone(template_family(GenericBase))


class ClassificationTests(TestCase):
    def test_passing_scorecard_passes(self) -> None:
        outcome = classify_run("src.test", payload())
        self.assertEqual(outcome.status, "passed")

    def test_non_gate_failure_is_info_only(self) -> None:
        outcome = classify_run(
            "src.test", payload(volumes=("fail", "0 volume(s), need 1"))
        )
        self.assertEqual(outcome.status, "info-only")
        self.assertIn("volumes", outcome.reason)

    def test_title_gate_failure_is_gate_failed(self) -> None:
        # `title` is a gate check; a local gate copy without it (the old
        # live_check set) reported this info-only. The scorecard's own fields decide.
        scorecard = payload(title=("fail", "no title or no chapter was listed"))
        title_check = next(c for c in scorecard["checks"] if c["name"] == "title")
        self.assertEqual(
            (title_check["gate"], title_check["verdict"], title_check["threshold"]),
            (True, "fail", "fail"),
        )
        outcome = classify_run("src.test", scorecard)
        self.assertEqual(outcome.status, "gate-failed")
        self.assertIn("title", outcome.reason)

    def test_info_only_threshold_failure_on_non_gate_checks_only(self) -> None:
        # A non-gate check missing its threshold reports verdict `info`, never
        # `fail`: only `threshold == 'fail'` on a non-gate check makes it info-only
        # (and it must not gate, however loudly the threshold failed).
        scorecard = payload(volumes=("fail", "0 volume(s), need 1"))
        volumes_check = next(c for c in scorecard["checks"] if c["name"] == "volumes")
        self.assertEqual(
            (
                volumes_check["gate"],
                volumes_check["verdict"],
                volumes_check["threshold"],
            ),
            (False, "info", "fail"),
        )
        outcome = classify_run("src.test", scorecard)
        self.assertEqual(outcome.status, "info-only")
        self.assertIn("volumes", outcome.reason)

    def test_gate_failure_is_named_with_its_check(self) -> None:
        outcome = classify_run(
            "src.test",
            payload(
                language=("fail", "0/3 samples read en (need 2), detected: de, de, de")
            ),
        )
        self.assertEqual(outcome.status, "gate-failed")
        self.assertIn("language", outcome.reason)
        self.assertIn("0/3 samples read en", outcome.reason)

    def test_na_gate_check_is_muted_not_failed(self) -> None:
        outcome = classify_run(
            "src.test", payload(cover=("n/a", "the record has no cover_url"))
        )
        self.assertEqual(outcome.status, "passed")
        self.assertTrue(outcome.muted_by_na)


class RunSourceTests(TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_timeout_is_could_not_run_and_names_the_timeout(self) -> None:
        runner = fake_runner({"slow.test": "timeout"})
        outcome = run_source("slow.test", self.dir / "slow.test.json", 7, runner=runner)
        self.assertEqual(outcome.status, "could-not-run")
        self.assertIn("timed out after 7s", outcome.reason)

    def test_verify_exit_2_is_could_not_run_with_its_message(self) -> None:
        runner = fake_runner({"down.test": "exit2"})
        outcome = run_source("down.test", self.dir / "down.test.json", 7, runner=runner)
        self.assertEqual(outcome.status, "could-not-run")
        self.assertIn("cannot reach down.test", outcome.reason)

    def test_default_runner_puts_the_url_on_the_verify_command_line(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        with mock.patch(
            "lncrawler_api.management.commands.live_check.subprocess.run",
            return_value=completed,
        ) as run:
            default_runner(
                "a.test",
                self.dir / "a.test.json",
                7,
                novel_url="https://a.test/novel/x",
            )
        argv = run.call_args.args[0]
        self.assertEqual(argv[1:4], ["manage.py", "verify", "a.test"])
        self.assertEqual(argv[argv.index("--url") + 1], "https://a.test/novel/x")
        with mock.patch(
            "lncrawler_api.management.commands.live_check.subprocess.run",
            return_value=completed,
        ) as run:
            default_runner("a.test", self.dir / "a.test.json", 7)
        self.assertNotIn("--url", run.call_args.args[0])

    def test_a_good_exit_without_a_scorecard_is_could_not_run(self) -> None:
        def no_file(_path: str | Path) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr=""
            )

        outcome = run_source(
            "src.test",
            self.dir / "src.test.json",
            7,
            runner=lambda s, p, t, novel_url=None: no_file(p),
        )
        self.assertEqual(outcome.status, "could-not-run")
        self.assertIn("no readable scorecard", outcome.reason)


class CrawledNovelChoiceTests(TestCase):
    """The DB novel pick: most `has_content` chapters, then most recently read, then pk."""

    def make_crawled(
        self,
        external: ExternalSource,
        slug: str,
        url: str,
        content: int = 0,
        empty: int = 0,
    ) -> NovelFromSource:
        novel = Novel.objects.create(slug=slug)
        source_novel = NovelFromSource.objects.create(
            novel=novel,
            title=slug,
            source_url=url,
            external_source=external,
        )
        for index in range(content):
            Chapter.objects.create(
                novel_from_source=source_novel,
                chapter_id=index + 1,
                url=f"{url}/c{index}",
                title=f"Chapter {index}",
                has_content=True,
            )
        for index in range(empty):
            Chapter.objects.create(
                novel_from_source=source_novel,
                chapter_id=100 + index,
                url=f"{url}/e{index}",
                title=f"Empty {index}",
                has_content=False,
            )
        return source_novel

    def mark_read(self, source_novel: NovelFromSource, days_ago: int) -> ReadingHistory:
        user = get_user_model().objects.create_user(
            username=f"reader-{source_novel.pk}",
            email=f"reader-{source_novel.pk}@example.test",
        )
        history = ReadingHistory.objects.create(
            user=user, novel=source_novel.novel, source=source_novel
        )
        ReadingHistory.objects.filter(pk=history.pk).update(
            last_read_at=timezone.now() - timedelta(days=days_ago)
        )
        return history

    def test_most_has_content_chapters_wins_over_recency_and_pk(self) -> None:
        external = ExternalSource.objects.create(
            source_name="pick.test", key="pick.test"
        )
        small_recent = self.make_crawled(
            external, "small", "https://pick.test/small", content=2
        )
        self.mark_read(small_recent, days_ago=0)
        big = self.make_crawled(
            external, "big", "https://pick.test/big", content=5, empty=3
        )
        self.assertEqual(best_crawled_novel("pick.test"), big)
        self.assertEqual(crawled_novel_url("pick.test"), "https://pick.test/big")

    def test_tied_content_breaks_on_most_recent_read_then_lowest_pk(self) -> None:
        external = ExternalSource.objects.create(source_name="tie.test", key="tie.test")
        # Three tied rows, created in pk order: never read, read long ago, read just now.
        never = self.make_crawled(
            external, "never", "https://tie.test/never", content=2
        )
        old = self.make_crawled(external, "old", "https://tie.test/old", content=2)
        self.mark_read(old, days_ago=30)
        fresh = self.make_crawled(
            external, "fresh", "https://tie.test/fresh", content=2
        )
        self.mark_read(fresh, days_ago=0)
        # Recency beats both the lower pk and the never-read row.
        self.assertEqual(best_crawled_novel("tie.test"), fresh)
        # Equal count and equal (absent) last read: the lowest pk wins, every time.
        external2 = ExternalSource.objects.create(
            source_name="none.test", key="none.test"
        )
        first = self.make_crawled(
            external2, "first", "https://none.test/first", content=1
        )
        self.make_crawled(external2, "second", "https://none.test/second", content=1)
        self.assertEqual(best_crawled_novel("none.test"), first)
        self.assertEqual(best_crawled_novel("none.test"), first)
        self.assertNotEqual(never.pk, fresh.pk)

    def test_no_has_content_row_means_no_crawled_novel(self) -> None:
        external = ExternalSource.objects.create(
            source_name="empty.test", key="empty.test"
        )
        self.make_crawled(
            external, "bare", "https://empty.test/bare", content=0, empty=2
        )
        self.assertIsNone(best_crawled_novel("empty.test"))
        self.assertIsNone(crawled_novel_url("empty.test"))
        self.assertIsNone(crawled_novel_url("absent.test"))

    def test_two_external_sources_of_one_host_pool_into_one_pick(self) -> None:
        dotted = ExternalSource.objects.create(
            source_name="www.pool.test", key="pool.test"
        )
        aliased = ExternalSource.objects.create(
            source_name="pool-alias.test", key="www.pool.test"
        )
        self.make_crawled(dotted, "dotted", "https://pool.test/dotted", content=1)
        pooled = self.make_crawled(
            aliased, "pooled", "https://pool.test/pooled", content=4
        )
        self.assertEqual(crawled_novel_url("pool.test"), pooled.source_url)
        self.assertEqual(
            dedupe_sources(["pool.test", "www.pool.test", "POOL.test"]), ["pool.test"]
        )


class LiveCheckCommandTests(TestCase):
    """The command end to end, on faked runners: layout, summary, exits, no-clobber."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.list_path = self.root / "live_check.txt"
        self.reports = self.root / "reports"
        self.day = "2026-12-12"
        self.report_dir = self.reports / self.day

    def write_list(self, *sources: str) -> None:
        self.list_path.write_text(
            "".join(f"{source}\n" for source in sources), encoding="utf-8"
        )

    def run_command(
        self, behaviour: dict[str, Any], *extra: str
    ) -> tuple[Any, _FakeRunner, str, str]:
        runner = fake_runner(behaviour)
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch(
                "lncrawler_api.management.commands.live_check.default_runner", runner
            ),
            self.assertRaises(SystemExit) as raised,
        ):
            call_command(
                "live_check",
                "--list",
                str(self.list_path),
                "--reports-dir",
                str(self.reports),
                "--date",
                self.day,
                "--timeout",
                "7",
                *extra,
                stdout=out,
                stderr=err,
            )
        return raised.exception.code, runner, out.getvalue(), err.getvalue()

    def make_crawled_source(
        self, source_name: str, url: str, content: int = 1
    ) -> NovelFromSource:
        external = ExternalSource.objects.create(
            source_name=source_name, key=source_name
        )
        novel = Novel.objects.create(slug=source_name.replace(".", "-"))
        source_novel = NovelFromSource.objects.create(
            novel=novel,
            title="That Novel",
            source_url=url,
            external_source=external,
        )
        for index in range(content):
            Chapter.objects.create(
                novel_from_source=source_novel,
                chapter_id=index + 1,
                url=f"{url}/c{index}",
                title=f"Chapter {index}",
                has_content=True,
            )
        return source_novel

    def test_db_novel_url_is_passed_to_verify(self) -> None:
        self.make_crawled_source("a.test", "https://a.test/novel/x", content=3)
        self.write_list("a.test")
        code, runner, _out, _err = self.run_command({"a.test": payload("a.test")})
        self.assertEqual(code, 0)
        self.assertEqual([call[3] for call in runner.calls], ["https://a.test/novel/x"])

    def test_no_crawled_novel_falls_back_and_the_report_line_says_so(self) -> None:
        # A crawled row without any has_content chapter is not a pick: verify chooses.
        self.make_crawled_source("a.test", "https://a.test/novel/x", content=0)
        self.write_list("a.test")
        code, runner, out, _err = self.run_command({"a.test": payload("a.test")})
        self.assertEqual(code, 0)
        self.assertEqual([call[3] for call in runner.calls], [None])
        self.assertIn(FALLBACK_NOTE, out)
        summary = (self.report_dir / "summary.txt").read_text(encoding="utf-8")
        self.assertIn(f"a.test: {FALLBACK_NOTE}", summary)

    def test_two_entries_for_the_same_host_run_once(self) -> None:
        self.write_list("a.test", "www.a.test", "a.test")
        code, runner, _out, _err = self.run_command({"a.test": payload("a.test")})
        self.assertEqual(code, 0)
        self.assertEqual([call[0] for call in runner.calls], ["a.test"])

    def test_all_passed_exits_0_and_writes_the_layout(self) -> None:
        self.write_list("a.test", "b.test")
        code, runner, _out, _err = self.run_command(
            {"a.test": payload("a.test"), "b.test": payload("b.test")}
        )
        self.assertEqual(code, 0)
        self.assertTrue((self.report_dir / "a.test.json").is_file())
        self.assertTrue((self.report_dir / "b.test.json").is_file())
        summary = (self.report_dir / "summary.txt").read_text(encoding="utf-8")
        self.assertIn(
            "ran: 2  passed: 2  info-only: 0  gate-failed: 0  could-not-run: 0", summary
        )
        self.assertIn("a.test, b.test", summary)
        self.assertEqual([call[2] for call in runner.calls], [7, 7])

    def test_info_only_exits_0(self) -> None:
        self.write_list("a.test")
        code, _r, _o, _e = self.run_command(
            {"a.test": payload("a.test", gaps=("fail", "9 of 10 integers missing"))}
        )
        self.assertEqual(code, 0)
        summary = (self.report_dir / "summary.txt").read_text(encoding="utf-8")
        self.assertIn("info-only: 1", summary)
        self.assertIn("a.test: gaps — 9 of 10 integers missing", summary)

    def test_gate_failure_exits_1_and_names_the_check(self) -> None:
        self.write_list("a.test", "b.test")
        code, _r, _o, _e = self.run_command(
            {
                "a.test": payload(
                    "a.test", footer_line=("fail", "1 line(s) in ≥80% of 3 bodies")
                ),
                "b.test": payload("b.test"),
            }
        )
        self.assertEqual(code, 1)
        summary = (self.report_dir / "summary.txt").read_text(encoding="utf-8")
        self.assertIn("gate-failed: 1", summary)
        self.assertIn("a.test: footer_line — 1 line(s)", summary)

    def test_could_not_run_only_exits_2(self) -> None:
        self.write_list("a.test")
        code, _r, _o, _e = self.run_command({"a.test": "exit2"})
        self.assertEqual(code, 2)
        summary = (self.report_dir / "summary.txt").read_text(encoding="utf-8")
        self.assertIn("could-not-run: 1", summary)
        self.assertIn("a.test: verify exited 2", summary)
        self.assertFalse((self.report_dir / "a.test.json").exists())

    def test_one_timeout_does_not_stop_the_others(self) -> None:
        self.write_list("slow.test", "b.test")
        code, runner, _o, _e = self.run_command(
            {"slow.test": "timeout", "b.test": payload("b.test")}
        )
        self.assertEqual(code, 2)
        self.assertEqual([call[0] for call in runner.calls], ["slow.test", "b.test"])
        summary = (self.report_dir / "summary.txt").read_text(encoding="utf-8")
        self.assertIn("passed: 1", summary)
        self.assertIn("could-not-run: 1", summary)
        self.assertIn("slow.test: timed out after 7s", summary)
        self.assertTrue((self.report_dir / "b.test.json").is_file())

    def test_gate_failure_dominates_could_not_run(self) -> None:
        self.write_list("a.test", "down.test")
        code, _r, _o, _e = self.run_command(
            {
                "a.test": payload("a.test", language=("fail", "0/3 samples read en")),
                "down.test": "exit2",
            }
        )
        self.assertEqual(code, 1)

    def test_second_run_same_day_refuses_to_clobber_without_force(self) -> None:
        self.write_list("a.test")
        code, _r, _o, _e = self.run_command({"a.test": payload("a.test")})
        self.assertEqual(code, 0)
        summary_before = (self.report_dir / "summary.txt").read_text(encoding="utf-8")

        code, runner, _o, err = self.run_command({"a.test": payload("a.test")})
        self.assertEqual(code, 2)
        self.assertEqual(runner.calls, [])
        self.assertIn("already exists", err)
        self.assertEqual(
            (self.report_dir / "summary.txt").read_text(encoding="utf-8"),
            summary_before,
        )

        code, runner, _out, _e = self.run_command(
            {"a.test": payload("a.test")}, "--force"
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(runner.calls), 1)

    def test_missing_list_exits_2_without_a_report(self) -> None:
        code, runner, _o, err = self.run_command({})
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)
        self.assertEqual(runner.calls, [])
        self.assertFalse(self.report_dir.exists())

    def test_scorecard_filenames_are_made_safe_and_unique(self) -> None:
        taken: set[str] = set()
        self.assertEqual(
            scorecard_filename("novel bin.com", taken), "novel_bin.com.json"
        )
        self.assertEqual(
            scorecard_filename("novel bin.com", taken), "novel_bin.com_2.json"
        )


class WriteListCommandTests(TestCase):
    """`--write-list` over real rows, with the registry faked by handle."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.list_path = self.root / "live_check.txt"

    def make_source(
        self, name: str, count: int, key: str | None = None
    ) -> ExternalSource:
        external = ExternalSource.objects.create(source_name=name, key=key)
        for index in range(count):
            novel = Novel.objects.create(slug=f"{name}-{index}".replace(".", "-"))
            NovelFromSource.objects.create(
                novel=novel,
                title=f"Novel {index}",
                source_url=f"https://{name}/novel/{index}",
                external_source=external,
            )
        return external

    def test_write_list_ranks_enabled_rows_and_adds_family_sources(self) -> None:
        self.make_source("big.test", 3)
        self.make_source("small.test", 1)
        self.make_source("mad.test", 2)
        self.make_source("off.test", 9)
        families = {
            "big.test": None,
            "small.test": None,
            "mad.test": "lncrawl.templates.madara",
            # off.test is absent: its crawler is disabled, so it resolves to nothing.
        }
        out = io.StringIO()
        with (
            mock.patch(
                "lncrawler_api.management.commands.live_check.load_enabled_families",
                return_value=families,
            ),
            self.assertRaises(SystemExit) as raised,
        ):
            call_command(
                "live_check",
                "--write-list",
                "--list",
                str(self.list_path),
                "--top",
                "1",
                "--per-family",
                "1",
                stdout=out,
            )
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(
            self.list_path.read_text(encoding="utf-8"), "big.test\nmad.test\n"
        )

    def test_write_list_dry_run_writes_nothing_and_is_stable(self) -> None:
        self.make_source("b.test", 1)
        self.make_source("a.test", 1)
        families = {"a.test": None, "b.test": None}
        outputs = []
        for _ in range(2):
            out = io.StringIO()
            with (
                mock.patch(
                    "lncrawler_api.management.commands.live_check.load_enabled_families",
                    return_value=families,
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                call_command(
                    "live_check",
                    "--write-list",
                    "--dry-run",
                    "--list",
                    str(self.list_path),
                    stdout=out,
                )
            self.assertEqual(raised.exception.code, 0)
            outputs.append(out.getvalue())
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[0], "a.test\nb.test\n")
        self.assertFalse(self.list_path.exists())
