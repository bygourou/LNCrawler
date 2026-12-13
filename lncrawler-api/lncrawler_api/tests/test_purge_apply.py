"""Purge v2's apply step: real rows, real folders, no mocks for the mapping.

The fixture is the evaluator's (a temp library, sources built chapter by chapter with fingerprints where
wanted, a faked registry), imported as a module so this file's collection does not run those
tests a second time. What these tests pin is what the *apply* does: which chapter of y receives a
comment or a reading position, what is lost, and what a re-run, a busy novel or a crash leaves
behind.

Every test runs the real command against the test database. The one thing faked is the crawler
registry, for the reason 3.2 gives: loading 450 crawlers takes seconds and grades nothing here.
"""

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from io import StringIO
from typing import Any, cast
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.color import no_style

from lncrawler_api.management.commands.purge_library import Command as PurgeCommand
from lncrawler_api.models import (
    Chapter,
    Comment,
    Job,
    Novel,
    NovelFromSource,
    ReadingHistory,
    SourceVote,
    Volume,
)
from lncrawler_api.services.folder_guard import locked_move
from lncrawler_api.services.prune import deletion, purge_apply, purge_v2
from lncrawler_api.services.prune.common import PruneCommand
from lncrawler_api.tests import test_purge_v2
from lncrawler_api.tests.helpers import bare_novel

fp = test_purge_v2.fp
registry = test_purge_v2.registry
texts = test_purge_v2.texts


def chapter_of(row: Chapter | None) -> Chapter:
    """The chapter a comment or history row points at; every fixture here sets one."""
    if row is None:
        raise AssertionError("fixture row without a chapter")
    return row


def read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class ApplyTestCase(test_purge_v2.PurgeTestCase):
    """The evaluator's fixture, plus what only the apply step needs (numbers, votes, jobs)."""

    def apply(self, entries: Any, **options: Any) -> dict[str, Any]:
        """Run the real command with --apply and return the applied report it wrote."""
        stdout = StringIO()
        with patch.object(purge_v2, "load_registry", return_value=entries):
            call_command("purge_library", apply=True, sleep=0, stdout=stdout, **options)
        self.stdout = stdout.getvalue()
        applied: dict[str, Any] = json.loads(read(purge_apply.applied_path()))
        return applied

    def outcome(
        self, applied: dict[str, Any], source: NovelFromSource
    ) -> dict[str, Any]:
        """The applied record of one source."""
        found = [r for r in applied["outcomes"] if r["source"]["id"] == source.id]
        self.assertEqual(len(found), 1, applied["outcomes"])
        record: dict[str, Any] = found[0]
        return record

    def snapshot(self) -> dict[str, Any]:
        """Everything a run must not change when it deletes nothing."""
        return {
            "sources": sorted(NovelFromSource.objects.values_list("id", flat=True)),
            "chapters": Chapter.objects.count(),
            "comments": sorted(
                Comment.objects.values_list("id", "chapter_id"), key=str
            ),
            "history": sorted(
                ReadingHistory.objects.values_list("id", "source_id"), key=str
            ),
            "votes": sorted(SourceVote.objects.values_list("id", "source_id"), key=str),
            "novels": sorted(Novel.objects.values_list("id", flat=True)),
        }


class DeleteCoveredSourceTests(ApplyTestCase):
    """First row: the source goes, its user data moves, its folder goes to the trash."""

    def setUp(self) -> None:
        super().setUp()
        self.novel = bare_novel("n")
        # 18 fingerprinted chapters, two short unfingerprinted ones (notices): 90 % of the 20
        # with content are fingerprinted, above the 80 % floor, and all 18 match y.
        self.dead = self.add_source(
            self.novel,
            "gone.example",
            fingerprints=texts("t", 18) + [None, None],
            chapters=20,
        )
        self.live = self.add_source(
            self.novel,
            "here.example",
            fingerprints=texts("t", 18) + [None, None],
            chapters=20,
        )
        self.moved = self.comment(self.dead, 5, "moves through the fingerprint")
        self.lost = [self.comment(self.dead, 19), self.comment(self.dead, 20)]
        self.reader = self.history(self.novel, self.dead, position=7)

    def test_the_source_is_deleted_and_its_folder_moved_to_the_trash(self) -> None:
        applied = self.apply(registry(enabled=["here.example"]))

        record = self.outcome(applied, self.dead)
        self.assertEqual(record["outcome"], "deleted")
        self.assertIsNone(record["note"])
        self.assertFalse(NovelFromSource.objects.filter(pk=self.dead.pk).exists())
        self.assertEqual(
            Chapter.objects.filter(novel_from_source_id=self.dead.pk).count(), 0
        )
        self.assertTrue(Novel.objects.filter(pk=self.novel.pk).exists())
        self.assertFalse(
            os.path.isdir(
                os.path.join(self.library, self.novel.novel_path, "gone.example")
            )
        )
        self.assertTrue(
            os.path.isdir(
                os.path.join(
                    self.library, ".prune_trash", self.novel.novel_path, "gone.example"
                )
            )
        )
        self.assertTrue(
            os.path.isdir(
                os.path.join(self.library, self.novel.novel_path, "here.example")
            )
        )
        self.assertEqual(applied["summary"]["deleted"], 1)

    def test_the_comments_move_through_step_one_only(self) -> None:
        self.apply(registry(enabled=["here.example"]))

        self.moved.refresh_from_db()
        self.assertEqual(
            chapter_of(self.moved.chapter).novel_from_source_id, self.live.pk
        )
        self.assertEqual(chapter_of(self.moved.chapter).chapter_id, 5)
        for comment in self.lost:
            self.assertFalse(Comment.objects.filter(pk=comment.pk).exists())
        self.assertEqual(Comment.objects.count(), 1)
        # The novel's denormalized count follows the rows, as it did through porting.py.
        self.novel.refresh_from_db()
        self.assertEqual(self.novel.comment_count, 1)

    def test_the_reading_history_moves_through_step_one(self) -> None:
        self.apply(registry(enabled=["here.example"]))

        self.reader.refresh_from_db()
        self.assertEqual(self.reader.source_id, self.live.pk)
        self.assertEqual(
            chapter_of(self.reader.current_chapter).novel_from_source_id, self.live.pk
        )
        self.assertEqual(chapter_of(self.reader.current_chapter).chapter_id, 7)

    def test_the_target_stats_are_recomputed(self) -> None:
        # Corrupted on purpose: only a real refresh_chapter_stats writes them back.
        NovelFromSource.objects.filter(pk=self.live.pk).update(
            chapters_count=0,
            available_chapters_count=0,
            first_available_chapter_id=None,
            latest_available_chapter_id=None,
        )

        self.apply(registry(enabled=["here.example"]))

        self.live.refresh_from_db()
        self.assertEqual(self.live.chapters_count, 20)
        self.assertEqual(self.live.available_chapters_count, 20)
        self.assertEqual(
            self.live.first_available_chapter_id,
            self.live.chapters.get(chapter_id=1).pk,
        )
        self.assertEqual(
            self.live.latest_available_chapter_id,
            self.live.chapters.get(chapter_id=20).pk,
        )

    def test_the_applied_report_says_what_moved_and_what_was_lost(self) -> None:
        applied = self.apply(registry(enabled=["here.example"]))

        record = self.outcome(applied, self.dead)
        self.assertEqual(record["reason"], "covered")
        self.assertEqual(record["moved"]["comments_moved"], 1)
        self.assertEqual(record["moved"]["comments_lost"], 2)
        self.assertEqual(record["moved"]["reading_history_moved"], 1)
        self.assertEqual(record["decided_comments_lost"], 2)
        self.assertEqual(record["comments_lost"], 2)
        self.assertEqual(record["mapping"]["fingerprint_matches"], 18)
        self.assertEqual(record["mapping"]["offset"], 0)
        # Steps 2-3 place the two unfingerprinted chapters by position: their comments are still
        # lost (step 1 is the only step comments use), their reading positions are not.
        self.assertEqual(record["mapping"]["chapters_unmapped"], 0)
        self.assertEqual(record["mapping"]["chapters_mapped"], 20)
        self.assertEqual(applied["decided"], {"delete": 1, "nothing": 0})
        self.assertEqual(applied["summary"]["comments_moved"], 1)
        self.assertEqual(applied["summary"]["comments_lost"], 2)
        self.assertEqual(applied["summary"]["reading_history_moved"], 1)

    def test_the_decisions_file_keeps_its_bytes(self) -> None:
        # The apply writes a second file: the table keeps the evaluator's bytes and claims.
        with patch.object(
            purge_v2,
            "load_registry",
            return_value=registry(enabled=["here.example"]),
        ):
            purge_v2.write_decisions(purge_v2.evaluate())
        with open(purge_v2.decision_path(), "rb") as decisions:
            before = decisions.read()

        self.apply(registry(enabled=["here.example"]))

        with open(purge_v2.decision_path(), "rb") as decisions:
            after = decisions.read()
        self.assertEqual(after, before)
        self.assertTrue(os.path.exists(purge_apply.applied_path()))
        self.assertEqual(
            json.loads(read(purge_v2.decision_path()))["decisions"][0]["action"],
            "delete",
        )


