"""User data follows the chapter it was written on.

Two paths move it: the merge of two sources into one novel (``novel_operations``) and the import
of a source whose chapters moved (``services/importer.py``). The import's case is the one that
needed key matching to become reachable at all: a **new** chapter taking a stale row's position
. The importer matches by key and builds the repoint map from updated **and** new chapters.
"""

import os
import shutil
import tempfile
from typing import Any

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from lncrawl.core.record import Record
from lncrawler_api.models import (
    Chapter,
    Comment,
    ExternalSource,
    NovelFromSource,
    ReadingHistory,
)
from lncrawler_api.services.novel_operations import _repoint_chapter_data
from lncrawler_api.tests.helpers import MergeTestCase, make_novel


class RepointChapterDataTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.novel = make_novel(title="Foo", slug="foo", novel_path="foo")
        external = ExternalSource.objects.create(source_name="site")
        # Different URLs, so chapters match by number. The winner has chapters
        # 1-2 only; loser chapter 3 has no counterpart.
        self.winner = self.make_source(
            self.novel, external, "Foo", "http://site/win", "foo", "site", 2
        )
        self.loser = self.make_source(
            self.novel, external, "Foo", "http://site/lose", "foo", "lose", 3
        )

    def _chapter(self, source: NovelFromSource, number: int) -> Chapter:
        return source.chapters.get(chapter_id=number)

    def test_comments_and_reading_position_move_to_the_matching_winner_chapter(
        self,
    ) -> None:
        loser_ch1 = self._chapter(self.loser, 1)
        Comment.objects.create(chapter=loser_ch1, author_name="a", message="first")
        Comment.objects.create(chapter=loser_ch1, author_name="b", message="second")
        user = get_user_model().objects.create_user(username="reader", password="x")
        ReadingHistory.objects.create(
            user=user,
            novel=self.novel,
            source=self.loser,
            current_chapter=self._chapter(self.loser, 2),
        )

        _repoint_chapter_data(self.loser, self.winner, self.novel)

        self.assertEqual(self._chapter(self.winner, 1).comments.count(), 2)
        history = ReadingHistory.objects.get(user=user, novel=self.novel)
        self.assertEqual(history.current_chapter, self._chapter(self.winner, 2))

    def test_comment_on_an_unmatched_chapter_becomes_a_novel_comment(self) -> None:
        unmatched = Comment.objects.create(
            chapter=self._chapter(self.loser, 3),
            author_name="c",
            message="orphan",
        )

        _repoint_chapter_data(self.loser, self.winner, self.novel)

        unmatched.refresh_from_db()
        self.assertIsNone(unmatched.chapter)
        self.assertEqual(unmatched.novel, self.novel)

    def test_no_related_rows_leaves_the_winner_untouched(self) -> None:
        _repoint_chapter_data(self.loser, self.winner, self.novel)

        self.assertFalse(
            Comment.objects.filter(chapter__novel_from_source=self.winner).exists()
        )


