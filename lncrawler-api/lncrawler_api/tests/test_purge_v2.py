"""Purge v2's decision table: one test per row, and the read-only proof.

The evaluator writes a report and changes nothing, so every test here can call it twice and
compare: what these pin is the *decision* (case, action, chosen sibling, the numbers the
owner's spot-check reads), never a deletion.

The registry is faked: 466 real crawlers plus 238 `disabled.yaml` rows take seconds to load and
none of them is what these rules are about (`test_source_registry` fakes it the same way). A
source whose name is absent from the fake registry has **no** crawler, which is the dead.
"""

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterable
from typing import Any
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core.fingerprint import hamming, to_signed
from lncrawler_api.models import (
    Chapter,
    ChapterFingerprint,
    Comment,
    ExternalSource,
    Novel,
    NovelFromSource,
    ReadingHistory,
)
from lncrawler_api.services.prune import purge_v2
from lncrawler_api.services.source_registry import RegistryEntry
from lncrawler_api.tests.helpers import bare_novel

MIN_SAMPLE = purge_v2.MIN_SAMPLE


def fp(salt: str, index: int) -> int:
    """A 64-bit fingerprint: the same ``(salt, index)`` is the same text, any other is unrelated.

    ``sha256`` rather than a counter: two consecutive integers differ in one or two bits, which
    ``near_duplicate`` would call the same text, so a counter-built fixture would test nothing.
    """
    return int.from_bytes(
        hashlib.sha256(f"{salt}:{index}".encode()).digest()[:8], "big"
    )


def registry(
    enabled: Iterable[str] = (), disabled: Iterable[str] = (), mtl: Iterable[str] = ()
) -> dict[str, RegistryEntry]:
    """A ``services.source_registry`` view: enabled, disabled (blocked) and MTL crawlers."""
    entries = {}
    for name in enabled:
        entries[name] = RegistryEntry(key=name, enabled=True)
    for name in disabled:
        entries[name] = RegistryEntry(key=name, enabled=False, disable_kind="blocked")
    for name in mtl:
        entries[name] = RegistryEntry(key=name, enabled=False, disable_kind="mtl")
    return entries


def texts(salt: str, count: int, missing: Iterable[int] = ()) -> list[int | None]:
    """``count`` fingerprints of one text under ``salt``; ``missing`` positions get none."""
    return [None if index in missing else fp(salt, index) for index in range(count)]


class PurgeTestCase(TestCase):
    """A temp library, and sources built chapter by chapter with fingerprints where wanted."""

    def setUp(self) -> None:
        self.library = tempfile.mkdtemp(prefix="lncrawl-purge-")
        self.addCleanup(shutil.rmtree, self.library, True)
        override = override_settings(LNCRAWL_OUTPUT_PATH=self.library)
        override.enable()
        self.addCleanup(override.disable)

    def add_source(
        self,
        novel: Novel,
        name: str,
        fingerprints: Iterable[int | None] | None = None,
        chapters: int | None = None,
        status: str = "alive",
        translation_type: str = "unknown",
        content: bool = True,
    ) -> NovelFromSource:
        """A source of ``novel`` on the site ``name``, with one chapter per fingerprint.

        ``chapters`` adds chapters without a fingerprint (short ones, or a source the
        fingerprint pass has not reached): they count for ``has_content`` and for nothing else.
        """
        fingerprints = list(fingerprints or ())
        total = chapters if chapters is not None else len(fingerprints)
        external = ExternalSource.objects.create(source_name=name, status=status)
        source = NovelFromSource.objects.create(
            novel=novel,
            external_source=external,
            title=f"{name} title",
            source_url=f"http://{name}/{novel.slug}",
            source_folder=name,
            translation_type=translation_type,
        )
        os.makedirs(os.path.join(self.library, novel.novel_path, name), exist_ok=True)
        rows = [
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=position,
                url=f"http://{name}/{novel.slug}/{position}",
                title=f"Chapter {position}",
                has_content=content,
            )
            for position in range(1, total + 1)
        ]
        for position, value in enumerate(fingerprints, start=1):
            if value is None:
                continue
            ChapterFingerprint.objects.create(
                chapter=rows[position - 1],
                fingerprint=to_signed(value),
                norm_length=500,
            )
        return source

    def comment(
        self, source: NovelFromSource, position: int, message: str = "a comment"
    ) -> Comment:
        return Comment.objects.create(
            chapter=source.chapters.get(chapter_id=position),
            author_name="reader",
            message=message,
        )

    def history(
        self,
        novel: Novel,
        source: NovelFromSource,
        position: int = 1,
        username: str | None = None,
    ) -> ReadingHistory:
        username = username or f"reader-{ReadingHistory.objects.count()}"
        user = get_user_model().objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="x",
        )
        return ReadingHistory.objects.create(
            user=user,
            novel=novel,
            source=source,
            current_chapter=source.chapters.get(chapter_id=position),
        )

    def decide(self, entries: dict[str, RegistryEntry]) -> Any:
        """The record of the only candidate, from a run against the faked registry."""
        report = purge_v2.evaluate(registry=entries)
        self.assertEqual(len(report["decisions"]), 1, report["decisions"])
        return report["decisions"][0]