class OffsetRuleTests(ApplyTestCase):
    """Position plus the most common offset over the fingerprint matches."""

    def test_a_prepended_intro_shifts_the_history_by_one(self) -> None:
        novel = bare_novel("n")
        # x prepends an intro (position 1, no fingerprint) and has a short unfingerprinted
        # chapter at position 3, so the rest sits one position above y's chapters.
        dead = self.add_source(
            novel,
            "gone.example",
            fingerprints=[None, fp("t", 0), None] + [fp("t", i) for i in range(2, 40)],
            chapters=41,
        )
        live = self.add_source(
            novel, "here.example", fingerprints=texts("t", 40), chapters=40
        )
        shifted = self.history(novel, dead, position=3)  # step 3: 3 + (-1) = 2
        intro = self.history(novel, dead, position=1)  # maps onto nothing
        fingerprinted = self.history(novel, dead, position=10)  # step 1

        applied = self.apply(registry(enabled=["here.example"]))

        record = self.outcome(applied, dead)
        self.assertEqual(record["outcome"], "deleted")
        self.assertEqual(record["mapping"]["offset"], -1)
        self.assertEqual(record["mapping"]["offset_matches"], 39)
        shifted.refresh_from_db()
        self.assertEqual(shifted.source_id, live.pk)
        self.assertEqual(chapter_of(shifted.current_chapter).chapter_id, 2)
        fingerprinted.refresh_from_db()
        self.assertEqual(chapter_of(fingerprinted.current_chapter).chapter_id, 9)
        # The intro maps onto no chapter: the row still moves (the reader did read the novel)
        # but loses its position, and the report counts it.
        intro.refresh_from_db()
        self.assertEqual(intro.source_id, live.pk)
        self.assertIsNone(intro.current_chapter_id)
        self.assertEqual(record["moved"]["reading_history_without_chapter"], 1)
        self.assertEqual(record["moved"]["reading_history_moved"], 3)

    def test_an_offset_that_does_not_cover_half_the_matches_is_zero(self) -> None:
        novel = bare_novel("n")
        # Ten texts match one position higher, ten match in place: no offset wins, so the rule says 0.
        dead = self.add_source(
            novel,
            "gone.example",
            fingerprints=[fp("t", i) for i in range(10)]
            + [None]
            + [fp("t", i) for i in range(10, 20)],
            chapters=21,
        )
        live = self.add_source(
            novel,
            "here.example",
            fingerprints=[fp("elsewhere", 0)]
            + [fp("t", i) for i in range(10)]
            + [fp("t", i) for i in range(10, 20)],
            chapters=21,
        )
        unmapped = self.history(novel, dead, position=11)

        mapping = purge_apply.chapter_mapping(dead, live)

        self.assertEqual(mapping.matched, 20)
        self.assertEqual(mapping.offset, 0)
        self.assertEqual(
            mapping.by_chapter[dead.chapters.get(chapter_id=11).pk],
            live.chapters.get(chapter_id=11).pk,
        )
        self.apply(registry(enabled=["here.example"]))
        unmapped.refresh_from_db()
        self.assertEqual(chapter_of(unmapped.current_chapter).chapter_id, 11)


