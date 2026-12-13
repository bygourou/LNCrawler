"""The pre-window migration as the database actually has it.

The migration lint (`test_migration_rules`) reads the SQL a migration *would* emit; these
tests read what the test database *has*: four concurrently built indexes, each valid (a
failed concurrent build leaves an invalid one behind), and the two unique ones enforcing
their rule. The indexes are checked by name because the runbook's rollback names them.

``chapter_pos_idx`` is named ``chapter_pos_uniq`` here: the window migration
attaches it as a constraint, and Postgres renames the index to the constraint's name.
`test_window_migration` asserts the constraint itself.
"""

from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from lncrawler_api.models import Chapter, ExternalSource, Job
from lncrawler_api.tests.helpers import bare_novel, make_source

INDEXES = {
    # name: (unique, index-definition fragment)
    "chapter_pos_uniq": (
        True,
        "(novel_from_source_id, chapter_id) INCLUDE (has_content)",
    ),
    "chapter_key_uniq": (True, "(novel_from_source_id, key) WHERE (key IS NOT NULL)"),
    "job_host_idx": (False, "(host)"),
    "ext_source_key_uniq": (True, "(key)"),
}


class PreWindowIndexTests(TestCase):
    def test_the_four_indexes_exist_and_are_valid(self) -> None:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT c.relname, i.indisvalid, i.indisunique, pg_get_indexdef(i.indexrelid) "
                "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = ANY(%s)",
                [list(INDEXES)],
            )
            found = {row[0]: row[1:] for row in cur.fetchall()}
        self.assertEqual(sorted(found), sorted(INDEXES))
        for name, (unique, fragment) in INDEXES.items():
            valid, is_unique, definition = found[name]
            with self.subTest(index=name):
                self.assertTrue(
                    valid, f"{name} is invalid: a concurrent build did not finish"
                )
                self.assertEqual(is_unique, unique, name)
                self.assertIn(fragment, definition, name)

    def test_the_chapter_position_index_backs_the_window_constraint(self) -> None:
        # The window attaches the concurrent index as the deferrable chapter_pos_uniq; the
        # shape must stay the covering one (the constraint inherits the INCLUDE column).
        with connection.cursor() as cur:
            cur.execute("SELECT pg_get_indexdef('chapter_pos_uniq'::regclass)")
            definition = cur.fetchone()[0]
        self.assertIn("INCLUDE (has_content)", definition)
        self.assertNotIn("WHERE", definition)

    def test_the_key_indexes_allow_null_rows(self) -> None:
        # Un-upgraded rows carry a NULL key: the partial index and Postgres's NULL semantics
        # both leave them alone, so the migration does not lock anything out.
        source = make_source(bare_novel("prewindow-null"))
        # The migration must not lock the v2 write path out: a chapter and a site with no key
        # are still insertable, twice over, which is what a refused insert would fail on. (The
        # index conditions themselves are read from pg_get_indexdef above; Postgres never
        # collides NULLs under a unique index, so a count here would prove nothing.)
        Chapter.objects.create(
            novel_from_source=source,
            chapter_id=1,
            url="http://a/1",
            title="One",
            key=None,
        )
        Chapter.objects.create(
            novel_from_source=source,
            chapter_id=2,
            url="http://a/2",
            title="Two",
            key=None,
        )
        ExternalSource.objects.create(source_name="prewindow-null-a", key=None)
        ExternalSource.objects.create(source_name="prewindow-null-b", key=None)


class ChapterKeyUniquenessTests(TestCase):
    def test_a_source_cannot_hold_two_chapters_with_the_same_key(self) -> None:
        source = make_source(bare_novel("prewindow-keys"))
        Chapter.objects.create(
            novel_from_source=source,
            chapter_id=1,
            url="http://a/1",
            title="One",
            key="chapter-1",
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=2,
                url="http://a/2",
                title="Two",
                key="chapter-1",
            )

    def test_two_sources_may_use_the_same_key(self) -> None:
        novel = bare_novel("prewindow-two-sources")
        first = make_source(novel)
        second = make_source(novel)
        for source in (first, second):
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=1,
                url=f"http://{source.pk}/1",
                title="One",
                key="chapter-1",
            )
        self.assertEqual(Chapter.objects.filter(key="chapter-1").count(), 2)


class ExternalSourceKeyUniquenessTests(TestCase):
    def test_two_sites_cannot_share_a_key(self) -> None:
        ExternalSource.objects.create(source_name="prewindow-site-a", key="example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            ExternalSource.objects.create(
                source_name="prewindow-site-b", key="example.com"
            )


class JobHostTests(TestCase):
    def test_a_job_may_name_no_host(self) -> None:
        # The v2 job paths create rows without a host (every pre-existing job has none): what
        # this proves is that the column is nullable, i.e. that inserting one does not raise.
        # `Job.host` being written on the download paths is `tests/test_job_host.py`'s job.
        Job.objects.create(host=None)