class ImportRepointTestCase(TestCase):
    """A temp library; v3 records can be written into it."""

    def setUp(self) -> None:
        self.library = tempfile.mkdtemp(prefix="lncrawl-repoint-")
        self.addCleanup(shutil.rmtree, self.library, True)
        override = override_settings(LNCRAWL_OUTPUT_PATH=self.library)
        override.enable()
        self.addCleanup(override.disable)
        self.user = get_user_model().objects.create_user(
            username="reader", password="x"
        )

    @property
    def folder(self) -> str:
        path = os.path.join(self.library, "story", "site.test")
        os.makedirs(path, exist_ok=True)
        return path

    def write_meta(self, meta: dict[str, Any]) -> str:
        path = os.path.join(self.folder, "meta.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(Record.model_validate(meta).model_dump_json())
        return path

    def import_v3(self, chapters: list[dict[str, Any]]) -> NovelFromSource:
        path = self.write_meta(
            {
                "record_version": 3,
                "novel": {
                    "title": "Story",
                    "url": "https://site.test/story",
                    "source_key": "site.test",
                },
                "chapters": chapters,
                "crawl": {"completed": True},
            }
        )
        return NovelFromSource.from_meta_json(path)

    def v3_chapter(
        self, position: int, key: str, title: str | None = None
    ) -> dict[str, str]:
        return {
            "key": key,
            "url": f"https://site.test/{key.strip('/')}",
            "title": title or f"Chapter {position}",
        }

    def comment_on(
        self, source: NovelFromSource, position: int, message: str = "keep me"
    ) -> tuple[Chapter, Comment, ReadingHistory]:
        chapter = source.chapters.get(chapter_id=position)
        comment = Comment.objects.create(
            chapter=chapter, author_name="a", message=message
        )
        history = ReadingHistory.objects.create(
            user=self.user, novel=source.novel, source=source, current_chapter=chapter
        )
        return chapter, comment, history


class ImportStaleRowTests(ImportRepointTestCase):
    """An unmatched row whose position an incoming chapter claims."""

    def test_a_new_v3_chapter_taking_a_stale_rows_slot_gets_its_user_data(self) -> None:
        """The case: unreachable in the v2 importer, reachable once matching is by key."""
        source = self.import_v3(
            [
                self.v3_chapter(1, "/a"),
                self.v3_chapter(2, "/b"),
                self.v3_chapter(3, "/c"),
            ]
        )
        stale, comment, history = self.comment_on(source, 2, "follow the chapter")

        # /b is gone and a brand-new chapter sits at its position: key matching leaves /b
        # unmatched, and the new chapter is the one that takes its slot.
        updated = self.import_v3(
            [
                self.v3_chapter(1, "/a"),
                self.v3_chapter(2, "/new", title="A brand new chapter"),
                self.v3_chapter(3, "/c"),
            ]
        )

        self.assertEqual(updated.pk, source.pk)
        self.assertFalse(Chapter.objects.filter(pk=stale.pk).exists())
        target = updated.chapters.get(chapter_id=2)
        self.assertEqual(target.key, "/new")
        comment.refresh_from_db()
        history.refresh_from_db()
        self.assertEqual(comment.chapter_id, target.pk)
        self.assertEqual(history.current_chapter_id, target.pk)
        self.assertEqual(updated.chapters.count(), 3)

    def test_a_replaced_chapter_hands_its_user_data_to_its_successor(self) -> None:
        """The chapter was replaced in place: a new key and URL, so nothing matches the old row."""
        source = self.import_v3(
            [
                self.v3_chapter(1, "/ch1"),
                self.v3_chapter(2, "/ch2", title="Second"),
                self.v3_chapter(3, "/ch3"),
            ]
        )
        stale, comment, history = self.comment_on(source, 2)

        # The site replaced chapter 2 in place: a new key and URL, and a title no fallback matches.
        updated = self.import_v3(
            [
                self.v3_chapter(1, "/ch1"),
                self.v3_chapter(2, "/ch2-replaced", title="An interlude"),
                self.v3_chapter(3, "/ch3"),
            ]
        )

        self.assertFalse(Chapter.objects.filter(pk=stale.pk).exists())
        target = updated.chapters.get(chapter_id=2)
        self.assertEqual(target.url, "https://site.test/ch2-replaced")
        comment.refresh_from_db()
        history.refresh_from_db()
        self.assertEqual(comment.chapter_id, target.pk)
        self.assertEqual(history.current_chapter_id, target.pk)

    def test_an_orphan_with_user_data_keeps_its_old_position_above_n(self) -> None:
        source = self.import_v3(
            [
                self.v3_chapter(1, "/ch1"),
                self.v3_chapter(2, "/ch2"),
                self.v3_chapter(3, "/ch3"),
            ]
        )
        orphan, comment, history = self.comment_on(
            source, 3, "the site dropped my chapter"
        )

        # The tail chapter is removed from the source: no incoming chapter claims position 3.
        updated = self.import_v3(
            [
                self.v3_chapter(1, "/ch1"),
                self.v3_chapter(2, "/ch2"),
            ]
        )

        orphan.refresh_from_db()
        self.assertEqual(orphan.chapter_id, 3)
        comment.refresh_from_db()
        history.refresh_from_db()
        self.assertEqual(comment.chapter_id, orphan.pk)
        self.assertEqual(history.current_chapter_id, orphan.pk)
        self.assertEqual(
            sorted(updated.chapters.values_list("chapter_id", flat=True)), [1, 2, 3]
        )

    def test_an_orphan_with_no_user_data_is_deleted(self) -> None:
        source = self.import_v3(
            [
                self.v3_chapter(1, "/ch1"),
                self.v3_chapter(2, "/ch2"),
            ]
        )

        self.import_v3([self.v3_chapter(1, "/ch1")])

        self.assertEqual(
            list(source.chapters.values_list("chapter_id", flat=True)), [1]
        )

    def test_a_renumbered_chapter_keeps_its_comment_without_a_repoint(self) -> None:
        """The row moves; its user data follows the row, so nothing is repointed."""
        source = self.import_v3(
            [
                self.v3_chapter(1, "/ch1"),
                self.v3_chapter(2, "/ch2"),
            ]
        )
        row, comment, history = self.comment_on(source, 2)

        # A chapter is prepended: the commented one moves from position 2 to 3.
        self.import_v3(
            [
                self.v3_chapter(1, "/new", title="Chapter New"),
                self.v3_chapter(2, "/ch1", title="Chapter 1"),
                self.v3_chapter(3, "/ch2", title="Chapter 2"),
            ]
        )

        row.refresh_from_db()
        comment.refresh_from_db()
        history.refresh_from_db()
        self.assertEqual(row.chapter_id, 3)
        self.assertEqual(comment.chapter_id, row.pk)
        self.assertEqual(history.current_chapter_id, row.pk)