class NumberStepTests(ApplyTestCase):
    """The chapter of y with the same (Volume.number, number)."""

    def setUp(self) -> None:
        super().setUp()
        self.novel = bare_novel("n")
        # 19 matching fingerprinted chapters (95 % of the 20 with content) plus one chapter the
        # fingerprint cannot place: that one is what step 2 is for.
        self.dead = self.add_source(
            self.novel,
            "gone.example",
            fingerprints=texts("t", 19) + [None],
            chapters=20,
        )
        self.live = self.add_source(
            self.novel,
            "here.example",
            fingerprints=texts("t", 19) + [None, None],
            chapters=21,
        )
        for source in (self.dead, self.live):
            Volume.objects.create(
                novel_from_source=source,
                volume_id=1,
                title="Volume 1",
                number=Decimal("1.00"),
            )
        # y's chapter 20 is a notice; the chapter numbered 20 sits at position 21 instead, so
        # step 3 (offset 0) would put a reader one chapter early.
        for chapter in (
            self.dead.chapters.get(chapter_id=20),
            self.live.chapters.get(chapter_id=21),
        ):
            Chapter.objects.filter(pk=chapter.pk).update(number=Decimal(20), volume=1)
        self.reader = self.history(self.novel, self.dead, position=20)

    def test_the_number_step_wins_over_the_position(self) -> None:
        applied = self.apply(registry(enabled=["here.example"]))

        record = self.outcome(applied, self.dead)
        self.assertEqual(record["outcome"], "deleted")
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.source_id, self.live.pk)
        self.assertEqual(chapter_of(self.reader.current_chapter).chapter_id, 21)
        self.assertEqual(
            chapter_of(self.reader.current_chapter).number, Decimal("20.00")
        )

    def test_a_chapter_without_both_numbers_falls_through_to_the_position(self) -> None:
        # The volume number is half of the pair: unset it and step 2 cannot fire.
        Volume.objects.filter(novel_from_source=self.live).update(number=None)

        mapping = purge_apply.chapter_mapping(self.dead, self.live)

        self.assertEqual(
            mapping.by_chapter[self.dead.chapters.get(chapter_id=20).pk],
            self.live.chapters.get(chapter_id=20).pk,
        )


class MTLTests(ApplyTestCase):
    """The MTL row: comments are lost, reading history moves by steps 2-3."""

    def setUp(self) -> None:
        super().setUp()
        self.novel = bare_novel("n")
        self.mtl = self.add_source(
            self.novel,
            "mtl.example",
            fingerprints=texts("t", 5),
            chapters=5,
            translation_type="mtl",
        )
        self.live = self.add_source(self.novel, "here.example", chapters=8)
        self.comments = [self.comment(self.mtl, 1), self.comment(self.mtl, 4)]
        self.reader = self.history(self.novel, self.mtl, position=3)

    def test_every_comment_is_lost_and_the_history_lands_by_position(self) -> None:
        applied = self.apply(registry(enabled=["here.example"]))

        record = self.outcome(applied, self.mtl)
        self.assertEqual(record["case"], "mtl")
        self.assertEqual(record["outcome"], "deleted")
        self.assertFalse(Comment.objects.exists())
        self.assertEqual(record["moved"]["comments_lost"], 2)
        self.assertEqual(record["mapping"]["fingerprint_matches"], 0)
        self.assertEqual(record["mapping"]["offset"], 0)
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.source_id, self.live.pk)
        self.assertEqual(chapter_of(self.reader.current_chapter).chapter_id, 3)

    def test_the_last_source_takes_the_novel(self) -> None:
        self.live.delete()

        applied = self.apply(registry(mtl=["mtl.example"]))

        record = self.outcome(applied, self.mtl)
        self.assertTrue(record["novel_deleted"])
        self.assertFalse(Novel.objects.filter(pk=self.novel.pk).exists())
        self.assertFalse(
            NovelFromSource.objects.filter(novel_id=self.novel.pk).exists()
        )
        self.assertTrue(
            os.path.isdir(
                os.path.join(self.library, ".prune_trash", self.novel.novel_path)
            )
        )
        self.assertFalse(
            os.path.isdir(os.path.join(self.library, self.novel.novel_path))
        )
        self.assertEqual(applied["summary"]["novels_deleted"], 1)


