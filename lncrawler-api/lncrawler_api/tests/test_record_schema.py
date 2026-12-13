"""The v3 crawl record and `read_record`.

The schema is the contract between a crawl and the import: unknown keys are refused, so a
misspelt or dropped field is an error instead of silence (the crawler's model objects accept
any kwarg). `read_record` is the single place that decides which version it is looking at.
"""

import json
from decimal import Decimal
from typing import Any, get_args

from django.test import SimpleTestCase
from pydantic import ValidationError

from lncrawler_api.services.record import UnsupportedRecordVersion, read_record
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core import numbering
from lncrawl.core.record import RECORD_VERSION, STATUSES, ChapterRecord, Record


def chapter(**overrides: Any) -> dict[str, Any]:
    """One valid chapter record, with ``overrides`` merged over it."""
    base = {
        "key": "/novel/the-storm/1",
        "url": "https://example.test/novel/the-storm/1",
        "title": "Chapter 1: The Storm",
        "number": "1",
        "number_source": "parsed",
    }
    base.update(overrides)
    return base


def meta(**chapter_overrides: Any) -> dict[str, Any]:
    """A minimal valid v3 meta.json, with one chapter overridden by ``chapter_overrides``."""
    return {
        "record_version": RECORD_VERSION,
        "novel": {
            "title": "The Storm",
            "url": "https://example.test/novel/the-storm",
            "source_key": "example.test",
            "tags": ["Action"],
            "genres": ["Fantasy"],
        },
        "volumes": [{"id": 1, "number": "1", "title": "Volume 1"}],
        "chapters": [chapter(**chapter_overrides)],
        "crawl": {"rate_limited": False},
    }


class RecordSchemaTests(SimpleTestCase):
    def test_a_valid_record_round_trips_through_json(self) -> None:
        record = Record.model_validate(meta())
        restored = Record.model_validate(json.loads(record.model_dump_json()))
        self.assertEqual(restored, record)
        self.assertEqual(restored.record_version, 3)
        self.assertEqual(restored.chapters[0].number, Decimal(1))
        self.assertEqual(restored.novel.genres, ["Fantasy"])
        self.assertEqual(restored.chapters[0].kind, "main")
        self.assertEqual(restored.chapters[0].number_source, "parsed")

    def test_an_unknown_key_is_refused(self) -> None:
        payload = meta()
        payload["novel"]["novel_title"] = "a v2 spelling"
        with self.assertRaises(ValidationError):
            Record.model_validate(payload)
        payload = meta(success=True)
        with self.assertRaises(ValidationError):
            Record.model_validate(payload)

    def test_retired_illustrators_and_extra_keys_are_dropped(self) -> None:
        # Records written before those fields were retired carry them on the novel;
        # they are ignored on read instead of failing the whole validation.
        payload = meta()
        payload["novel"]["illustrators"] = ["A. Drawer"]
        payload["novel"]["extra"] = {}
        record = Record.model_validate(payload)
        self.assertFalse(hasattr(record.novel, "illustrators"))
        self.assertFalse(hasattr(record.novel, "extra"))
        self.assertEqual(read_record(payload).novel.title, "The Storm")

        payload["novel"]["illustrator"] = ["A. Drawer"]
        with self.assertRaises(ValidationError):
            Record.model_validate(payload)

    def test_a_chapter_needs_a_key_of_at_most_500_characters(self) -> None:
        with self.assertRaises(ValidationError):
            Record.model_validate(meta(key=""))
        with self.assertRaises(ValidationError):
            Record.model_validate(meta(key="/" + "a" * 500))

    def test_the_enumerations_are_enforced(self) -> None:
        with self.assertRaises(ValidationError):
            Record.model_validate(meta(kind="interlude"))
        with self.assertRaises(ValidationError):
            Record.model_validate(meta(number_source="ocr"))
        payload = meta()
        payload["novel"]["work_type"] = "comic"
        with self.assertRaises(ValidationError):
            Record.model_validate(payload)

    def test_the_statuses_are_the_databases(self) -> None:
        payload = meta()
        payload["novel"]["original_status"] = "On Hiatus"
        self.assertEqual(
            Record.model_validate(payload).novel.original_status, "On Hiatus"
        )
        # The crawler's own `Hiatus` is the adapter's job to map.
        payload["novel"]["original_status"] = "Hiatus"
        with self.assertRaises(ValidationError):
            Record.model_validate(payload)

    def test_the_vocabularies_are_the_sources_of_truth(self) -> None:
        from lncrawler_api.models import NovelFromSource

        self.assertEqual(
            set(STATUSES), {choice[0] for choice in NovelFromSource.STATUS_CHOICES}
        )
        self.assertEqual(
            set(get_args(ChapterRecord.model_fields["kind"].annotation)),
            set(numbering.KINDS),
        )
        self.assertEqual(
            set(get_args(ChapterRecord.model_fields["number_source"].annotation)),
            {
                numbering.NUMBER_SOURCE_NONE,
                numbering.NUMBER_SOURCE_PARSED,
                numbering.NUMBER_SOURCE_SITE,
            },
        )

    def test_the_two_pairs_are_written_together(self) -> None:
        # The importer and the fingerprint pass read these as pairs; half a pair is a contract bug that only shows at import.
        def broken(**overrides: Any) -> Record:
            payload = meta()
            payload["chapters"] = [chapter(**overrides)]
            return Record.model_validate(payload)

        with self.assertRaises(ValidationError):
            broken(number="12.5", number_source="none")
        with self.assertRaises(ValidationError):
            broken(number=None)
        with self.assertRaises(ValidationError):
            broken(fingerprint=12345)
        with self.assertRaises(ValidationError):
            broken(norm_length=250)

    def test_a_fingerprint_is_an_unsigned_64_bit_value(self) -> None:
        record = Record.model_validate(meta(fingerprint=2**64 - 1, norm_length=250))
        self.assertEqual(record.chapters[0].norm_length, 250)
        with self.assertRaises(ValidationError):
            Record.model_validate(meta(fingerprint=2**64))

    def test_the_crawl_says_whether_it_finished(self) -> None:
        # The v2 meta's `session.completed`: only a completed crawl's per-chapter success
        # values are trustworthy, and `NovelFromSource.source_version` rebuilds the TOC.
        payload = meta()
        self.assertFalse(Record.model_validate(payload).crawl.completed)
        self.assertEqual(Record.model_validate(payload).novel.source_version, 1)
        payload["crawl"] = {"completed": True}
        payload["novel"]["source_version"] = 3
        record = Record.model_validate(payload)
        self.assertTrue(record.crawl.completed)
        self.assertEqual(record.novel.source_version, 3)

    def test_a_naive_publication_date_is_refused(self) -> None:
        with self.assertRaises(ValidationError):
            Record.model_validate(meta(published_at="2026-01-01T10:00:00"))
        record = Record.model_validate(meta(published_at="2026-01-01T10:00:00+00:00"))
        published = record.chapters[0].published_at
        assert published is not None
        self.assertEqual(published.year, 2026)

    def test_the_edition_and_editors_are_fields_since_d22(self) -> None:
        # Both moved out of `extra` into the schema. Defaulted, so a record written before
        # the move (or by a source that states neither) still validates and stays version 3.
        record = Record.model_validate(meta())
        self.assertEqual(record.novel.edition, "")
        self.assertEqual(record.novel.editors, [])

        payload = meta()
        payload["novel"]["edition"] = "Light Novel"
        payload["novel"]["editors"] = ["E. Ditor"]
        record = Record.model_validate(payload)
        self.assertEqual(record.novel.edition, "Light Novel")
        self.assertEqual(record.novel.editors, ["E. Ditor"])

    def test_an_empty_record_needs_only_the_novel(self) -> None:
        record = Record.model_validate({"novel": meta()["novel"]})
        self.assertEqual(record.record_version, 3)
        self.assertEqual(record.chapters, [])
        self.assertFalse(record.crawl.rate_limited)