class DefinitionTests(PurgeTestCase):
    def test_dead_is_no_enabled_crawler_or_a_dead_row(self) -> None:
        novel = bare_novel("n")
        unserved = self.add_source(novel, "gone.example")
        disabled_crawler = self.add_source(novel, "blocked.example")
        marked_dead = self.add_source(novel, "buried.example", status="dead")
        live = self.add_source(novel, "here.example")

        report = purge_v2.evaluate(
            registry=registry(
                enabled=["here.example", "buried.example"],
                disabled=["blocked.example"],
            )
        )

        cases = {
            record["source"]["id"]: record["case"] for record in report["decisions"]
        }
        self.assertEqual(
            cases,
            {
                unserved.id: "dead",
                disabled_crawler.id: "dead",
                marked_dead.id: "dead",
            },
        )
        self.assertNotIn(live.id, cases)

    def test_disabled_is_the_row_status_even_when_the_crawler_is_enabled(self) -> None:
        # sync_source_registry has not run since the crawler was enabled again, or a person
        # marked the row: the evaluator reads the status, not the registry, for the disabled case.
        novel = bare_novel("n")
        source = self.add_source(novel, "here.example", status="disabled")

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(record["source"]["id"], source.id)
        self.assertEqual(record["case"], "disabled")
        self.assertEqual(
            record["flags"], {"dead": False, "disabled": True, "mtl": False}
        )

    def test_a_live_sibling_is_neither_dead_disabled_nor_mtl(self) -> None:
        novel = bare_novel("n")
        candidate = self.add_source(novel, "gone.example", chapters=1)
        self.add_source(novel, "blocked.example", chapters=1)
        self.add_source(novel, "mtl.example", chapters=1, translation_type="mtl")
        live = self.add_source(novel, "here.example", chapters=1)

        report = purge_v2.evaluate(
            registry=registry(
                enabled=["here.example"],
                disabled=["blocked.example"],
                mtl=["mtl.example"],
            )
        )

        by_source = {record["source"]["id"]: record for record in report["decisions"]}
        self.assertNotIn(live.id, by_source)
        self.assertEqual(
            [entry["source_id"] for entry in by_source[candidate.id]["siblings"]],
            [live.id],
        )

    def test_fingerprint_fixture_values_are_not_near_duplicates(self) -> None:
        # The fixture's own guard: two different indices must be unrelated, or a "not covered"
        # test would pass for the wrong reason.
        values = [fp("x", index) for index in range(MIN_SAMPLE * 4)]
        worst = min(
            hamming(a, b) for i, a in enumerate(values) for b in values[i + 1 :]
        )
        self.assertGreater(worst, 8)