class MTLStaleLastSourceTests(ApplyTestCase):
    """The MTL row meets a novel that still has a (dead) source the evaluator did not count.

    ``_mtl_decision`` only sees live siblings, so an MTL source whose only sibling is dead is
    decided ``mtl_last_source`` with ``novel_deleted=True`` — yet deleting it leaves the novel
    (and the dead source) standing. The cascaded reading history and votes must not vanish
    silently: the apply step re-reads the real source count and moves the user data onto the
    lowest-pk remaining source instead.
    """

    def test_an_mtl_source_with_a_dead_sibling_moves_its_history_and_votes_onto_it(
        self,
    ) -> None:
        novel = bare_novel("n")
        mtl = self.add_source(
            novel,
            "mtl.example",
            fingerprints=texts("t", 5),
            chapters=5,
            translation_type="mtl",
        )
        dead = self.add_source(novel, "dead.example", chapters=8)
        self.comment(mtl, 2)
        reader = self.history(novel, mtl, position=3)
        SourceVote.objects.create(source=mtl, ip_address="1.1.1.1", vote_type="up")

        # The setup, pinned: no live sibling, so the evaluator calls this the last source.
        report = purge_v2.evaluate(registry=registry())
        by_source = {record["source"]["id"]: record for record in report["decisions"]}
        self.assertEqual(by_source[mtl.id]["reason"], "mtl_last_source")
        self.assertTrue(by_source[mtl.id]["novel_deleted"])
        self.assertEqual(by_source[dead.id]["action"], "nothing")

        applied = self.apply(registry())

        record = self.outcome(applied, mtl)
        self.assertEqual(record["outcome"], "deleted")
        self.assertFalse(record["novel_deleted"])
        self.assertFalse(NovelFromSource.objects.filter(pk=mtl.pk).exists())
        self.assertTrue(NovelFromSource.objects.filter(pk=dead.pk).exists())
        self.assertTrue(Novel.objects.filter(pk=novel.pk).exists())
        # Comments stay lost (different translation), history and the vote move onto B.
        self.assertFalse(Comment.objects.exists())
        reader.refresh_from_db()
        self.assertEqual(reader.source_id, dead.pk)
        self.assertEqual(chapter_of(reader.current_chapter).chapter_id, 3)
        self.assertEqual(
            list(SourceVote.objects.values_list("source_id", "ip_address")),
            [(dead.pk, "1.1.1.1")],
        )
        self.assertEqual(record["moved"]["reading_history_moved"], 1)
        self.assertEqual(record["moved"]["votes_moved"], 1)
        self.assertEqual(record["moved"]["comments_lost"], 1)
        self.assertEqual(record["mapping"]["fingerprint_matches"], 0)
        self.assertEqual(record["reading_history_lost"], 0)
        self.assertEqual(applied["summary"]["reading_history_moved"], 1)
        self.assertEqual(applied["summary"]["reading_history_lost"], 0)
        self.assertEqual(applied["summary"]["novels_deleted"], 0)
        # Honesty: the outcome and the audit name the actual (fallback) receiver, and say
        # the novel survived because the decision's last-source flag was stale.
        self.assertEqual(record["sibling"]["source_id"], dead.pk)
        self.assertEqual(record["sibling"]["source_name"], "dead.example")
        self.assertIn("novel survived", record["note"])
        self.assertIn("last-source flag was stale", record["note"])
        self.assertIn("dead.example", record["note"])
        audit_path = os.path.join(self.library, ".prune_trash", "audit.jsonl")
        entries = [
            json.loads(line) for line in read(audit_path).splitlines() if line.strip()
        ]
        source_entries = [
            entry
            for entry in entries
            if entry["kind"] == "source" and entry["id"] == mtl.pk
        ]
        self.assertEqual(len(source_entries), 1, entries)
        self.assertIn("dead.example", source_entries[0]["reason"])
        self.assertEqual(record["votes_lost"], 0)

    def test_a_truly_last_mtl_source_records_the_history_it_takes_with_it(self) -> None:
        novel = bare_novel("n")
        mtl = self.add_source(novel, "mtl.example", chapters=5, translation_type="mtl")
        self.comment(mtl, 1)
        reader = self.history(novel, mtl, position=2)
        SourceVote.objects.create(source=mtl, ip_address="1.1.1.1", vote_type="up")

        applied = self.apply(registry(mtl=["mtl.example"]))

        record = self.outcome(applied, mtl)
        self.assertEqual(record["outcome"], "deleted")
        self.assertTrue(record["novel_deleted"])
        self.assertFalse(Novel.objects.filter(pk=novel.pk).exists())
        # The novel goes, so the history cascade is intended — but the report must say so,
        # from the counts the decision carried, not by silence.
        self.assertFalse(ReadingHistory.objects.filter(pk=reader.pk).exists())
        self.assertEqual(record["decided_reading_history"], 1)
        self.assertEqual(record["reading_history_lost"], 1)
        self.assertEqual(record["comments_lost"], 1)
        # The vote that cascaded with the last source is counted, not silent.
        self.assertEqual(record["votes_lost"], 1)
        self.assertEqual(applied["summary"]["votes_lost"], 1)
        self.assertEqual(applied["summary"]["reading_history_lost"], 1)
        self.assertEqual(applied["summary"]["novels_deleted"], 1)


class PendingDeleteSiblingTests(ApplyTestCase):
    """Two MTL sources, both deleted this run: neither may receive the other's data."""

    def test_both_mtl_sources_lose_all_history_instead_of_moving_onto_a_dying_source(
        self,
    ) -> None:
        novel = bare_novel("n")
        first = self.add_source(
            novel,
            "mtl-one.example",
            chapters=5,
            translation_type="mtl",
        )
        second = self.add_source(
            novel,
            "mtl-two.example",
            chapters=5,
            translation_type="mtl",
        )
        reader_one = self.history(novel, first, position=2, username="one")
        reader_two = self.history(novel, second, position=3, username="two")
        SourceVote.objects.create(source=first, ip_address="1.1.1.1", vote_type="up")
        SourceVote.objects.create(source=second, ip_address="2.2.2.2", vote_type="up")

        # The setup, pinned: neither has a live sibling, so both are mtl_last_source.
        report = purge_v2.evaluate(
            registry=registry(mtl=["mtl-one.example", "mtl-two.example"]),
        )
        deletes = [d for d in report["decisions"] if d["action"] == "delete"]
        self.assertEqual(len(deletes), 2, report["decisions"])
        self.assertTrue(all(d["novel_deleted"] for d in deletes))

        applied = self.apply(registry(mtl=["mtl-one.example", "mtl-two.example"]))

        self.assertFalse(Novel.objects.filter(pk=novel.pk).exists())
        self.assertFalse(NovelFromSource.objects.filter(novel_id=novel.pk).exists())
        self.assertFalse(
            ReadingHistory.objects.filter(
                pk__in=[reader_one.pk, reader_two.pk]
            ).exists()
        )
        self.assertFalse(SourceVote.objects.exists())
        # Not 1 moved / 1 lost: nothing was moved onto the other dying source.
        self.assertEqual(applied["summary"]["reading_history_moved"], 0)
        self.assertEqual(applied["summary"]["reading_history_lost"], 2)
        self.assertEqual(applied["summary"]["votes_lost"], 2)
        self.assertEqual(applied["summary"]["novels_deleted"], 1)
        for record in applied["outcomes"]:
            self.assertEqual(record["outcome"], "deleted", record)
            self.assertIsNone(record["moved"], record)
            self.assertEqual(record["reading_history_lost"], 1, record)
            self.assertEqual(record["votes_lost"], 1, record)
            sibling = record["sibling"] or {}
            self.assertNotIn(sibling.get("source_id"), {first.pk, second.pk}, record)
            self.assertNotIn("moved onto", record["note"] or "")
        # The pending-only branch itself: the first deletion leaves the novel standing
        # (its only sibling is still there, pending), and says why; the second takes
        # the novel with its last source.
        first_record = self.outcome(applied, first)
        self.assertFalse(first_record["novel_deleted"])
        self.assertIn("the novel survived", first_record["note"])
        self.assertIn(
            "every remaining sibling is also deleted in this run",
            first_record["note"],
        )
        second_record = self.outcome(applied, second)
        self.assertTrue(second_record["novel_deleted"])
        self.assertIn(
            "the novel was deleted with its last source", second_record["note"]
        )
        # The console summary surfaces the loss next to the moved count.
        self.assertIn(
            "reading-history rows moved: 0 (0 without a chapter), lost: 2", self.stdout
        )
        self.assertIn("votes moved: 0, dropped: 0, lost: 2", self.stdout)