class ReadRecordTests(SimpleTestCase):
    def test_a_v3_meta_is_validated(self) -> None:
        record = read_record(meta())
        self.assertIsInstance(record, Record)
        self.assertEqual(record.novel.source_key, "example.test")

    def test_a_v2_meta_is_refused_with_a_clear_error(self) -> None:
        # The v2 mapping is deleted, so a file with no record_version
        # (its shape is {"novel": ..., "session": ...}) is refused, saying what to do.
        with self.assertRaisesRegex(UnsupportedRecordVersion, "no longer supported"):
            read_record(
                {
                    "novel": {
                        "title": "The Storm",
                        "url": "https://example.test/novel/the-storm",
                        "chapters": [
                            {
                                "id": 1,
                                "url": "https://example.test/novel/the-storm/1",
                                "title": "Chapter 1: The Storm",
                            }
                        ],
                    },
                    "session": {"completed": True},
                }
            )

    def test_any_other_version_is_refused_too(self) -> None:
        with self.assertRaisesRegex(UnsupportedRecordVersion, "record_version None"):
            read_record({"session": {"completed": True}})
        with self.assertRaisesRegex(UnsupportedRecordVersion, "record_version 2"):
            read_record({"record_version": 2, "novel": {}})

    def test_something_that_is_not_a_meta_is_refused(self) -> None:
        with self.assertRaises(UnsupportedRecordVersion):
            read_record(None)
        with self.assertRaises(UnsupportedRecordVersion):
            read_record('{"novel": {}}')

    def test_a_broken_v3_meta_raises_the_schema_error(self) -> None:
        payload = meta()
        del payload["novel"]["source_key"]
        with self.assertRaises(ValidationError):
            read_record(payload)
