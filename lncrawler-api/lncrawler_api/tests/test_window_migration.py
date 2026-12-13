"""The window migration as the database actually has it.

`test_migration_rules` proves the migration can be applied, reversed and applied again; these
tests read what it leaves behind, and the one behaviour the whole window exists for: a
position may be renumbered with plain updates because uniqueness is only checked at COMMIT.
"""

from typing import Any, cast

from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from lncrawler_api.models import Chapter, ChapterFingerprint, NovelFromSource, Tag
from lncrawler_api.tests.helpers import bare_novel, make_source


def _constraint(name: str) -> tuple[Any, Any] | None:
    """``(table, definition)`` of a constraint, or ``None`` when it does not exist."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT conrelid::regclass::text, pg_get_constraintdef(oid) "
            "FROM pg_constraint WHERE conname = %s",
            [name],
        )
        return cast("tuple[Any, Any] | None", cur.fetchone())


def _column(table: str, column: str) -> tuple[Any, Any, Any] | None:
    """``(data_type, is_nullable, column_default)`` of a column in the test database."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
            [table, column],
        )
        return cast("tuple[Any, Any, Any] | None", cur.fetchone())


class ChapterPositionConstraintTests(TestCase):
    def test_position_uniqueness_is_the_deferrable_window_constraint(self) -> None:
        definition = _constraint("chapter_pos_uniq")
        self.assertIsNotNone(
            definition, "the window migration did not attach chapter_pos_uniq"
        )
        assert definition is not None  # narrowing for mypy
        table, body = definition
        self.assertEqual(table, "lncrawler_api_chapter")
        # Postgres normalises the definition; the deferral is the point of the swap.
        self.assertIn("UNIQUE (novel_from_source_id, chapter_id)", body)
        self.assertIn("DEFERRABLE INITIALLY DEFERRED", body)

    def test_the_old_constraint_is_gone(self) -> None:
        # Two constraints on the same columns would both be enforced, and the v2 index would
        # keep a second copy of every entry for nothing.
        self.assertIsNone(_constraint("chapter_source_chapter_uniq"))
        with connection.cursor() as cur:
            cur.execute("SELECT to_regclass('chapter_source_chapter_uniq')")
            self.assertIsNone(
                cur.fetchone()[0], "the old constraint index still exists"
            )

    def test_positions_can_be_renumbered_with_a_plain_update(self) -> None:
        # What the window buys the importer: an insertion in the middle can move
        # the whole tail with plain updates, no park step, because the unique constraint is
        # checked at COMMIT and the intermediate states are consistent by then.
        source = make_source(bare_novel("window-renumber"))
        first = Chapter.objects.create(
            novel_from_source=source, chapter_id=1, url="http://a/1", title="One"
        )
        second = Chapter.objects.create(
            novel_from_source=source, chapter_id=2, url="http://a/2", title="Two"
        )
        with transaction.atomic():
            # A new chapter takes position 1; the two below it move down, colliding on the
            # way (second is at 2 while first is already there).
            first.chapter_id = 2
            first.save(update_fields=["chapter_id"])
            second.chapter_id = 3
            second.save(update_fields=["chapter_id"])
        self.assertEqual(
            list(source.chapters.values_list("chapter_id", flat=True)), [2, 3]
        )

    def test_two_rows_at_one_position_still_fail_at_commit(self) -> None:
        # More permissive, not weak: the deferral moves the check, it does not remove it.
        source = make_source(bare_novel("window-still-unique"))
        Chapter.objects.create(
            novel_from_source=source, chapter_id=1, url="http://a/1", title="One"
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Chapter.objects.create(
                novel_from_source=source, chapter_id=1, url="http://a/2", title="Two"
            )
            # django.test.TestCase wraps the test in a transaction: forcing the deferred
            # check here is what proves the constraint is still enforced.
            with connection.cursor() as cur:
                cur.execute("SET CONSTRAINTS chapter_pos_uniq IMMEDIATE")


class V3SchemaTests(TestCase):
    """The columns and tables the window migration adds, as the database has them."""

    def test_the_new_tables_exist_and_start_empty(self) -> None:
        self.assertEqual(ChapterFingerprint.objects.count(), 0)
        # Genres are tags now (G1): the Genre/GenreMapping tables are gone, and the
        # source's genres point at Tag through their own through table.
        tables = connection.introspection.table_names()
        self.assertNotIn("lncrawler_api_genre", tables)
        self.assertNotIn("lncrawler_api_genremapping", tables)
        self.assertIn(NovelFromSource.genres.through._meta.db_table, tables)
        # The three vote columns on Tag.
        for column in ("genre_sites", "tag_sites", "is_genre"):
            with self.subTest(column=column):
                self.assertIsNotNone(_column("lncrawler_api_tag", column))

    def test_model_version_is_not_null_and_has_no_column_default(self) -> None:
        # Existing rows read 2 (the one-off default of the ADD COLUMN), new rows take Django's
        # 3: a database default would freeze one of the two, so there must be none.
        column = _column("lncrawler_api_novelfromsource", "model_version")
        self.assertEqual(column, ("smallint", "NO", None))
        assert column is not None  # narrowing for mypy
        fingerprinted = _column("lncrawler_api_novelfromsource", "fingerprinted_at")
        assert fingerprinted is not None  # narrowing for mypy
        self.assertEqual(fingerprinted[1], "YES")
        # Django drops the column default after ADD COLUMN, whatever the field default is, so
        # every new NOT NULL column is a raw-INSERT obligation for code that inserts rows
        # directly, which must name the column itself.
        self.assertEqual(
            _column("lncrawler_api_chapter", "kind"), ("smallint", "NO", None)
        )
        failing_since = _column("lncrawler_api_externalsource", "failing_since")
        assert failing_since is not None  # narrowing for mypy
        self.assertEqual(failing_since[0], "timestamp with time zone")
        number = _column("lncrawler_api_chapter", "number")
        assert number is not None  # narrowing for mypy
        self.assertEqual(number[0], "numeric")
        body_ref = _column("lncrawler_api_chapter", "body_ref")
        assert body_ref is not None  # narrowing for mypy
        self.assertEqual(body_ref[1], "YES")
        release_date = _column("lncrawler_api_volume", "release_date")
        assert release_date is not None  # narrowing for mypy
        self.assertEqual(release_date[0], "date")

    def test_a_new_source_row_is_a_v3_row(self) -> None:
        source = make_source(bare_novel("window-model-version"))
        source.refresh_from_db()
        self.assertEqual(source.model_version, 3)

    def test_the_new_columns_default_through_django(self) -> None:
        # No database default (see above), so the model's defaults are what a written row gets.
        source = make_source(bare_novel("window-defaults"))
        chapter = Chapter.objects.create(
            novel_from_source=source, chapter_id=1, url="http://a/1", title="One"
        )
        chapter.refresh_from_db()
        self.assertEqual(chapter.kind, Chapter.KIND_MAIN)
        self.assertEqual(chapter.number_source, Chapter.NUMBER_SOURCE_NONE)
        self.assertFalse(chapter.locked)
        self.assertIsNone(chapter.body_ref)

    def test_source_genres_are_tags(self) -> None:
        # `genres` is the site's genre-box subset of `tags`, both pointing at Tag.
        source = make_source(bare_novel("window-genres-are-tags"))
        tag = Tag.objects.create(name="Xianxia")
        source.tags.add(tag)
        source.genres.add(tag)
        self.assertEqual(list(source.genres.all()), [tag])
        self.assertEqual(list(tag.genre_sources.all()), [source])