class LockedNovelGuardTests(ApplyTestCase):
    """The in-lock re-read: a source re-parented since the pre-lock check aborts the delete."""

    def test_the_guard_passes_when_both_sources_are_still_on_the_locked_novel(
        self,
    ) -> None:
        novel = bare_novel("n")
        source = self.add_source(novel, "gone.example", chapters=3)
        target = self.add_source(novel, "here.example", chapters=3)

        purge_apply._check_sources_on_locked_novel(source, target, novel.pk)
        # The no-target call re-asserts last-source, so it passes only once it is alone.
        NovelFromSource.objects.filter(pk=target.pk).delete()
        purge_apply._check_sources_on_locked_novel(source, None, novel.pk)

    def test_the_guard_raises_when_the_source_moved_to_another_novel(self) -> None:
        novel = bare_novel("n")
        other = bare_novel("other")
        source = self.add_source(novel, "gone.example", chapters=3)
        target = self.add_source(novel, "here.example", chapters=3)
        NovelFromSource.objects.filter(pk=source.pk).update(novel_id=other.pk)

        with self.assertRaises(deletion.StaleNovel):
            purge_apply._check_sources_on_locked_novel(source, target, novel.pk)

    def test_the_guard_raises_when_the_target_moved_to_another_novel(self) -> None:
        novel = bare_novel("n")
        other = bare_novel("other")
        source = self.add_source(novel, "gone.example", chapters=3)
        target = self.add_source(novel, "here.example", chapters=3)
        NovelFromSource.objects.filter(pk=target.pk).update(novel_id=other.pk)

        with self.assertRaises(deletion.StaleNovel):
            purge_apply._check_sources_on_locked_novel(source, target, novel.pk)

    def test_the_guard_marks_a_gone_source_distinctly_from_a_gone_target(self) -> None:
        novel = bare_novel("n")
        source = self.add_source(novel, "gone.example", chapters=3)
        target = self.add_source(novel, "here.example", chapters=3)
        NovelFromSource.objects.filter(pk=source.pk).delete()
        with self.assertRaises(deletion.StaleNovel) as caught:
            purge_apply._check_sources_on_locked_novel(source, target, novel.pk)
        self.assertTrue(caught.exception.gone)
        self.assertEqual(caught.exception.side, "source")

        # In-lock target-gone is a retryable stale failure, not a `gone` outcome: the
        # pre-lock check already refused a gone target, and the next run recomputes.
        source = self.add_source(novel, "gone2.example", chapters=3)
        NovelFromSource.objects.filter(pk=target.pk).delete()
        with self.assertRaises(deletion.StaleNovel) as caught:
            purge_apply._check_sources_on_locked_novel(source, target, novel.pk)
        self.assertFalse(caught.exception.gone)
        self.assertEqual(caught.exception.side, "target")

    def test_the_guard_with_no_target_raises_when_a_surviving_sibling_is_there(
        self,
    ) -> None:
        novel = bare_novel("n")
        source = self.add_source(novel, "gone.example", chapters=3)
        self.add_source(novel, "here.example", chapters=3)
        with self.assertRaises(deletion.StaleNovel) as caught:
            purge_apply._check_sources_on_locked_novel(source, None, novel.pk)
        self.assertEqual(caught.exception.side, "novel")
        self.assertFalse(caught.exception.gone)

    def test_the_guard_with_no_target_allows_siblings_deleted_in_this_run(self) -> None:
        novel = bare_novel("n")
        source = self.add_source(novel, "gone.example", chapters=3)
        sibling = self.add_source(novel, "also-gone.example", chapters=3)
        # Both are pending deletes: neither survives the run, so neither blocks the
        # (pending-only) truly-last path of the other.
        purge_apply._check_sources_on_locked_novel(
            source,
            None,
            novel.pk,
            pending_delete_ids={source.pk, sibling.pk},
        )

    def test_a_source_reparented_before_the_lock_fails_instead_of_moving_data(
        self,
    ) -> None:
        novel = bare_novel("n")
        other = bare_novel("other")
        dead = self.add_source(
            novel,
            "gone.example",
            fingerprints=texts("t", 20),
            chapters=20,
        )
        live = self.add_source(
            novel,
            "here.example",
            fingerprints=texts("t", 20),
            chapters=20,
        )
        movable = self.comment(dead, 3, "moves")
        reader = self.history(novel, dead, position=3, username="reader")
        real_locked_move = locked_move

        @contextmanager
        def reparenting_locked_move(locked_novel: Novel) -> Iterator[None]:
            # An import merge lands between the apply's pre-lock checks and the lock itself.
            NovelFromSource.objects.filter(pk=dead.pk).update(novel_id=other.pk)
            with real_locked_move(locked_novel):
                yield

        with patch.object(deletion, "locked_move", reparenting_locked_move):
            applied = self.apply(registry(enabled=["here.example"]))

        record = self.outcome(applied, dead)
        self.assertEqual(record["outcome"], "failed")
        self.assertIn("stale novel", record["note"])
        # Nothing moved and nothing was deleted: the raise rolled the moves back.
        dead.refresh_from_db()
        self.assertEqual(dead.novel_id, other.pk)
        movable.refresh_from_db()
        self.assertEqual(chapter_of(movable.chapter).novel_from_source_id, dead.pk)
        reader.refresh_from_db()
        self.assertEqual(reader.source_id, dead.pk)
        self.assertTrue(
            os.path.isdir(os.path.join(self.library, novel.novel_path, "gone.example"))
        )
        self.assertTrue(NovelFromSource.objects.filter(pk=live.pk).exists())

    def test_a_last_source_reparented_before_the_lock_is_not_deleted(self) -> None:
        # The target-None path used to pass prepare=None: no in-lock guard at all.
        novel = bare_novel("n")
        other = bare_novel("other")
        mtl = self.add_source(
            novel,
            "mtl.example",
            chapters=5,
            translation_type="mtl",
        )
        reader = self.history(novel, mtl, position=2)
        real_locked_move = locked_move

        @contextmanager
        def reparenting_locked_move(locked_novel: Novel) -> Iterator[None]:
            NovelFromSource.objects.filter(pk=mtl.pk).update(novel_id=other.pk)
            with real_locked_move(locked_novel):
                yield

        with patch.object(deletion, "locked_move", reparenting_locked_move):
            applied = self.apply(registry(mtl=["mtl.example"]))

        record = self.outcome(applied, mtl)
        self.assertEqual(record["outcome"], "failed")
        self.assertIn("stale novel", record["note"])
        self.assertIn("source", record["note"])
        mtl.refresh_from_db()
        self.assertEqual(mtl.novel_id, other.pk)
        reader.refresh_from_db()
        self.assertEqual(reader.source_id, mtl.pk)
        self.assertTrue(Novel.objects.filter(pk=novel.pk).exists())
        self.assertTrue(
            os.path.isdir(os.path.join(self.library, novel.novel_path, "mtl.example"))
        )

    def test_a_sibling_attached_during_the_window_aborts_the_last_source_delete(
        self,
    ) -> None:
        novel = bare_novel("n")
        other = bare_novel("other")
        mtl = self.add_source(
            novel,
            "mtl.example",
            chapters=5,
            translation_type="mtl",
        )
        attached = self.add_source(other, "attached.example", chapters=3)
        reader = self.history(novel, mtl, position=2)
        real_locked_move = locked_move

        @contextmanager
        def attaching_locked_move(locked_novel: Novel) -> Iterator[None]:
            NovelFromSource.objects.filter(pk=attached.pk).update(novel_id=novel.pk)
            with real_locked_move(locked_novel):
                yield

        with patch.object(deletion, "locked_move", attaching_locked_move):
            applied = self.apply(registry(mtl=["mtl.example"]))

        record = self.outcome(applied, mtl)
        self.assertEqual(record["outcome"], "failed")
        self.assertIn("stale novel", record["note"])
        self.assertTrue(NovelFromSource.objects.filter(pk=mtl.pk).exists())
        self.assertTrue(Novel.objects.filter(pk=novel.pk).exists())
        reader.refresh_from_db()
        self.assertEqual(reader.source_id, mtl.pk)

    def test_a_source_deleted_under_the_lock_is_gone_not_failed(self) -> None:
        novel = bare_novel("n")
        mtl = self.add_source(
            novel,
            "mtl.example",
            chapters=5,
            translation_type="mtl",
        )
        real_locked_move = locked_move

        @contextmanager
        def deleting_locked_move(locked_novel: Novel) -> Iterator[None]:
            NovelFromSource.objects.filter(pk=mtl.pk).delete()
            with real_locked_move(locked_novel):
                yield

        with patch.object(deletion, "locked_move", deleting_locked_move):
            applied = self.apply(registry(mtl=["mtl.example"]))

        record = self.outcome(applied, mtl)
        self.assertEqual(record["outcome"], "gone")
        self.assertIn("no longer exists", record["note"])
        self.assertNotIn("moved to another novel", record["note"])
        self.assertEqual(applied["summary"]["gone"], 1)
        self.assertEqual(applied["summary"]["failed"], 0)

    def test_a_novel_and_source_deleted_before_the_lock_are_gone_not_failed(
        self,
    ) -> None:
        # Admin deletion cascades novel -> source between the apply's re-read and
        # the lock: a benign both-gone, never a retryable failure.
        novel = bare_novel("n")
        mtl = self.add_source(
            novel,
            "mtl.example",
            chapters=5,
            translation_type="mtl",
        )
        real_locked_move = locked_move

        @contextmanager
        def both_gone_locked_move(locked_novel: Novel) -> Iterator[None]:
            Novel.objects.filter(pk=novel.pk).delete()
            with real_locked_move(locked_novel):
                yield

        with patch.object(deletion, "locked_move", both_gone_locked_move):
            applied = self.apply(registry(mtl=["mtl.example"]))

        record = self.outcome(applied, mtl)
        self.assertEqual(record["outcome"], "gone")
        self.assertIn("no longer exists", record["note"])
        self.assertNotIn("retried", record["note"])
        self.assertFalse(NovelFromSource.objects.filter(pk=mtl.pk).exists())
        self.assertFalse(Novel.objects.filter(pk=novel.pk).exists())
        self.assertEqual(applied["summary"]["gone"], 1)
        self.assertEqual(applied["summary"]["failed"], 0)
        self.assertEqual(applied["summary"]["reading_history_lost"], 0)
        self.assertEqual(applied["summary"]["votes_lost"], 0)
        self.assertIn("1 gone", self.stdout)

    def test_a_pending_sibling_attached_during_the_window_leaves_a_surviving_novel_noted(
        self,
    ) -> None:
        # The source looks truly last before the lock (actually_last), a sibling that
        # is also deleted in this run is attached during the window, and the in-lock
        # guard lets it through as pending — so the novel survives this deletion
        # although the decision claimed novel_deleted, and no branch may leave the
        # note null while the history is counted lost.
        # Decisions run in (str(novel_id), source id) order: the source under test
        # must sort first, or the pending sibling is deleted before its window.
        novel, other = sorted(
            (bare_novel("n"), bare_novel("other")),
            key=lambda n: str(n.pk),
        )
        mtl = self.add_source(
            novel,
            "mtl.example",
            chapters=5,
            translation_type="mtl",
        )
        pending = self.add_source(
            other,
            "mtl-two.example",
            chapters=5,
            translation_type="mtl",
        )
        reader = self.history(novel, mtl, position=2)
        SourceVote.objects.create(source=mtl, ip_address="1.1.1.1", vote_type="up")

        # The setup, pinned: both are decided mtl_last_source on their own novels.
        report = purge_v2.evaluate(
            registry=registry(mtl=["mtl.example", "mtl-two.example"]),
        )
        by_source = {record["source"]["id"]: record for record in report["decisions"]}
        self.assertEqual(by_source[mtl.id]["reason"], "mtl_last_source")
        self.assertTrue(by_source[mtl.id]["novel_deleted"])
        self.assertEqual(by_source[pending.id]["reason"], "mtl_last_source")

        real_locked_move = locked_move
        attached: list[bool] = []

        @contextmanager
        def attaching_pending_locked_move(locked_novel: Novel) -> Iterator[None]:
            if locked_novel.pk == novel.pk and not attached:
                NovelFromSource.objects.filter(pk=pending.pk).update(novel_id=novel.pk)
                attached.append(True)
            with real_locked_move(locked_novel):
                yield

        with patch.object(deletion, "locked_move", attaching_pending_locked_move):
            applied = self.apply(registry(mtl=["mtl.example", "mtl-two.example"]))

        record = self.outcome(applied, mtl)
        self.assertEqual(record["outcome"], "deleted")
        self.assertFalse(record["novel_deleted"])
        self.assertIn("the novel survived", record["note"])
        self.assertIn(
            "another source of this novel is deleted in this run", record["note"]
        )
        self.assertEqual(record["reading_history_lost"], 1)
        self.assertEqual(record["votes_lost"], 1)
        self.assertFalse(NovelFromSource.objects.filter(pk=mtl.pk).exists())
        self.assertFalse(ReadingHistory.objects.filter(pk=reader.pk).exists())
        # The pending sibling's own deletion then takes the novel, as its record says.
        pending_record = self.outcome(applied, pending)
        self.assertEqual(pending_record["outcome"], "deleted")
        self.assertTrue(pending_record["novel_deleted"])