class CaseTableTests(PurgeTestCase):
    def test_dead_and_covered_by_a_live_sibling_is_deleted(self) -> None:
        novel = bare_novel("n")
        dead = self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        live = self.add_source(novel, "here.example", fingerprints=texts("t", 20))

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(record["source"]["id"], dead.id)
        self.assertEqual(record["case"], "dead")
        self.assertEqual(record["action"], "delete")
        self.assertEqual(record["reason"], "covered")
        self.assertEqual(record["sibling"]["source_id"], live.id)
        self.assertEqual(record["chosen_by"], "only_sibling")
        self.assertEqual(
            record["coverage"], {"compared": 20, "matched": 20, "ratio": 1.0}
        )
        self.assertEqual(record["novel"]["slug"], "n")

    def test_the_record_carries_every_field_the_spot_check_reads(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        self.add_source(novel, "here.example", fingerprints=texts("t", 20))

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(
            sorted(record),
            sorted(
                [
                    "novel",
                    "source",
                    "case",
                    "flags",
                    "mtl_from",
                    "action",
                    "reason",
                    "detail",
                    "sibling",
                    "chosen_by",
                    "coverage",
                    "sample",
                    "siblings",
                    "novel_deleted",
                    "comments_lost",
                    "reading_history",
                ]
            ),
        )

    def test_disabled_and_covered_is_deleted(self) -> None:
        novel = bare_novel("n")
        disabled = self.add_source(
            novel,
            "blocked.example",
            fingerprints=texts("t", 20),
            status="disabled",
        )
        self.add_source(novel, "here.example", fingerprints=texts("t", 20))

        record = self.decide(registry(enabled=["here.example", "blocked.example"]))

        self.assertEqual(record["source"]["id"], disabled.id)
        self.assertEqual(record["case"], "disabled")
        self.assertEqual(record["action"], "delete")

    def test_dead_but_uncovered_is_nothing_and_the_coverage_is_in_the_record(
        self,
    ) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("x", 20))
        self.add_source(novel, "here.example", fingerprints=texts("y", 20))

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(record["action"], "nothing")
        self.assertEqual(record["reason"], "not_covered")
        self.assertEqual(
            record["coverage"], {"compared": 20, "matched": 0, "ratio": 0.0}
        )
        self.assertIn("0 of 20", record["detail"])
        self.assertEqual(record["comments_lost"]["count"], 0)
        self.assertEqual(record["reading_history"]["count"], 0)

    def test_dead_with_no_live_sibling_is_nothing(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))

        record = self.decide(registry())

        self.assertEqual(record["action"], "nothing")
        self.assertEqual(record["reason"], "no_live_sibling")
        self.assertEqual(record["siblings"], [])

    def test_below_the_minimum_sample_is_nothing(self) -> None:
        # 9 fingerprinted chapters: under the floor of 10, however well they would cover.
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", MIN_SAMPLE - 1))
        self.add_source(novel, "here.example", fingerprints=texts("t", MIN_SAMPLE - 1))

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(record["action"], "nothing")
        self.assertEqual(record["reason"], "not_enough_fingerprints")
        self.assertEqual(
            record["sample"],
            {
                "chapters_with_content": MIN_SAMPLE - 1,
                "fingerprinted": MIN_SAMPLE - 1,
                "enough": False,
            },
        )
        self.assertIsNone(record["coverage"])

    def test_the_eighty_percent_share_decides_the_sample(self) -> None:
        # 20 chapters with content: 15 fingerprinted is 75 %, below the floor; 16 is 80 %.
        for fingerprinted, expected in ((15, "nothing"), (16, "delete")):
            with self.subTest(fingerprinted=fingerprinted):
                novel = bare_novel(f"n{fingerprinted}")
                gone, here = (
                    f"gone{fingerprinted}.example",
                    f"here{fingerprinted}.example",
                )
                self.add_source(
                    novel,
                    gone,
                    fingerprints=texts("t", 20, missing=range(fingerprinted, 20)),
                    chapters=20,
                )
                self.add_source(novel, here, fingerprints=texts("t", 20), chapters=20)

                report = purge_v2.evaluate(registry=registry(enabled=[here]))

                record = next(
                    record
                    for record in report["decisions"]
                    if record["source"]["source_name"] == gone
                )
                self.assertEqual(record["action"], expected)
                self.assertEqual(
                    record["sample"],
                    {
                        "chapters_with_content": 20,
                        "fingerprinted": fingerprinted,
                        "enough": fingerprinted >= 16,
                    },
                )

    def test_a_sibling_with_no_fingerprint_at_all_is_nothing(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        # Enough chapters, not one of them fingerprinted: coverage cannot be measured.
        self.add_source(novel, "here.example", chapters=20)

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(record["action"], "nothing")
        self.assertEqual(record["reason"], "sibling_has_no_fingerprints")
        self.assertEqual(record["siblings"][0]["fingerprinted"], 0)
        self.assertIsNone(record["siblings"][0]["coverage"])
        self.assertIn("no live sibling has a single fingerprint", record["detail"])

    def test_the_phases_are_not_its_business(self) -> None:
        # the last row: an empty source, a novel with no source left and an unregistered
        # folder belong to prune phases 2, 1 and 0, which this evaluator never touches.
        novel = bare_novel("empty")
        self.add_source(novel, "here.example", chapters=0)
        os.makedirs(os.path.join(self.library, "stray-folder"), exist_ok=True)

        report = purge_v2.evaluate(registry=registry(enabled=["here.example"]))

        self.assertEqual(report["decisions"], [])
        self.assertEqual(report["summary"]["candidate_sources"], 0)
        self.assertEqual(os.listdir(os.path.join(self.library, "stray-folder")), [])


class TiebreakTests(PurgeTestCase):
    def test_the_highest_coverage_wins(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        # 19 of 20: at the threshold, but the other sibling has all 20.
        self.add_source(
            novel,
            "near.example",
            fingerprints=texts("t", 19) + [fp("elsewhere", 0)],
        )
        full = self.add_source(novel, "full.example", fingerprints=texts("t", 20))

        record = self.decide(registry(enabled=["near.example", "full.example"]))

        self.assertEqual(record["sibling"]["source_id"], full.id)
        self.assertEqual(record["chosen_by"], "coverage")
        self.assertEqual(
            {entry["source_name"]: entry["coverage"] for entry in record["siblings"]},
            {"near.example": 0.95, "full.example": 1.0},
        )

    def test_equal_coverage_falls_to_the_lowest_pk(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        first = self.add_source(novel, "first.example", fingerprints=texts("t", 20))
        second = self.add_source(novel, "second.example", fingerprints=texts("t", 20))

        record = self.decide(registry(enabled=["first.example", "second.example"]))

        self.assertLess(first.id, second.id)
        self.assertEqual(record["sibling"]["source_id"], first.id)
        self.assertEqual(record["chosen_by"], "pk")

    def test_the_second_key_is_the_chapters_compared(self) -> None:
        # The tiebreaks as a pure rule. The denominator is x's, so it is the same for every
        # sibling of one novel and only the pk can decide in practice (asserted above); the
        # order itself is pinned here, where two candidates with different denominators exist.
        entries = [
            {
                "source_id": 3,
                "source_name": "c",
                "title": "",
                "content": 0,
                "fingerprinted": 5,
                "compared": 5,
                "matched": 5,
                "coverage": 1.0,
            },
            {
                "source_id": 2,
                "source_name": "b",
                "title": "",
                "content": 0,
                "fingerprinted": 40,
                "compared": 40,
                "matched": 40,
                "coverage": 1.0,
            },
            {
                "source_id": 1,
                "source_name": "a",
                "title": "",
                "content": 0,
                "fingerprinted": 0,
                "compared": 20,
                "matched": 0,
                "coverage": 0.0,
            },
        ]

        winner = purge_v2._pick_sibling(entries)
        assert winner is not None

        self.assertEqual(winner["source_id"], 2)
        self.assertEqual(purge_v2._chosen_by(winner, entries), "chapters_compared")


class MTLTests(PurgeTestCase):
    def test_the_translation_type_label_deletes_and_loses_every_comment(self) -> None:
        novel = bare_novel("n")
        mtl = self.add_source(novel, "mtl.example", chapters=5, translation_type="mtl")
        self.add_source(novel, "small.example", chapters=4)
        big = self.add_source(novel, "big.example", chapters=30)
        self.comment(mtl, 1)
        self.comment(mtl, 2)
        self.history(novel, mtl)

        record = self.decide(registry(enabled=["small.example", "big.example"]))

        self.assertEqual(record["case"], "mtl")
        self.assertEqual(record["mtl_from"], "translation_type")
        self.assertEqual(record["action"], "delete")
        self.assertEqual(record["reason"], "mtl")
        self.assertEqual(record["sibling"]["source_id"], big.id)
        self.assertEqual(record["chosen_by"], "chapters")
        self.assertEqual(record["comments_lost"]["count"], 2)
        self.assertEqual(record["comments_lost"]["positions"], [1, 2])
        self.assertEqual(record["reading_history"]["count"], 1)

    def test_the_crawler_label_is_mtl_too(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "mtl.example", chapters=5)
        live = self.add_source(novel, "here.example", chapters=5)

        record = self.decide(registry(enabled=["here.example"], mtl=["mtl.example"]))

        self.assertEqual(record["case"], "mtl")
        self.assertEqual(record["mtl_from"], "disable_kind")
        self.assertEqual(record["action"], "delete")
        self.assertEqual(record["sibling"]["source_id"], live.id)

    def test_mtl_with_no_live_sibling_takes_the_novel_with_it(self) -> None:
        novel = bare_novel("n")
        mtl = self.add_source(novel, "mtl.example", chapters=5, translation_type="mtl")
        # An MTL sibling is not a live sibling either.
        self.add_source(novel, "also-mtl.example", chapters=5, translation_type="mtl")

        report = purge_v2.evaluate(registry={})

        record = next(r for r in report["decisions"] if r["source"]["id"] == mtl.id)
        self.assertEqual(record["action"], "delete")
        self.assertEqual(record["reason"], "mtl_last_source")
        self.assertTrue(record["novel_deleted"])
        self.assertIsNone(record["sibling"])
        self.assertEqual([entry["source_id"] for entry in record["siblings"]], [])


class UserDataTests(PurgeTestCase):
    def test_comments_lost_are_the_ones_no_fingerprint_match_can_move(self) -> None:
        novel = bare_novel("n")
        # 18 fingerprinted chapters (90 % of 20, above the 80 % floor) plus two short ones.
        dead = self.add_source(
            novel,
            "gone.example",
            fingerprints=texts("t", 18) + [None, None],
            chapters=20,
        )
        self.add_source(novel, "here.example", fingerprints=texts("t", 18), chapters=20)
        self.comment(dead, 1)  # fingerprinted and matched: moves
        self.comment(dead, 19)  # no fingerprint: lost
        self.comment(dead, 20)  # no fingerprint: lost
        self.comment(dead, 20)  # same chapter, one more comment: still two chapters

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(record["action"], "delete")
        self.assertEqual(record["comments_lost"]["count"], 3)
        self.assertEqual(
            record["comments_lost"]["chapter_ids"],
            [
                dead.chapters.get(chapter_id=19).pk,
                dead.chapters.get(chapter_id=20).pk,
            ],
        )
        self.assertEqual(record["comments_lost"]["positions"], [19, 20])

    def test_reading_history_entries_are_counted_and_sorted(self) -> None:
        novel = bare_novel("n")
        dead = self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        self.add_source(novel, "here.example", fingerprints=texts("t", 20))
        first = self.history(novel, dead, position=3, username="a")
        second = self.history(novel, dead, position=4, username="b")

        record = self.decide(registry(enabled=["here.example"]))

        self.assertEqual(record["reading_history"]["count"], 2)
        self.assertEqual(
            record["reading_history"]["ids"],
            sorted([str(first.pk), str(second.pk)]),
        )


class CoverageRuleTests(PurgeTestCase):
    def test_the_length_window_changes_no_answer(self) -> None:
        # `_matched_chapters` narrows each x chapter to a window of y sorted by length, so a
        # novel with a few thousand chapters is not compared pair by pair. This pins the
        # shortcut against the plain rule: same answer, boundary lengths included.
        values = [(index, fp("w", index)) for index in range(12)]
        lengths = [400, 500, 500, 500, 625, 626, 300, 500, 100, 500, 500, 700]
        y = [
            (1000 + index, value, lengths[index])
            for index, (_, value) in enumerate(values)
        ]
        x = [
            (2000 + index, value, lengths[index])
            for index, (_, value) in enumerate(values)
        ]
        # A duplicate text in y at another length, so the 1:1 rule has something to refuse.
        y.append((3000, values[1][1], 501))

        self.assertEqual(
            purge_v2._matched_chapters(x, y),
            _naive_matches(x, y),
        )
        # Every x chapter but one pairs with its twin: the one that fails is the text that y
        # holds twice (the 1:1 rule refusing it), not a length the window cut off.
        self.assertEqual(len(purge_v2._matched_chapters(x, y)), len(x) - 1)

    def test_a_pair_outside_the_length_rule_does_not_match(self) -> None:
        x = [(1, fp("same", 0), 500)]
        y = [(2, fp("same", 0), 700)]  # |700 - 500| > 0.20 · 700

        self.assertEqual(purge_v2._matched_chapters(x, y), [])


def _naive_matches(
    x_values: list[tuple[int, int, int]], y_values: list[tuple[int, int, int]]
) -> list[int]:
    """The 1:1 rule written the obvious way, to check the windowed one against."""
    from lncrawl.core.fingerprint import near_duplicate

    reverse = [0] * len(y_values)
    candidates = []
    for _, value, length in x_values:
        found = [
            j
            for j, (_, other_value, other_length) in enumerate(y_values)
            if near_duplicate(value, length, other_value, other_length)
        ]
        candidates.append(found)
        for j in found:
            reverse[j] += 1
    return [
        x_values[i][0]
        for i, found in enumerate(candidates)
        if len(found) == 1 and reverse[found[0]] == 1
    ]


class ReportTests(PurgeTestCase):
    def test_two_runs_produce_the_same_bytes(self) -> None:
        novel = bare_novel("n")
        dead = self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        self.add_source(novel, "here.example", fingerprints=texts("t", 20))
        self.comment(dead, 1)
        self.history(novel, dead)

        first = purge_v2.write_decisions(
            purge_v2.evaluate(registry=registry(enabled=["here.example"])),
        )
        with open(first, "rb") as handle:
            before = handle.read()
        report = purge_v2.evaluate(registry=registry(enabled=["here.example"]))
        purge_v2.write_decisions(report)
        with open(first, "rb") as handle:
            after = handle.read()

        self.assertEqual(before, after)
        self.assertEqual(json.loads(after)["summary"]["decisions"]["delete"], 1)

    def test_the_report_lives_in_the_trash_root(self) -> None:
        bare_novel("n")

        path = purge_v2.decision_path()
        purge_v2.write_decisions(purge_v2.evaluate(registry={}))

        self.assertEqual(
            path,
            os.path.join(self.library, ".prune_trash", "purge_decisions.json"),
        )
        self.assertTrue(os.path.exists(path))

    def test_an_unreadable_registry_decides_nothing(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))

        with patch.object(purge_v2, "load_registry", return_value=None):
            report = purge_v2.evaluate()

        self.assertEqual(report["status"], "skipped")
        self.assertEqual(report["decisions"], [])
        self.assertIn("registry", report["reason"])

    def test_fingerprints_are_read_for_the_candidate_novels_only(self) -> None:
        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        self.add_source(novel, "here.example", fingerprints=texts("t", 20))
        # A novel with no purge candidate: its fingerprints must not be read.
        unrelated = bare_novel("other")
        self.add_source(unrelated, "fine.example", fingerprints=texts("t", 30))

        report = purge_v2.evaluate(
            registry=registry(
                enabled=["here.example", "fine.example"],
            )
        )

        self.assertEqual(report["summary"]["fingerprints_read"], 40)
        self.assertGreater(ChapterFingerprint.objects.count(), 40)

    def test_it_deletes_nothing(self) -> None:
        novel = bare_novel("n")
        dead = self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        live = self.add_source(novel, "here.example", fingerprints=texts("t", 20))
        mtl = self.add_source(novel, "mtl.example", chapters=3, translation_type="mtl")
        self.comment(dead, 1)
        self.history(novel, dead, username="reader")
        before = {
            "sources": sorted(NovelFromSource.objects.values_list("id", flat=True)),
            "chapters": Chapter.objects.count(),
            "fingerprints": ChapterFingerprint.objects.count(),
            "comments": list(Comment.objects.values_list("id", "chapter_id")),
            "history": list(ReadingHistory.objects.values_list("id", "source_id")),
            "statuses": list(
                ExternalSource.objects.values_list("id", "status").order_by("id")
            ),
            "folders": sorted(os.listdir(os.path.join(self.library, novel.novel_path))),
        }

        report = purge_v2.evaluate(
            registry=registry(
                enabled=["here.example"],
                mtl=["mtl.example"],
            )
        )
        purge_v2.write_decisions(report)

        self.assertEqual(report["summary"]["decisions"]["delete"], 2)  # dead + mtl
        self.assertEqual(
            sorted(NovelFromSource.objects.values_list("id", flat=True)),
            before["sources"],
        )
        self.assertEqual(Chapter.objects.count(), before["chapters"])
        self.assertEqual(ChapterFingerprint.objects.count(), before["fingerprints"])
        self.assertEqual(
            list(Comment.objects.values_list("id", "chapter_id")), before["comments"]
        )
        self.assertEqual(
            list(ReadingHistory.objects.values_list("id", "source_id")),
            before["history"],
        )
        self.assertEqual(
            list(ExternalSource.objects.values_list("id", "status").order_by("id")),
            before["statuses"],
        )
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.library, novel.novel_path))),
            before["folders"],
        )
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.library, ".prune_trash"))),
            ["purge_decisions.json"],
        )
        self.assertEqual(dead.chapters.count(), 20)
        self.assertEqual(mtl.chapters.count(), 3)
        self.assertEqual(live.external_source.status, "alive")


class CommandTests(PurgeTestCase):
    def test_the_command_writes_the_table_and_says_it_deletes_nothing(self) -> None:
        from io import StringIO

        novel = bare_novel("n")
        self.add_source(novel, "gone.example", fingerprints=texts("t", 20))
        self.add_source(novel, "here.example", fingerprints=texts("t", 20))

        stdout = StringIO()
        with patch.object(
            purge_v2,
            "load_registry",
            return_value=registry(enabled=["here.example"]),
        ):
            call_command("purge_library", stdout=stdout)

        output = stdout.getvalue()
        self.assertIn("report only", output)
        self.assertIn("delete: 1 (dead 1", output)
        self.assertIn(f"table: {purge_v2.decision_path()}", output)
        with open(purge_v2.decision_path(), encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertEqual(report["decisions"][0]["reason"], "covered")