class SafetyTests(ApplyTestCase):
    """The apply rules: a busy novel is retried, a crash rolls back, a second run is a no-op."""

    def setUp(self) -> None:
        super().setUp()
        self.novel = bare_novel("n")
        self.dead = self.add_source(
            self.novel,
            "gone.example",
            fingerprints=texts("t", 20),
            chapters=20,
        )
        self.live = self.add_source(
            self.novel,
            "here.example",
            fingerprints=texts("t", 20),
            chapters=20,
        )
        self.comment(self.dead, 3, "moves")
        self.history(self.novel, self.dead, position=3, username="reader")

    def test_an_active_crawl_skips_the_novel_and_the_next_run_deletes_it(self) -> None:
        job = Job.objects.create(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status=Job.STATUS_DOWNLOADING,
            novel=self.novel,
        )
        entries = registry(enabled=["here.example"])

        first = self.apply(entries)

        record = self.outcome(first, self.dead)
        self.assertEqual(record["outcome"], "skipped")
        self.assertIn("retried", record["note"])
        self.assertTrue(NovelFromSource.objects.filter(pk=self.dead.pk).exists())
        self.assertEqual(Comment.objects.count(), 1)

        job.status = Job.STATUS_FAILED
        job.save(update_fields=["status"])
        second = self.apply(entries)

        self.assertEqual(self.outcome(second, self.dead)["outcome"], "deleted")
        self.assertFalse(NovelFromSource.objects.filter(pk=self.dead.pk).exists())
        self.assertEqual(first["summary"]["skipped"], 1)
        # A skipped decision loses nothing: its source is still there.
        self.assertEqual(first["summary"]["reading_history_lost"], 0)
        self.assertEqual(first["summary"]["votes_lost"], 0)
        self.assertEqual(second["summary"]["deleted"], 1)

    def test_a_failure_after_the_moves_rolls_everything_back(self) -> None:
        folder = os.path.join(self.library, self.novel.novel_path, "gone.example")
        # A wrong stat, so the refresh inside the transaction would be visible if it committed.
        NovelFromSource.objects.filter(pk=self.live.pk).update(chapters_count=999)

        with patch.object(
            purge_apply,
            "refresh_chapter_stats",
            side_effect=RuntimeError("disk on fire"),
        ):
            applied = self.apply(registry(enabled=["here.example"]))

        self.assertEqual(self.outcome(applied, self.dead)["outcome"], "failed")
        # A failed decision loses nothing either (the rollback above).
        self.assertEqual(applied["summary"]["reading_history_lost"], 0)
        self.assertEqual(applied["summary"]["votes_lost"], 0)
        # Nothing moved and nothing was deleted: the moves and the deletion share one transaction.
        self.assertTrue(NovelFromSource.objects.filter(pk=self.dead.pk).exists())
        self.assertEqual(self.dead.chapters.count(), 20)
        self.assertEqual(
            list(
                Comment.objects.values_list("chapter__novel_from_source_id", flat=True)
            ),
            [self.dead.pk],
        )
        self.assertEqual(
            list(ReadingHistory.objects.values_list("source_id", flat=True)),
            [self.dead.pk],
        )
        self.assertTrue(os.path.isdir(folder))
        self.live.refresh_from_db()
        self.assertEqual(self.live.chapters_count, 999)

    def test_a_second_run_finds_nothing_and_changes_nothing(self) -> None:
        entries = registry(enabled=["here.example"])
        self.apply(entries)
        before = self.snapshot()

        applied = self.apply(entries)

        self.assertEqual(self.snapshot(), before)
        self.assertEqual(applied["outcomes"], [])
        self.assertEqual(applied["decided"], {"delete": 0, "nothing": 0})
        self.assertEqual(applied["summary"]["deleted"], 0)

    def test_a_sibling_deleted_since_the_scan_refuses_the_decision(self) -> None:
        # The decision names a receiver that is gone: moving the user data onto nothing would
        # lose it, so the deletion waits for the next run's recomputed decision.
        report = purge_v2.evaluate(registry=registry(enabled=["here.example"]))
        NovelFromSource.objects.filter(pk=self.live.pk).delete()
        command = self.command()

        applied = cast(PruneCommand, command).apply_decisions(report)

        record = self.outcome(applied, self.dead)
        self.assertEqual(record["outcome"], "refused")
        self.assertIn("sibling", record["note"])
        self.assertEqual(applied["summary"]["reading_history_lost"], 0)
        self.assertEqual(applied["summary"]["votes_lost"], 0)
        self.assertTrue(NovelFromSource.objects.filter(pk=self.dead.pk).exists())
        self.assertEqual(Comment.objects.count(), 1)

    def test_a_decision_naming_a_pending_delete_sibling_is_refused(self) -> None:
        # Hand-crafted: the decision names a receiver that is itself deleted in this
        # run. The evaluator never does this today; this pins the apply step's own
        # enforcement, not that invariant — data must not move onto a dying source.
        other_dead = self.add_source(
            self.novel,
            "also-gone.example",
            fingerprints=texts("t", 20),
            chapters=20,
        )
        report = purge_v2.evaluate(registry=registry(enabled=["here.example"]))
        by_source = {record["source"]["id"]: record for record in report["decisions"]}
        by_source[self.dead.id]["sibling"] = {
            "source_id": other_dead.pk,
            "source_name": other_dead.external_source.source_name,
            "title": other_dead.title,
        }
        command = self.command()

        applied = cast(PruneCommand, command).apply_decisions(report)

        record = self.outcome(applied, self.dead)
        self.assertEqual(record["outcome"], "refused")
        self.assertIn("sibling", record["note"])
        self.assertIn("retried", record["note"])
        self.assertEqual(applied["summary"]["reading_history_lost"], 0)
        self.assertEqual(applied["summary"]["votes_lost"], 0)
        # Nothing of the refused source moved or was deleted.
        self.assertTrue(NovelFromSource.objects.filter(pk=self.dead.pk).exists())
        self.assertEqual(
            list(
                Comment.objects.values_list("chapter__novel_from_source_id", flat=True)
            ),
            [self.dead.pk],
        )
        self.assertEqual(
            list(ReadingHistory.objects.values_list("source_id", flat=True)),
            [self.dead.pk],
        )

    def test_apply_decisions_refuses_to_run_in_a_dry_run(self) -> None:
        # Without --apply prepare never runs, so apply_decisions would claim losses
        # that never happened; it must refuse instead of writing that report.
        report = purge_v2.evaluate(registry=registry(enabled=["here.example"]))
        command = self.command()
        command.apply = False

        with self.assertRaises(AssertionError):
            cast(PruneCommand, command).apply_decisions(report)

    def command(self) -> PurgeCommand:
        """A ``purge_library`` command with the attributes the deletion path reads."""
        command = PurgeCommand()
        command.apply = True
        command.sleep = 0
        command.deleted = 0
        command.root = self.library
        command.trash_root = os.path.join(self.library, ".prune_trash")
        # the deletion path writes to it; OutputWrapper is not assignable
        command.stdout = cast(
            Any, StringIO()
        )  # OutputWrapper is not assignable; the path only writes
        command.style = no_style()
        return command


class VoteTests(ApplyTestCase):
    """Votes from IPs that have not voted on y move, the rest are dropped."""

    def test_the_ip_rule_and_the_counters(self) -> None:
        novel = bare_novel("n")
        dead = self.add_source(
            novel, "gone.example", fingerprints=texts("t", 20), chapters=20
        )
        live = self.add_source(
            novel, "here.example", fingerprints=texts("t", 20), chapters=20
        )
        SourceVote.objects.create(source=live, ip_address="1.1.1.1", vote_type="up")
        SourceVote.objects.create(source=dead, ip_address="1.1.1.1", vote_type="up")
        SourceVote.objects.create(source=dead, ip_address="2.2.2.2", vote_type="down")
        SourceVote.objects.create(source=dead, ip_address="3.3.3.3", vote_type="up")

        applied = self.apply(registry(enabled=["here.example"]))

        record = self.outcome(applied, dead)
        self.assertEqual(record["moved"]["votes_moved"], 2)
        self.assertEqual(record["moved"]["votes_dropped"], 1)
        self.assertEqual(
            sorted(
                SourceVote.objects.filter(source_id=live.pk).values_list(
                    "ip_address", "vote_type"
                )
            ),
            [("1.1.1.1", "up"), ("2.2.2.2", "down"), ("3.3.3.3", "up")],
        )
        live.refresh_from_db()
        self.assertEqual(live.upvotes, 2)
        self.assertEqual(live.downvotes, 1)

    def test_votes_die_with_the_last_source(self) -> None:
        novel = bare_novel("n")
        mtl = self.add_source(novel, "mtl.example", chapters=3, translation_type="mtl")
        SourceVote.objects.create(source=mtl, ip_address="1.1.1.1", vote_type="up")

        self.apply(registry(mtl=["mtl.example"]))

        self.assertFalse(SourceVote.objects.exists())


class KillSwitchTests(ApplyTestCase):
    """LNCRAWL_PRUNE_APPLY off: no deletion, no folder move, no applied report."""

    def test_the_command_without_apply_changes_nothing(self) -> None:
        novel = bare_novel("n")
        dead = self.add_source(
            novel, "gone.example", fingerprints=texts("t", 20), chapters=20
        )
        self.add_source(novel, "here.example", fingerprints=texts("t", 20), chapters=20)
        self.comment(dead, 1)
        self.history(novel, dead)
        before = self.snapshot()
        folders = sorted(os.listdir(os.path.join(self.library, novel.novel_path)))

        stdout = StringIO()
        with patch.object(
            purge_v2,
            "load_registry",
            return_value=registry(enabled=["here.example"]),
        ):
            call_command("purge_library", stdout=stdout)
        with open(purge_v2.decision_path(), "rb") as decisions:
            first = decisions.read()
        # A second report-only run: same bytes, and still nothing written but the table.
        with patch.object(
            purge_v2,
            "load_registry",
            return_value=registry(enabled=["here.example"]),
        ):
            call_command("purge_library", stdout=stdout)

        with open(purge_v2.decision_path(), "rb") as decisions:
            second = decisions.read()
        self.assertEqual(second, first)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.library, novel.novel_path))), folders
        )
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.library, ".prune_trash"))),
            [purge_v2.DECISION_FILENAME],
        )
        self.assertFalse(os.path.exists(purge_apply.applied_path()))
        self.assertIn("report only", stdout.getvalue())

    def test_the_task_runs_the_purge_in_report_only_with_the_switch_off(self) -> None:
        calls = self.task_calls("0")

        self.assertEqual([args[0] for args, _ in calls], ["purge_library"])
        self.assertEqual(calls[0][1], {})

    def test_the_task_applies_both_prunes_with_the_switch_on(self) -> None:
        calls = self.task_calls("1")

        # One task, two commands: phases 0-2 keep their own, phase 3's job is Purge v2's.
        self.assertEqual(
            [args[0] for args, _ in calls], ["prune_library", "purge_library"]
        )
        self.assertTrue(calls[0][1]["apply"])
        self.assertTrue(calls[1][1]["apply"])

    def task_calls(self, value: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        """Run the scheduled prune task with the kill-switch set, recording what it runs."""
        from lncrawler_api import scheduler

        calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

        def record(*args: Any, **kwargs: Any) -> None:
            calls.append((args, kwargs))

        with (
            patch.dict(os.environ, {"LNCRAWL_PRUNE_APPLY": value}),
            patch.object(
                scheduler,
                "call_command",
                side_effect=record,
            ),
        ):
            scheduler.prune_library_task()
        return calls
