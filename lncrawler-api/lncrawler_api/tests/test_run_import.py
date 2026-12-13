"""Tests for `run_import` and the v3 importer it routes through.

Only v3 records are imported since the v2 importer path was deleted: every
fixture here is a v3 record written with the pydantic model. The permanent fallbacks of
the deleted path are still pinned, but on legacy-shaped database *rows* (keyless rows, a
position-named ``body_ref``) rather than on v2 files — see `ImportKeylessRowTests` and
`ImportRenumberBodyTests`.
"""

import json
import os
import shutil
import subprocess
import tempfile
from datetime import timedelta
from io import StringIO
from typing import Any, Never
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from PIL import Image

from lncrawl.core.fingerprint import fingerprint, to_signed
from lncrawl.core.record import Record
from lncrawler_api.management.commands.prune_library import Command as PruneCommand
from lncrawler_api.models import (
    Chapter,
    ChapterFingerprint,
    Comment,
    ExternalSource,
    Job,
    Novel,
    NovelAlias,
    NovelFromSource,
)
from lncrawler_api.services.folder_guard import FolderBusy
from lncrawler_api.services.importer import ImportAborted, ImportSkipped
from lncrawler_api.services.record import UnsupportedRecordVersion
from lncrawler_api.tests.helpers import bare_novel, write_chapter
from lncrawler_api.utils import chapter_access, chapter_utils
from lncrawler_api.utils.lncrawler_paths import novel_folder_name
from lncrawler_api.verify import sources as verify_sources

TITLE = "Story Title"
URL = "http://site.test/story"


# ---------------------------------------------------------------------------------------
# Builders: a v3 record for the story
# ---------------------------------------------------------------------------------------


def v3_record(
    chapters: list[dict[str, Any]],
    title: str = TITLE,
    url: str = URL,
    source_key: str = "site.test",
    crawl: dict[str, Any] | None = None,
    volumes: list[dict[str, Any]] | None = None,
    **novel: Any,
) -> dict[str, Any]:
    record = {
        "record_version": 3,
        "novel": {"title": title, "url": url, "source_key": source_key, **novel},
        "volumes": volumes or [],
        "chapters": chapters,
        "crawl": crawl or {"completed": True},
    }
    Record.model_validate(
        record
    )  # the schema is the contract: fail here, not in the import
    return record


def v3_chapter(
    position: int,
    key: str | None = None,
    url: str | None = None,
    body_file: str | None = None,
    title: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    chapter = {
        "key": key or f"/ch{position}",
        "url": url or f"{URL}/{position}",
        "title": title or f"Chapter {position}",
    }
    if body_file:
        chapter["body_file"] = body_file
    chapter.update(fields)
    return chapter


def entry(position: int, **fields: Any) -> dict[str, Any]:
    """One chapter of a v3 record, at ``position`` in the list (see `v3_chapter`)."""
    return v3_chapter(position, **fields)


def write_meta(source_dir: str, meta: dict[str, Any]) -> str:
    os.makedirs(source_dir, exist_ok=True)
    path = os.path.join(source_dir, "meta.json")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(Record.model_validate(meta).model_dump_json())
    return path


def write_body(source_dir: str, name: str, text: str) -> str:
    """Write one body file under the source folder (``json/...``) and return its name."""
    path = os.path.join(source_dir, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"title": "body", "body": f"{text} " + "word " * 400}, handle)
    return name


def key_body_name(key: str) -> str:
    """The name a v3 downloader gives a body: ``json/<sha1(key)[:16]>.json``."""
    import hashlib

    return f"json/{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}.json"


def chapter_writes(context: CaptureQueriesContext) -> list[str]:
    """The statements of a `CaptureQueriesContext` that write the chapter table."""
    table = Chapter._meta.db_table
    writes: list[str] = []
    for query in context.captured_queries:
        head = " ".join(query["sql"].split()[:4])
        if head.startswith(("INSERT INTO", "UPDATE", "DELETE FROM")) and table in head:
            writes.append(query["sql"])
    return writes


def chapter_update_fields(sql: str) -> list[str]:
    """The columns an `UPDATE <chapter> SET a = ..., b = ...` statement writes."""
    after_set = sql.split(" SET ", 1)[1]
    # Django writes `SET "col" = CASE WHEN ...` for bulk_update, plain `SET "col" = x` otherwise.
    fields = []
    for column in (
        "chapter_id",
        "key",
        "url",
        "title",
        "has_content",
        "word_count",
        "body_ref",
        "number",
        "number_source",
        "number_in_volume",
        "kind",
        "published_at",
        "locked",
        "volume",
        "images",
    ):
        if f'"{column}" =' in after_set:
            fields.append(column)
    return sorted(fields)


def fingerprint_writes(context: CaptureQueriesContext) -> list[str]:
    """The statements of a `CaptureQueriesContext` that write the fingerprint table."""
    table = ChapterFingerprint._meta.db_table
    writes = []
    for query in context.captured_queries:
        head = " ".join(query["sql"].split()[:4])
        if head.startswith(("INSERT INTO", "UPDATE", "DELETE FROM")) and table in head:
            writes.append(query["sql"])
    return writes


class ImportFolderTestCase(TestCase):
    """A temp library and import folder."""

    def setUp(self) -> None:
        self.library = tempfile.mkdtemp(prefix="lncrawl-import-lib-")
        self.imports = tempfile.mkdtemp(prefix="lncrawl-import-src-")
        self.addCleanup(shutil.rmtree, self.library, True)
        self.addCleanup(shutil.rmtree, self.imports, True)
        for name, value in (
            ("LNCRAWL_OUTPUT_PATH", self.library),
            ("IMPORT_FOLDER_PATH", self.imports),
        ):
            override = override_settings(**{name: value})
            override.enable()
            self.addCleanup(override.disable)

    def run_import(self, *args: str) -> str:
        out = StringIO()
        call_command("run_import", *args, stdout=out)
        return out.getvalue()

    def source_dir(self, novel: str = "story", site: str = "site.test") -> str:
        """The library folder of a source (the import's target)."""
        path = os.path.join(self.library, novel, site)
        os.makedirs(path, exist_ok=True)
        return path

    def import_meta(
        self, meta: dict[str, Any], novel: str = "story", site: str = "site.test"
    ) -> NovelFromSource:
        path = write_meta(self.source_dir(novel, site), meta)
        return NovelFromSource.from_meta_json(path)


class RunImportTests(ImportFolderTestCase):
    def make_source(
        self,
        novel_folder: str = "wrong-name",
        source_folder: str = "site",
        chapter_files: str | None = "json",
    ) -> str:
        """A source folder in the import folder with junk; ``chapter_files`` is "json", "archive" or None."""
        folder = os.path.join(self.imports, novel_folder, source_folder)
        write_meta(folder, v3_record([entry(n) for n in (1, 2)]))
        Image.new("RGB", (40, 60), "red").save(os.path.join(folder, "cover.jpg"))
        _write(os.path.join(folder, "audio", "track.mp3"), b"mp3")
        _write(os.path.join(folder, "overview.jpg"), b"stale")
        _write(os.path.join(folder, "cover.min.webp"), b"stale")
        _write(os.path.join(folder, "cover.url"), b"http://x")
        _write(os.path.join(folder, ".lncrawl.lock"))
        if chapter_files == "json":
            for number in (1, 2):
                write_chapter(folder, number, body_size=300)
        elif chapter_files == "archive":
            _write(os.path.join(folder, "json.7z"), b"7z-archive")
        return folder

    def library_folder(self, title: str = TITLE, source: str = "site") -> str:
        return os.path.join(self.library, novel_folder_name(title), source)

    def run_failing_import(self, action: str) -> str:
        """Run an import whose from_meta_json writes the rows, then raises."""
        real = NovelFromSource.from_meta_json

        def import_then_fail(meta_path: str, **kwargs: Any) -> Never:
            real(meta_path, **kwargs)
            raise RuntimeError("disk full")

        with patch.object(
            NovelFromSource, "from_meta_json", side_effect=import_then_fail
        ):
            return self.run_import("--action", action)

    def run_with_foreign_target(self, action: str) -> str:
        """Run an import where a foreign folder appears at the target and the lock is refused."""
        folder = self.make_source()
        foreign = os.path.join(self.library_folder(), "foreign.txt")

        def appear_then_busy(*novels: Any) -> Never:
            _write(foreign, b"mine")
            raise FolderBusy()

        with patch(
            "lncrawler_api.management.commands.run_import.locked_move",
            side_effect=appear_then_busy,
        ):
            out = self.run_import("--action", action)

        with open(foreign, "rb") as handle:
            self.assertEqual(handle.read(), b"mine")
        self.assertIn("1 failed", out)
        self.assertFalse(NovelFromSource.objects.exists())
        self.assertEqual(
            [
                name
                for name in os.listdir(self.library)
                if name.startswith(".importing-")
            ],
            [],
        )
        return folder

    def assert_skipped(self, folder: str, reason: str, out: str) -> None:
        self.assertIn(reason, out)
        self.assertTrue(os.path.isfile(os.path.join(folder, "meta.json")))
        self.assertEqual(os.listdir(self.library), [])
        self.assertFalse(NovelFromSource.objects.exists())

    def test_valid_folder_is_cleaned_moved_and_imported(self) -> None:
        self.make_source()
        self.run_import()

        target = self.library_folder()
        self.assertEqual(
            sorted(os.listdir(target)),
            ["cover.jpg", "cover.min.webp", "json", "meta.json", "overview.jpg"],
        )
        # The stale generated files were replaced by the import.
        for name in ("overview.jpg", "cover.min.webp"):
            with open(os.path.join(target, name), "rb") as handle:
                self.assertNotEqual(handle.read(), b"stale")
        self.assertFalse(os.path.exists(os.path.join(self.imports, "wrong-name")))

        source = NovelFromSource.objects.get()
        self.assertEqual(source.source_url, URL)
        self.assertEqual(source.novel.novel_path, novel_folder_name(TITLE))
        self.assertEqual(source.chapters.count(), 2)

    def test_copy_cleans_only_the_library_copy(self) -> None:
        folder = self.make_source()
        self.run_import("--action", "copy")

        self.assertNotIn("audio", os.listdir(self.library_folder()))
        self.assertTrue(os.path.isdir(os.path.join(folder, "audio")))
        self.assertTrue(os.path.isfile(os.path.join(folder, ".lncrawl.lock")))
        self.assertEqual(NovelFromSource.objects.count(), 1)

    def test_skips_unreadable_meta_json(self) -> None:
        folder = self.make_source()
        _write(os.path.join(folder, "meta.json"), b"{not json")
        self.assert_skipped(folder, "not a readable JSON object", self.run_import())

    def test_skips_meta_json_without_url(self) -> None:
        folder = self.make_source()
        write_meta(folder, v3_record([entry(1)], url=""))
        self.assert_skipped(folder, "no novel title or url", self.run_import())

    def test_skips_source_without_chapters(self) -> None:
        folder = self.make_source(chapter_files=None)
        out = self.run_import()

        self.assertIn("no chapters on disk", out)
        self.assertTrue(os.path.isdir(os.path.join(folder, "audio")))
        self.assertFalse(
            os.path.exists(os.path.join(self.library, novel_folder_name(TITLE)))
        )
        self.assertFalse(NovelFromSource.objects.exists())

    def test_skips_zero_byte_archive(self) -> None:
        folder = self.make_source(chapter_files=None)
        _write(os.path.join(folder, "json.7z"), b"")
        self.assert_skipped(folder, "no chapters on disk", self.run_import())

    def test_skips_json_dir_without_json_files(self) -> None:
        folder = self.make_source(chapter_files=None)
        _write(os.path.join(folder, "json", "notes.txt"), b"x")
        self.assert_skipped(folder, "no chapters on disk", self.run_import())

    def test_accepts_source_with_only_the_chapter_archive(self) -> None:
        self.make_source(chapter_files="archive")
        self.run_import()

        target = self.library_folder()
        self.assertTrue(os.path.isfile(os.path.join(target, "json.7z")))
        self.assertFalse(os.path.exists(os.path.join(target, "json")))
        self.assertEqual(NovelFromSource.objects.get().chapters.count(), 2)

    def test_accepts_key_named_body_files(self) -> None:
        """A v3 crawl names a body ``json/<sha1(key)[:16]>.json``: still chapters on disk."""
        folder = os.path.join(self.imports, "wrong-name", "site.test")
        chapters = []
        for number in (1, 2):
            key = f"/ch{number}"
            name = key_body_name(key)
            write_body(folder, name, f"body-{number}")
            chapters.append(
                v3_chapter(
                    number,
                    key=key,
                    body_file=name,
                    word_count=400,
                    url=f"https://site.test/ch{number}",
                )
            )
        write_meta(folder, v3_record(chapters, url="https://site.test/story"))

        out = self.run_import()

        self.assertIn("1 imported", out)
        source = NovelFromSource.objects.get()
        self.assertEqual(source.chapters.count(), 2)
        self.assertEqual(
            sorted(source.chapters.values_list("body_ref", flat=True)),
            sorted([key_body_name("/ch1"), key_body_name("/ch2")]),
        )

    def test_skips_source_url_already_imported(self) -> None:
        other = bare_novel("other", "other")
        NovelFromSource.objects.create(
            novel=other,
            external_source=ExternalSource.objects.create(source_name="site"),
            title="Other",
            source_url=URL,
            source_folder="site",
        )
        folder = self.make_source()
        out = self.run_import()

        self.assertIn("already imported", out)
        self.assertTrue(os.path.isfile(os.path.join(folder, "meta.json")))
        self.assertFalse(
            os.path.exists(os.path.join(self.library, novel_folder_name(TITLE)))
        )
        self.assertEqual(NovelFromSource.objects.count(), 1)

    def test_skips_existing_library_folder_and_leaves_it_alone(self) -> None:
        marker = os.path.join(self.library_folder(), "keep.txt")
        _write(marker, b"mine")
        folder = self.make_source()
        out = self.run_import()

        self.assertIn("library folder already exists", out)
        with open(marker, "rb") as handle:
            self.assertEqual(handle.read(), b"mine")
        self.assertTrue(os.path.isfile(os.path.join(folder, "meta.json")))
        self.assertFalse(NovelFromSource.objects.exists())
        self.assertFalse(Novel.objects.exists())

    def test_novel_reached_by_alias_takes_the_folder(self) -> None:
        novel = Novel.objects.create(slug="old-story", novel_path="old-folder")
        NovelAlias.objects.create(slug="story-title", novel=novel)
        self.make_source()
        self.run_import()

        self.assertTrue(
            os.path.isfile(
                os.path.join(self.library, "old-folder", "site", "meta.json")
            )
        )
        self.assertFalse(os.path.exists(self.library_folder()))
        self.assertEqual(NovelFromSource.objects.get().novel, novel)

    def test_skips_when_novel_already_has_a_source_from_that_site(self) -> None:
        novel = Novel.objects.create(
            slug="story-title", novel_path=novel_folder_name(TITLE)
        )
        NovelFromSource.objects.create(
            novel=novel,
            external_source=ExternalSource.objects.create(source_name="site"),
            title="Old",
            source_url="http://old/1",
            source_folder="site",
        )
        folder = self.make_source()
        out = self.run_import()

        self.assertIn("novel already has a source from site", out)
        self.assertTrue(os.path.isfile(os.path.join(folder, "meta.json")))
        self.assertFalse(os.path.exists(self.library_folder()))
        self.assertEqual(NovelFromSource.objects.count(), 1)

    def test_failed_move_puts_folder_back_and_writes_no_rows(self) -> None:
        folder = self.make_source()
        out = self.run_failing_import("move")

        self.assertIn("disk full", out)
        # Junk was deleted before the import and is not restored.
        self.assertTrue(os.path.isfile(os.path.join(folder, "meta.json")))
        self.assertTrue(os.path.isdir(os.path.join(folder, "json")))
        self.assertEqual(os.listdir(self.library), [])
        self.assertFalse(NovelFromSource.objects.exists())
        self.assertFalse(Novel.objects.exists())

    def test_failed_copy_removes_library_copy_and_keeps_original(self) -> None:
        folder = self.make_source()
        out = self.run_failing_import("copy")

        self.assertIn("1 failed", out)
        self.assertTrue(os.path.isdir(os.path.join(folder, "audio")))
        self.assertEqual(os.listdir(self.library), [])
        self.assertFalse(NovelFromSource.objects.exists())
        self.assertFalse(Novel.objects.exists())

    def test_foreign_target_appearing_before_the_rename_is_left_alone_on_move(
        self,
    ) -> None:
        folder = self.run_with_foreign_target("move")
        self.assertTrue(os.path.isfile(os.path.join(folder, "meta.json")))

    def test_foreign_target_appearing_before_the_rename_is_left_alone_on_copy(
        self,
    ) -> None:
        folder = self.run_with_foreign_target("copy")
        self.assertTrue(os.path.isdir(os.path.join(folder, "audio")))

    def test_dry_run_changes_nothing(self) -> None:
        folder = self.make_source()
        out = self.run_import("--dry-run")

        self.assertIn(f"would import {TITLE} -> {self.library_folder()}", out)
        self.assertIn(
            "would delete: .lncrawl.lock, audio, cover.min.webp, cover.url, overview.jpg",
            out,
        )
        self.assertTrue(os.path.isdir(os.path.join(folder, "audio")))
        self.assertTrue(os.path.isfile(os.path.join(folder, "meta.json")))
        self.assertEqual(os.listdir(self.library), [])
        self.assertFalse(NovelFromSource.objects.exists())

    def test_dry_run_copy_reports_what_the_copy_omits(self) -> None:
        self.make_source()
        out = self.run_import("--dry-run", "--action", "copy")

        self.assertIn(
            "library copy omits: .lncrawl.lock, audio, cover.min.webp, cover.url, overview.jpg",
            out,
        )
        self.assertEqual(os.listdir(self.library), [])

    def test_import_does_not_run_the_prune(self) -> None:
        """The import no longer prunes; an empty source a prune would delete survives."""
        with patch.object(
            PruneCommand, "handle", side_effect=AssertionError("pruned after import")
        ):
            self.make_source()
            self.run_import()

        self.assertEqual(NovelFromSource.objects.count(), 1)

    def test_a_failed_import_leaves_nothing_behind(self) -> None:
        """The import is one transaction, so a failure rolls back the metadata too."""
        folder = os.path.join(self.imports, "wrong-name", "site")
        write_meta(
            folder, v3_record([entry(1, body_file="json/00001.json", word_count=401)])
        )
        write_chapter(folder, 1)

        with patch(
            "lncrawler_api.services.importer._write_chapters",
            side_effect=RuntimeError("boom"),
        ):
            out = self.run_import()

        self.assertIn("boom", out)
        self.assertFalse(NovelFromSource.objects.exists())
        self.assertFalse(Novel.objects.exists())

    def test_a_failed_import_rolls_back_without_an_outer_transaction(self) -> None:
        """The path this covers: the downloader calls `from_meta_json` with no atomic of its own.

        `run_import` wraps the import in a transaction of its own, which would hide a missing
        `atomic()` in the importer; the job path (`downloader_service._import_novel_to_database`)
        does not, so a kill between the metadata write and the chapters must leave nothing.
        """
        folder = os.path.join(self.imports, "wrong-name", "site")
        write_meta(
            folder, v3_record([entry(1, body_file="json/00001.json", word_count=401)])
        )
        write_chapter(folder, 1)

        with (
            patch(
                "lncrawler_api.services.importer._write_chapters",
                side_effect=RuntimeError("boom"),
            ),
            self.assertRaises(RuntimeError),
        ):
            NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertFalse(NovelFromSource.objects.exists())
        self.assertFalse(Novel.objects.exists())
        self.assertFalse(Chapter.objects.exists())


def _write(path: str, data: bytes = b"") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


class ImportHasContentStreamTests(ImportFolderTestCase):
    """``has_content`` when meta.json does not decide it: one streamed read of json.7z."""

    def make_source(self) -> str:
        # No word_count and no fingerprint: the record decides nothing about
        # has_content, so only the streamed body read can.
        folder = os.path.join(self.imports, "wrong-name", "site")
        entries = [entry(n, body_file=f"json/{n:05}.json") for n in (1, 2)]
        write_meta(folder, v3_record(entries))
        for number in (1, 2):
            write_chapter(folder, number)
        return folder

    def archive(self, folder: str, store: bool = False) -> None:
        """Pack the loose ``json/`` into a real ``json.7z`` and drop the folder."""
        command = ["7z", "a", "-bso0", "json.7z", "json"]
        if store:
            # -mx=0 keeps the members verbatim, so a test can corrupt one in place.
            command.append("-mx=0")
        subprocess.run(command, cwd=folder, check=True, capture_output=True)
        shutil.rmtree(os.path.join(folder, "json"))

    def corrupt_one_member(self, folder: str) -> None:
        archive = os.path.join(folder, "json.7z")
        with open(archive, "rb") as handle:
            data = handle.read()
        # The last member: the earlier bodies read fine and must still be discarded.
        offset = data.rindex(b"word")
        with open(archive, "wb") as handle:
            handle.write(data[:offset] + b"X" + data[offset + 1 :])

    def test_a_placeholder_meta_reads_archived_bodies_in_one_stream(self) -> None:
        folder = self.make_source()
        self.archive(folder)

        with (
            patch.object(
                chapter_utils,
                "iter_source_chapters",
                wraps=chapter_utils.iter_source_chapters,
            ) as stream,
            patch.object(
                chapter_utils,
                "get_chapter",
                side_effect=AssertionError("one read per chapter"),
            ),
        ):
            self.run_import()

        source = NovelFromSource.objects.get()
        self.assertEqual(source.chapters.count(), 2)
        self.assertEqual(source.chapters.filter(has_content=True).count(), 2)
        self.assertEqual(stream.call_count, 1)

    def test_a_corrupt_archive_imports_with_no_content(self) -> None:
        folder = self.make_source()
        self.archive(folder, store=True)
        self.corrupt_one_member(folder)

        with self.assertLogs("lncrawler_api", "ERROR") as caught:
            self.run_import()

        self.assertEqual(len(caught.records), 1)

        source = NovelFromSource.objects.get()
        self.assertEqual(source.chapters.count(), 2)
        self.assertEqual(source.chapters.filter(has_content=True).count(), 0)

    def test_a_locked_source_imports_with_no_content_instead_of_failing(self) -> None:
        folder = self.make_source()
        self.archive(folder)

        # The import folder is moved before it is read, and the move drops the lock file, so a
        # lock held here would not be contended: the busy source is stated directly.
        with (
            patch.object(
                chapter_utils,
                "iter_source_chapters",
                side_effect=chapter_utils.SourceLockTimeout("no lock"),
            ),
            self.assertLogs("lncrawler_api", "WARNING") as caught,
        ):
            out = self.run_import()

        self.assertIn("source busy", "\n".join(caught.output))
        self.assertIn("1 imported", out)
        # The bodies were skipped (the lock never came), but the import is not a failure.
        source = NovelFromSource.objects.get()
        self.assertEqual(source.chapters.count(), 2)
        # New rows keep the column's default: nothing was read, so nothing says "content".
        self.assertEqual(source.chapters.filter(has_content=True).count(), 0)

    def test_a_failed_body_read_keeps_the_stored_has_content(self) -> None:
        """S7: "could not read" is not "no body" — the flags of an existing source stand."""
        folder = self.make_source()
        self.archive(folder)
        path = os.path.join(folder, "meta.json")
        source = NovelFromSource.from_meta_json(path)
        self.assertEqual(source.chapters.filter(has_content=True).count(), 2)

        with (
            chapter_utils.source_lock(folder),
            patch.object(chapter_utils, "SOURCE_LOCK_TIMEOUT", 0.1),
            self.assertLogs("lncrawler_api", "WARNING") as caught,
        ):
            again = NovelFromSource.from_meta_json(path)

        self.assertIn("source busy", "\n".join(caught.output))
        self.assertEqual(
            list(again.chapters.values_list("has_content", flat=True)), [True, True]
        )

    def test_a_v3_record_that_counted_a_body_reads_nothing(self) -> None:
        folder = self.source_dir(site="site.test")
        chapters = [
            v3_chapter(
                n,
                body_file=write_body(folder, key_body_name(f"/ch{n}"), f"body-{n}"),
                word_count=401,
            )
            for n in (1, 2)
        ]
        write_meta(folder, v3_record(chapters))

        with patch.object(
            chapter_utils,
            "iter_source_chapters",
            side_effect=AssertionError("read a body"),
        ):
            source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(source.chapters.filter(has_content=True).count(), 2)

    def test_a_v3_record_that_states_no_count_reads_the_key_named_body(self) -> None:
        folder = self.source_dir(site="site.test")
        names = {
            n: write_body(folder, key_body_name(f"/ch{n}"), f"body-{n}") for n in (1, 2)
        }
        chapters = [v3_chapter(n, body_file=names[n]) for n in (1, 2)]
        write_meta(folder, v3_record(chapters))

        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(source.chapters.filter(has_content=True).count(), 2)
        for chapter in source.chapters.all():
            self.assertIn(f"body-{chapter.chapter_id}", chapter.body)


class ImportFormatTests(ImportFolderTestCase):
    """A v3 record through `read_record`: the rows and columns the record states."""

    def test_a_records_metadata_and_chapters_import(self) -> None:
        chapters = [
            entry(1, body_file="json/00001.json", word_count=120, volume=1),
            entry(2, body_file="json/00002.json", volume=1),
        ]
        source = self.import_meta(
            v3_record(
                chapters,
                authors=["A. Author"],
                tags=["Dragons", "Fantasy"],
                alternative_titles=["Alt"],
                groups=["Team"],
                editors=["E. Ditor"],
                edition="Web Novel",
                language="en",
                translation_status="Completed",
                volumes=[{"id": 1, "number": 1, "title": "Volume 1"}],
            )
        )

        self.assertEqual(source.title, TITLE)
        self.assertEqual(source.status, "Completed")
        self.assertEqual(source.translation_status, "Completed")
        self.assertEqual(source.edition, "Web Novel")
        self.assertEqual(source.model_version, 3)
        self.assertEqual(
            sorted(source.authors.values_list("name", flat=True)), ["A. Author"]
        )
        self.assertEqual(
            sorted(source.editors.values_list("name", flat=True)), ["E. Ditor"]
        )
        self.assertEqual(
            sorted(source.translators.values_list("name", flat=True)), ["Team"]
        )
        self.assertEqual(
            sorted(source.tags.values_list("name", flat=True)), ["Dragons", "Fantasy"]
        )
        self.assertEqual(
            sorted(source.alternative_titles.values_list("name", flat=True)), ["Alt"]
        )
        self.assertEqual(
            sorted(
                source.chapters.values_list(
                    "chapter_id", "url", "body_ref", "word_count"
                )
            ),
            [
                (1, f"{URL}/1", "json/00001.json", 120),
                (2, f"{URL}/2", "json/00002.json", None),
            ],
        )
        self.assertEqual(source.chapters.get(chapter_id=2).volume_title, "Volume 1")
        self.assertEqual(source.chapters.get(chapter_id=1).volume, 1)

    def test_a_v3_record_imports_its_metadata_and_chapters(self) -> None:
        folder = self.source_dir(site="site.test")
        names = {
            n: write_body(folder, key_body_name(f"/ch{n}"), f"body-{n}") for n in (1, 2)
        }
        chapters = [
            v3_chapter(
                1, number="1", number_source="site", body_file=names[1], word_count=401
            ),
            v3_chapter(
                2,
                number="2.5",
                number_source="parsed",
                body_file=names[2],
                word_count=401,
                kind="side",
            ),
        ]
        write_meta(
            folder,
            v3_record(
                chapters,
                authors=["A. Author"],
                source_key="site.test",
                tags=["Dragons"],
                genres=["Fantasy"],
                work_type="web_novel",
                translation_type="fan_tl",
                age_rating="r18",
                year=2020,
                source_rating="4.50",
                source_views=123,
                edition="Web Novel",
                editors=["E. Ditor"],
                groups=["Team"],
            ),
        )

        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(source.external_source.source_name, "site.test")
        self.assertEqual(source.external_source.key, "site.test")
        self.assertEqual(source.work_type, "web_novel")
        self.assertEqual(source.translation_type, "fan_tl")
        self.assertEqual(source.age_rating, "r18")
        self.assertTrue(source.adult_from_source)
        self.assertEqual(source.year, 2020)
        self.assertEqual(str(source.source_rating), "4.50")
        self.assertEqual(source.source_views, 123)
        self.assertEqual(source.edition, "Web Novel")
        self.assertEqual(
            sorted(source.editors.values_list("name", flat=True)), ["E. Ditor"]
        )
        self.assertEqual(
            sorted(source.translators.values_list("name", flat=True)), ["Team"]
        )
        # Genres are tags too: every record name is a tag, and the genre-box subset
        # is linked as genres (genres ⊆ tags).
        self.assertEqual(
            sorted(source.tags.values_list("name", flat=True)), ["Dragons", "Fantasy"]
        )
        self.assertEqual(
            sorted(source.genres.values_list("name", flat=True)), ["Fantasy"]
        )
        rows = {
            chapter.chapter_id: chapter
            for chapter in source.chapters.select_related().all()
        }
        self.assertEqual(rows[1].body_ref, names[1])
        self.assertEqual(rows[1].number_source, Chapter.NUMBER_SOURCE_SITE)
        self.assertEqual(rows[2].number, 2.5)
        self.assertEqual(rows[2].kind, 1)
        self.assertTrue(rows[1].has_content)

    def test_an_on_hiatus_status_stays_on_hiatus(self) -> None:
        source = self.import_meta(v3_record([entry(1)], translation_status="On Hiatus"))

        self.assertEqual(source.status, "On Hiatus")
        self.assertEqual(source.translation_status, "On Hiatus")

    def test_the_volume_fields_the_record_does_not_carry_are_derived(self) -> None:
        meta = v3_record(
            [entry(1, volume=7), entry(2, volume=7)],
            volumes=[{"id": 7, "number": 7, "title": "Book Seven"}],
        )
        source = self.import_meta(meta)

        volume = source.volumes.get()
        self.assertEqual(volume.volume_id, 7)
        self.assertEqual(volume.title, "Book Seven")
        self.assertEqual(
            (volume.start_chapter, volume.final_chapter, volume.chapter_count),
            (1, 2, 2),
        )


class ImportDeltaTests(ImportFolderTestCase):
    """Only the chapters that changed are written."""

    def test_a_position_named_import_that_changes_nothing_writes_no_chapter(
        self,
    ) -> None:
        entries = [
            entry(n, body_file=f"json/{n:05}.json", word_count=401) for n in (1, 2, 3)
        ]
        self.import_meta(v3_record(entries))

        with CaptureQueriesContext(connection) as queries:
            self.import_meta(v3_record(entries))

        self.assertEqual(chapter_writes(queries), [])

    def test_a_v3_import_that_changes_nothing_writes_no_chapter(self) -> None:
        folder = self.source_dir(site="site.test")
        names = {
            n: write_body(folder, key_body_name(f"/ch{n}"), f"body-{n}")
            for n in (1, 2, 3)
        }
        chapters = [
            v3_chapter(n, body_file=names[n], word_count=401) for n in (1, 2, 3)
        ]
        write_meta(folder, v3_record(chapters))
        NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        with CaptureQueriesContext(connection) as queries:
            NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(chapter_writes(queries), [])

    def test_inserting_a_chapter_writes_the_new_row_and_only_the_renumbered_tail(
        self,
    ) -> None:
        entries = [
            entry(n, body_file=f"json/{n:05}.json", word_count=401) for n in (1, 2, 3)
        ]
        self.import_meta(v3_record(entries))

        # The site inserts a chapter at position 2: the crawler renumbers the tail and keeps
        # every chapter's own key, url and title (the bodies are position-named, so a moved
        # chapter's body_file follows its new position), so the tail differs only in the
        # position it now holds and in the body file its new id names.
        inserted = [
            entry(1, body_file="json/00001.json", word_count=401),
            entry(
                2,
                key="/new",
                url=f"{URL}/new",
                title="Chapter New",
                body_file="json/00002.json",
                word_count=401,
            ),
            entry(
                3,
                key="/ch2",
                url=f"{URL}/2",
                title="Chapter 2",
                body_file="json/00003.json",
                word_count=401,
            ),
            entry(
                4,
                key="/ch3",
                url=f"{URL}/3",
                title="Chapter 3",
                body_file="json/00004.json",
                word_count=401,
            ),
        ]
        with CaptureQueriesContext(connection) as queries:
            source = self.import_meta(v3_record(inserted))

        writes = chapter_writes(queries)
        inserts = [sql for sql in writes if sql.startswith("INSERT")]
        updates = [sql for sql in writes if sql.startswith("UPDATE")]
        self.assertEqual(len(inserts), 1)
        self.assertEqual(len(updates), 1)
        # The tail differs in the position it now holds and in the body file its new id names
        # and in nothing else.
        self.assertEqual(chapter_update_fields(updates[0]), ["body_ref", "chapter_id"])
        self.assertEqual(
            sorted(source.chapters.values_list("chapter_id", "url")),
            [(1, f"{URL}/1"), (2, f"{URL}/new"), (3, f"{URL}/2"), (4, f"{URL}/3")],
        )

    def test_a_v3_insert_only_rewrites_the_renumbered_tail(self) -> None:
        folder = self.source_dir(site="site.test")
        names = {
            n: write_body(folder, key_body_name(f"/ch{n}"), f"body-{n}")
            for n in (1, 2, 3)
        }
        chapters = [
            v3_chapter(n, body_file=names[n], word_count=401) for n in (1, 2, 3)
        ]
        write_meta(folder, v3_record(chapters))
        NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        # A chapter inserted in the middle: the two after it move down one position.
        new_name = write_body(folder, key_body_name("/new"), "body-new")
        inserted = [
            v3_chapter(1, body_file=names[1], word_count=401),
            v3_chapter(
                2,
                key="/new",
                url=f"{URL}/new",
                title="Chapter New",
                body_file=new_name,
                word_count=401,
            ),
            v3_chapter(
                3,
                key="/ch2",
                url=f"{URL}/2",
                title="Chapter 2",
                body_file=names[2],
                word_count=401,
            ),
            v3_chapter(
                4,
                key="/ch3",
                url=f"{URL}/3",
                title="Chapter 3",
                body_file=names[3],
                word_count=401,
            ),
        ]
        write_meta(folder, v3_record(inserted))
        with CaptureQueriesContext(connection) as queries:
            source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        writes = chapter_writes(queries)
        self.assertEqual(len([sql for sql in writes if sql.startswith("INSERT")]), 1)
        updates = [sql for sql in writes if sql.startswith("UPDATE")]
        self.assertEqual(len(updates), 1)
        self.assertEqual(chapter_update_fields(updates[0]), ["chapter_id"])
        self.assertEqual(
            list(source.chapters.values_list("chapter_id", "key")),
            [(1, "/ch1"), (2, "/new"), (3, "/ch2"), (4, "/ch3")],
        )

    def test_a_renumbering_keeps_the_word_count(self) -> None:
        """The count describes the body, which no longer moves with the position."""
        folder = self.source_dir(site="site.test")
        names = {
            n: write_body(folder, key_body_name(f"/ch{n}"), f"body-{n}")
            for n in (1, 2, 3)
        }
        counted = [v3_chapter(n, body_file=names[n], word_count=401) for n in (1, 2, 3)]
        write_meta(folder, v3_record(counted))
        NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        # A chapter is inserted in front and the crawl states no count: only the position moved.
        new_name = write_body(folder, key_body_name("/new"), "body-new")
        write_meta(
            folder,
            v3_record(
                [
                    v3_chapter(
                        1,
                        key="/new",
                        url=f"{URL}/new",
                        title="Chapter New",
                        body_file=new_name,
                    ),
                    v3_chapter(
                        2,
                        key="/ch1",
                        url=f"{URL}/1",
                        title="Chapter 1",
                        body_file=names[1],
                    ),
                    v3_chapter(
                        3,
                        key="/ch2",
                        url=f"{URL}/2",
                        title="Chapter 2",
                        body_file=names[2],
                    ),
                    v3_chapter(
                        4,
                        key="/ch3",
                        url=f"{URL}/3",
                        title="Chapter 3",
                        body_file=names[3],
                    ),
                ]
            ),
        )
        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(
            list(source.chapters.values_list("chapter_id", "word_count")),
            [(1, None), (2, 401), (3, 401), (4, 401)],
        )


class ImportRenumberBodyTests(ImportFolderTestCase):
    """A renumbered position-named row carries the correct ``body_ref`` and reads its body."""

    def test_a_renumbered_position_named_row_keeps_reading_its_own_body(self) -> None:
        folder = self.source_dir(site="site.test")
        names = {
            n: write_body(folder, f"json/{n:05}.json", f"body-{n}") for n in (1, 2, 3)
        }
        write_meta(
            folder,
            v3_record([entry(n, body_file=f"json/{n:05}.json") for n in (1, 2, 3)]),
        )
        NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        # The site prepends a chapter: every old chapter's file is renamed by its new position.
        write_meta(
            folder,
            v3_record(
                [
                    entry(
                        1,
                        key="/new",
                        url=f"{URL}/new",
                        title="Chapter New",
                        body_file="json/00001.json",
                    ),
                    entry(
                        2,
                        key="/ch1",
                        url=f"{URL}/1",
                        title="Chapter 1",
                        body_file="json/00002.json",
                    ),
                    entry(
                        3,
                        key="/ch2",
                        url=f"{URL}/2",
                        title="Chapter 2",
                        body_file="json/00003.json",
                    ),
                    entry(
                        4,
                        key="/ch3",
                        url=f"{URL}/3",
                        title="Chapter 3",
                        body_file="json/00004.json",
                    ),
                ]
            ),
        )
        moved = {2: names[1], 3: names[2], 4: names[3]}
        for position, old_name in sorted(moved.items(), reverse=True):
            os.replace(
                os.path.join(folder, old_name),
                os.path.join(folder, f"json/{position:05}.json"),
            )
        write_body(folder, "json/00001.json", "body-new")

        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        chapter = source.chapters.get(url=f"{URL}/1")
        self.assertEqual(chapter.chapter_id, 2)
        self.assertEqual(chapter.body_ref, "json/00002.json")
        self.assertEqual(chapter_access.body_path(chapter), "json/00002.json")
        self.assertIn("body-1", chapter.body)

    def test_a_position_named_row_matched_by_key_takes_the_key_named_body(self) -> None:
        """The stored row points at a position file; the crawl renamed the body by key."""
        folder = self.source_dir(site="site.test")
        write_body(folder, "json/00001.json", "body-v2")
        write_meta(
            folder,
            v3_record(
                [
                    entry(
                        1,
                        key="/ch1",
                        url="http://site.test/ch1",
                        body_file="json/00001.json",
                    )
                ]
            ),
        )
        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))
        self.assertEqual(source.chapters.get().body_ref, "json/00001.json")

        name = write_body(folder, key_body_name("/ch1"), "body-v3")
        write_meta(
            folder,
            v3_record(
                [
                    v3_chapter(
                        1,
                        key="/ch1",
                        url="http://site.test/ch1",
                        body_file=name,
                        word_count=401,
                    )
                ],
                url=URL,
            ),
        )
        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        chapter = source.chapters.get()
        self.assertEqual(chapter.chapter_id, 1)
        self.assertEqual(chapter.key, "/ch1")
        self.assertEqual(chapter.body_ref, name)
        self.assertIn("body-v3", chapter.body)

    def test_an_unsafe_body_name_is_not_written(self) -> None:
        folder = self.source_dir(site="site.test")
        name = write_body(folder, key_body_name("/ch1"), "body-1")
        write_meta(folder, v3_record([v3_chapter(1, body_file=name, word_count=401)]))
        NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        for bad in ("../../etc/passwd", "/etc/passwd", "-o.json"):
            with self.subTest(body_file=bad):
                write_meta(
                    folder, v3_record([v3_chapter(1, body_file=bad, word_count=401)])
                )
                with self.assertLogs("lncrawler_api", "ERROR"):
                    NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))
                # Refused: the row keeps the body it already pointed at.
                self.assertEqual(
                    NovelFromSource.objects.get().chapters.get().body_ref, name
                )

                # A refused name is not read either, so it cannot say the body is empty: the
                # stored has_content (and word_count) stand when the record states no count.
                write_meta(folder, v3_record([v3_chapter(1, body_file=bad)]))
                with self.assertLogs("lncrawler_api", "ERROR"):
                    NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))
                chapter = NovelFromSource.objects.get().chapters.get()
                self.assertEqual(chapter.body_ref, name)
                self.assertTrue(chapter.has_content)
                self.assertEqual(chapter.word_count, 401)


class ImportAnomalyTests(ImportFolderTestCase):
    """The guard skips the import, keeps the data, and records the failure kind."""

    def setUp(self) -> None:
        super().setUp()
        self.external = None

    def import_with_counted_bodies(
        self, count: int, word_count: int = 1000, rate_limited: bool = False
    ) -> NovelFromSource:
        chapters = [v3_chapter(n, word_count=word_count) for n in range(1, count + 1)]
        meta = v3_record(
            chapters, crawl={"completed": True, "rate_limited": rate_limited}
        )
        return self.import_meta(meta)

    def test_an_empty_table_of_contents_is_skipped_and_the_data_kept(self) -> None:
        source = self.import_with_counted_bodies(3)
        before = list(source.chapters.values_list("pk", "chapter_id", "title"))

        path = write_meta(
            self.source_dir(site="site.test"), v3_record([], crawl={"completed": True})
        )
        with self.assertRaises(ImportSkipped):
            NovelFromSource.from_meta_json(path)

        source.refresh_from_db()
        self.assertEqual(
            list(source.chapters.values_list("pk", "chapter_id", "title")), before
        )
        external = source.external_source
        self.assertEqual(external.consecutive_failures, 1)
        self.assertEqual(external.last_failure_kind, "anomaly")
        self.assertIsNotNone(external.failing_since)

    def test_a_source_of_twenty_chapters_coming_back_with_under_half_is_skipped(
        self,
    ) -> None:
        source = self.import_with_counted_bodies(20)

        path = write_meta(
            self.source_dir(site="site.test"),
            v3_record([v3_chapter(n, word_count=1000) for n in range(1, 10)]),
        )
        with self.assertRaises(ImportSkipped):
            NovelFromSource.from_meta_json(path)
        self.assertEqual(source.chapters.count(), 20)

        # Exactly half is not "fewer than half": it imports.
        write_meta(
            self.source_dir(site="site.test"),
            v3_record([v3_chapter(n, word_count=1000) for n in range(1, 11)]),
        )
        NovelFromSource.from_meta_json(path)
        source.refresh_from_db()
        self.assertEqual(source.chapters_count, 10)

    def test_a_collapsed_word_count_is_skipped(self) -> None:
        source = self.import_with_counted_bodies(5, word_count=1000)
        Chapter.objects.filter(novel_from_source=source).update(word_count=1000)

        path = write_meta(
            self.source_dir(site="site.test"),
            v3_record([v3_chapter(n, word_count=100) for n in range(1, 6)]),
        )
        with self.assertRaises(ImportSkipped):
            NovelFromSource.from_meta_json(path)
        self.assertEqual(source.chapters.count(), 5)

        # The threshold is 30 %: 400 words is above it.
        write_meta(
            self.source_dir(site="site.test"),
            v3_record([v3_chapter(n, word_count=400) for n in range(1, 6)]),
        )
        NovelFromSource.from_meta_json(path)
        self.assertEqual(
            list(
                NovelFromSource.objects.get().chapters.values_list(
                    "word_count", flat=True
                )
            ),
            [400] * 5,
        )

    def test_a_rate_limited_crawl_stands_the_guard_down(self) -> None:
        source = self.import_with_counted_bodies(5, word_count=1000)

        path = write_meta(
            self.source_dir(site="site.test"),
            v3_record(
                [v3_chapter(n, word_count=100) for n in range(1, 6)],
                crawl={"completed": True, "rate_limited": True},
            ),
        )
        NovelFromSource.from_meta_json(path)

        self.assertEqual(
            list(source.chapters.values_list("word_count", flat=True)), [100] * 5
        )

    def test_the_word_rule_needs_five_counted_chapters_on_each_side(self) -> None:
        source = self.import_with_counted_bodies(4, word_count=1000)

        path = write_meta(
            self.source_dir(site="site.test"),
            v3_record([v3_chapter(n, word_count=10) for n in range(1, 5)]),
        )
        NovelFromSource.from_meta_json(path)

        self.assertEqual(
            list(source.chapters.values_list("word_count", flat=True)), [10] * 4
        )

    def keep_orphans(self, source: NovelFromSource, start: int, count: int) -> None:
        """Rows no crawl lists any more, each with a comment: user data keeps them."""
        for position in range(start, start + count):
            row = Chapter.objects.create(
                novel_from_source=source,
                chapter_id=position,
                url=f"{URL}/orphan-{position}",
                title=f"Orphan {position}",
                word_count=1000,
                has_content=True,
            )
            Comment.objects.create(
                chapter=row, author_name="reader", message="I read this"
            )

    def test_a_first_import_is_never_guarded(self) -> None:
        source = self.import_meta(v3_record([], crawl={"completed": True}))

        self.assertEqual(source.chapters.count(), 0)
        self.assertEqual(source.external_source.consecutive_failures, 0)

    def test_a_kept_orphan_does_not_shrink_the_denominator(self) -> None:
        """Both ratios count the rows the previous table of contents described.

        The source holds 30 rows: the 20 a crawl listed, plus 10 orphans kept for the comments
        on them. Counting every row (30) skipped a table of contents of 14 (14 < 15) and would
        skip it on every later crawl for good, silently; 14 against the 20 described is fine.
        """
        source = self.import_with_counted_bodies(20)
        self.keep_orphans(source, 21, 10)
        self.assertEqual(Chapter.objects.filter(novel_from_source=source).count(), 30)

        path = write_meta(
            self.source_dir(site="site.test"),
            v3_record([v3_chapter(n, word_count=1000) for n in range(1, 15)]),
        )
        NovelFromSource.from_meta_json(path)
        source.refresh_from_db()
        # 14 chapters and the 10 orphans: the six rows the site dropped were deleted.
        self.assertEqual(Chapter.objects.filter(novel_from_source=source).count(), 24)

        # The same table of contents again: the kept orphans are still there, still not counted.
        NovelFromSource.from_meta_json(path)
        self.assertEqual(Chapter.objects.filter(novel_from_source=source).count(), 24)

        # And the rule still fires: 9 is under half of the 20 a fresh source's crawl described.
        other = self.import_meta(
            v3_record([v3_chapter(n, word_count=1000) for n in range(1, 21)]),
            novel="other-story",
            site="other.test",
        )
        self.keep_orphans(other, 21, 10)
        other_path = write_meta(
            self.source_dir(novel="other-story", site="other.test"),
            v3_record([v3_chapter(n, word_count=1000) for n in range(1, 10)]),
        )
        with self.assertRaises(ImportSkipped):
            NovelFromSource.from_meta_json(other_path)
        self.assertEqual(Chapter.objects.filter(novel_from_source=other).count(), 30)


class ImportFencingTests(ImportFolderTestCase):
    """The importer locks the Job row and aborts when its attempt changed."""

    def make_job(self, attempt: int = 1) -> Job:
        return Job.objects.create(
            status=Job.STATUS_DOWNLOADING,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            attempt=attempt,
        )

    def test_a_job_that_lost_its_attempt_imports_nothing(self) -> None:
        job = self.make_job()
        path = write_meta(self.source_dir(site="site.test"), v3_record([entry(1)]))
        Job.objects.filter(pk=job.pk).update(attempt=2)

        with self.assertRaises(ImportAborted):
            NovelFromSource.from_meta_json(path, job=job)

        self.assertFalse(NovelFromSource.objects.exists())
        self.assertFalse(Novel.objects.exists())
        self.assertFalse(Chapter.objects.exists())

    def test_the_owning_attempt_imports(self) -> None:
        job = self.make_job()
        path = write_meta(self.source_dir(site="site.test"), v3_record([entry(1)]))

        source = NovelFromSource.from_meta_json(path, job=job)

        self.assertEqual(source.chapters.count(), 1)

    def test_a_vanished_job_aborts(self) -> None:
        job = self.make_job()
        path = write_meta(self.source_dir(site="site.test"), v3_record([entry(1)]))
        Job.objects.filter(pk=job.pk).delete()

        with self.assertRaises(ImportAborted):
            NovelFromSource.from_meta_json(path, job=job)
        self.assertFalse(NovelFromSource.objects.exists())


class ImportFingerprintTests(ImportFolderTestCase):
    """A fingerprint is inserted, kept, upserted or deleted with the body it describes."""

    def v3_with_fingerprint(
        self, number: int, key: str, body: str, words: int = 401
    ) -> tuple[str, tuple[int, int]]:
        folder = self.source_dir(site="site.test")
        name = write_body(folder, key_body_name(key), body)
        fp = fingerprint(f"{body} " + "word " * words)
        self.assertIsNotNone(fp)
        assert fp is not None
        chapter = v3_chapter(
            number,
            key=key,
            body_file=name,
            word_count=words + 1,
            fingerprint=fp[0],
            norm_length=fp[1],
        )
        path = write_meta(folder, v3_record([chapter]))
        return path, fp

    def test_a_new_chapter_gets_a_fingerprint(self) -> None:
        path, fp = self.v3_with_fingerprint(1, "/ch1", "alpha")
        source = NovelFromSource.from_meta_json(path)

        stored = ChapterFingerprint.objects.get(chapter__novel_from_source=source)
        self.assertEqual(stored.fingerprint, to_signed(fp[0]))
        self.assertEqual(stored.norm_length, fp[1])

    def test_an_unchanged_body_keeps_its_fingerprint(self) -> None:
        path, fp = self.v3_with_fingerprint(1, "/ch1", "alpha")
        NovelFromSource.from_meta_json(path)

        with CaptureQueriesContext(connection) as queries:
            NovelFromSource.from_meta_json(path)

        self.assertEqual(fingerprint_writes(queries), [])
        self.assertEqual(ChapterFingerprint.objects.get().fingerprint, to_signed(fp[0]))

    def test_a_changed_body_upserts_the_fingerprint(self) -> None:
        path, _before = self.v3_with_fingerprint(1, "/ch1", "alpha")
        source = NovelFromSource.from_meta_json(path)
        pk = ChapterFingerprint.objects.get().pk

        path, after = self.v3_with_fingerprint(1, "/ch1", "beta")
        NovelFromSource.from_meta_json(path)

        row = ChapterFingerprint.objects.get(chapter__novel_from_source=source)
        self.assertEqual(row.pk, pk)
        self.assertEqual(row.fingerprint, to_signed(after[0]))

    def test_a_chapter_that_is_no_longer_eligible_loses_its_fingerprint(self) -> None:
        path, _fp = self.v3_with_fingerprint(1, "/ch1", "alpha")
        source = NovelFromSource.from_meta_json(path)
        self.assertTrue(ChapterFingerprint.objects.exists())

        # The crawl came back with a short body: no fingerprint, no norm_length.
        folder = self.source_dir(site="site.test")
        name = write_body(folder, key_body_name("/ch1"), "tiny")
        write_meta(
            folder, v3_record([v3_chapter(1, key="/ch1", body_file=name, word_count=3)])
        )

        NovelFromSource.from_meta_json(path)

        self.assertFalse(ChapterFingerprint.objects.exists())
        self.assertEqual(source.chapters.get().has_content, True)

    def test_a_renumbering_does_not_touch_the_fingerprint(self) -> None:
        path, _fp = self.v3_with_fingerprint(1, "/ch1", "alpha")
        NovelFromSource.from_meta_json(path)

        folder = self.source_dir(site="site.test")
        name1 = write_body(folder, key_body_name("/ch0"), "new")
        name2 = write_body(folder, key_body_name("/ch1"), "alpha")
        fp = fingerprint("alpha " + "word " * 401)
        assert fp is not None
        write_meta(
            folder,
            v3_record(
                [
                    v3_chapter(1, key="/ch0", body_file=name1, word_count=402),
                    v3_chapter(
                        2,
                        key="/ch1",
                        body_file=name2,
                        word_count=402,
                        fingerprint=fp[0],
                        norm_length=fp[1],
                    ),
                ]
            ),
        )
        with CaptureQueriesContext(connection) as queries:
            source = NovelFromSource.from_meta_json(path)

        self.assertEqual(source.chapters.get(key="/ch1").chapter_id, 2)
        # The pk cannot show it: `ChapterFingerprint`'s pk *is* the chapter pk, so a delete and
        # an insert leave the same value. The statements are what says "untouched".
        self.assertEqual(fingerprint_writes(queries), [])


class ImportSourceLookupTests(ImportFolderTestCase):
    """A new v3 row looks its site up by key; an existing row keeps its own."""

    def test_a_v3_record_looks_its_site_up_by_key(self) -> None:
        folder = self.source_dir(site="www.site.test")
        write_meta(
            folder,
            v3_record(
                [v3_chapter(1)], url="https://site.test/story", source_key="site.test"
            ),
        )

        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(source.external_source.key, "site.test")
        self.assertEqual(source.external_source.source_name, "site.test")

    def test_a_new_v3_row_takes_the_site_that_already_carries_its_key(self) -> None:
        existing = ExternalSource.objects.create(
            source_name="Site Test", key="site.test"
        )
        folder = self.source_dir(site="site.test")
        write_meta(folder, v3_record([v3_chapter(1)], source_key="site.test"))

        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(source.external_source, existing)

    def test_an_existing_row_keeps_its_external_source(self) -> None:
        site = ExternalSource.objects.create(source_name="old-name")
        source = self.import_meta(v3_record([entry(1)]))
        source.external_source = site
        source.save(update_fields=["external_source"])

        # A v3 crawl of the same URL would look its site up by key; the row keeps its own.
        folder = self.source_dir(site="site.test")
        write_meta(folder, v3_record([v3_chapter(1)], source_key="site.test"))
        again = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(again.pk, source.pk)
        self.assertEqual(again.external_source, site)

    def test_a_v3_source_key_is_normalized(self) -> None:
        folder = self.source_dir(site="newsite")
        write_meta(folder, v3_record([v3_chapter(1)], source_key="WWW.Site.Test"))

        source = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(source.external_source.key, "site.test")


class ImportMatchFallbackTests(ImportFolderTestCase):
    """The two 1:1 fallbacks, which a v2 crawl reaches once its URLs change."""

    def v3_rows(
        self,
        position: int,
        title: str,
        url: str | None = None,
        body_file: str | None = None,
        key: str | None = None,
        **fields: Any,
    ) -> str:
        folder = self.source_dir(site="site.test")
        chapter = v3_chapter(
            position,
            key=key or f"/h{position}",
            title=title,
            url=url or f"{URL}/{position}",
            body_file=body_file,
            **fields,
        )
        path = write_meta(folder, v3_record([chapter]))
        return path

    def test_a_legacy_row_is_matched_by_fingerprint(self) -> None:
        """The crawler's key override changed, so only the body identifies the chapter."""
        source = self.import_meta(
            v3_record([v3_chapter(1, key="/old-key", word_count=500)])
        )
        row = source.chapters.get()
        fp = fingerprint("word " * 500)
        assert fp is not None
        ChapterFingerprint.objects.create(
            chapter=row, fingerprint=to_signed(fp[0]), norm_length=fp[1]
        )

        self.v3_rows(1, "Chapter 1", key="/new-key", number="1", number_source="site")
        # The record carries the same hash: it is the same body under a new key and title.
        folder = self.source_dir(site="site.test")
        meta = v3_record(
            [
                v3_chapter(
                    1,
                    key="/new-key",
                    title="Renamed",
                    number="1",
                    number_source="site",
                    fingerprint=fp[0],
                    norm_length=fp[1],
                ),
            ]
        )
        write_meta(folder, meta)
        again = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(again.pk, source.pk)
        self.assertEqual(again.chapters.count(), 1)
        self.assertEqual(again.chapters.get().key, "/new-key")
        self.assertEqual(ChapterFingerprint.objects.count(), 1)

    def test_a_legacy_row_is_matched_by_number_and_title(self) -> None:
        source = self.import_meta(
            v3_record(
                [
                    v3_chapter(
                        1,
                        key="/old",
                        number="1",
                        number_source="site",
                        title="Chapter One",
                        word_count=500,
                    )
                ]
            )
        )

        folder = self.source_dir(site="site.test")
        write_meta(
            folder,
            v3_record(
                [
                    v3_chapter(
                        1,
                        key="/new",
                        number="1",
                        number_source="site",
                        title="  chapter   ONE ",
                        word_count=500,
                    )
                ]
            ),
        )
        again = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        self.assertEqual(again.pk, source.pk)
        self.assertEqual(again.chapters.count(), 1)
        self.assertEqual(again.chapters.get().key, "/new")

    def test_a_shared_title_matches_nothing_when_the_number_is_missing(self) -> None:
        source = self.import_meta(
            v3_record([v3_chapter(1, key="/old", title="Prologue", word_count=500)])
        )

        folder = self.source_dir(site="site.test")
        write_meta(
            folder,
            v3_record([v3_chapter(1, key="/new", title="Prologue", word_count=500)]),
        )
        again = NovelFromSource.from_meta_json(os.path.join(folder, "meta.json"))

        # No number, no fingerprint, a different key: a new chapter, and the old row is stale at
        # the same position, so the two rows are one.
        self.assertEqual(again.pk, source.pk)
        self.assertEqual(again.chapters.count(), 1)
        self.assertEqual(again.chapters.get().key, "/new")


class ImportKeylessRowTests(ImportFolderTestCase):
    """A keyless row fills its key from its URL on the next crawl."""

    def test_a_keyless_row_fills_its_key_from_its_url(self) -> None:
        """The row is legacy-shaped (``key`` NULL) and the source defines no hook.

        The key is computed with ``lncrawl.core.keys.chapter_key`` alone, then written on
        the matched row and on an orphan the import keeps. A source that does define the
        hook is pinned by ``test_a_keyless_row_uses_the_sources_chapter_key_hook``.
        """
        folder = self.source_dir(site="site.test")
        chapters = [
            entry(1, key="/story/1", word_count=401),
            entry(2, key="/story/2", word_count=401),
        ]
        path = write_meta(folder, v3_record(chapters))
        source = NovelFromSource.from_meta_json(path)
        # Legacy-shaped rows: no key yet.
        Chapter.objects.filter(novel_from_source=source).update(key=None)
        Comment.objects.create(
            chapter=source.chapters.get(chapter_id=2),
            author_name="reader",
            message="keep me",
        )

        # The next crawl lists only chapter 1: it matches by its computed key, and
        # chapter 2, kept as an orphan by its comment, gets its key filled too.
        write_meta(folder, v3_record(chapters[:1]))
        again = NovelFromSource.from_meta_json(path)

        self.assertEqual(again.chapters.get(chapter_id=1).key, "/story/1")
        self.assertEqual(again.chapters.get(chapter_id=2).key, "/story/2")
        # The kept orphan is still a chapter row of the source.
        self.assertEqual(again.chapters.count(), 2)

    def test_a_keyless_row_uses_the_sources_chapter_key_hook(self) -> None:
        """A source overriding ``chapter_key`` keys its keyless rows with its own builder.

        The class is resolved through ``verify.sources.build_crawler_class`` (patched here,
        as the verify-live tests patch it) by the row's ``ExternalSource`` key; the incoming
        chapter carries the hooked key, so the row matches by key and keeps it.
        """

        class HookedCrawler:
            def chapter_key(self, url: str) -> str:
                return "id:" + url.rsplit("/", 1)[-1]

        folder = self.source_dir(site="site.test")
        path = write_meta(folder, v3_record([entry(1, key="/story/1", word_count=401)]))
        source = NovelFromSource.from_meta_json(path)
        Chapter.objects.filter(novel_from_source=source).update(key=None)

        write_meta(
            folder,
            v3_record([entry(1, key="id:1", word_count=401)]),
        )
        with patch.object(
            verify_sources,
            "build_crawler_class",
            lambda source, name=None: HookedCrawler,
        ):
            again = NovelFromSource.from_meta_json(path)

        self.assertEqual(again.pk, source.pk)
        self.assertEqual(again.chapters.count(), 1)
        self.assertEqual(again.chapters.get(chapter_id=1).key, "id:1")


class PruneSourceIdsTests(TestCase):
    def setUp(self) -> None:
        self.library = tempfile.mkdtemp(prefix="lncrawl-import-prune-")
        self.addCleanup(shutil.rmtree, self.library, True)
        override = override_settings(LNCRAWL_OUTPUT_PATH=self.library)
        override.enable()
        self.addCleanup(override.disable)
        registry = patch.object(
            PruneCommand, "_load_handled_sources", return_value=set()
        )
        registry.start()
        self.addCleanup(registry.stop)

    def empty_source(self, slug: str) -> NovelFromSource:
        """A source with no chapters and no folder on disk: phase 2 would delete it."""
        return NovelFromSource.objects.create(
            novel=bare_novel(slug, slug),
            external_source=ExternalSource.objects.create(source_name=f"{slug}-site"),
            title=slug,
            source_url=f"http://{slug}/1",
            source_folder="site",
        )

    def test_source_ids_examines_only_those_sources_and_ignores_age_cutoff(
        self,
    ) -> None:
        wanted = self.empty_source("wanted")
        self.empty_source("other")
        # Both novels are newer than the age cutoff, so a plain run examines neither.
        with patch.object(
            PruneCommand, "_delete_source_named", return_value=True
        ) as delete:
            call_command("prune_library", "--apply", stdout=StringIO())
            self.assertEqual(delete.call_count, 0)

            out = StringIO()
            call_command(
                "prune_library", "--apply", "--source-ids", str(wanted.pk), stdout=out
            )

        self.assertEqual(
            [call.args[0].pk for call in delete.call_args_list], [wanted.pk]
        )
        self.assertIn("1 candidate(s) examined", out.getvalue())

    def test_plain_run_still_applies_the_age_cutoff(self) -> None:
        old = self.empty_source("old")
        self.empty_source("fresh")
        Novel.objects.filter(pk=old.novel_id).update(
            created_at=timezone.now() - timedelta(days=30)
        )
        with patch.object(
            PruneCommand, "_delete_source_named", return_value=True
        ) as delete:
            call_command("prune_library", "--apply", stdout=StringIO())

        self.assertEqual([call.args[0].pk for call in delete.call_args_list], [old.pk])

    def test_invalid_source_ids_raise(self) -> None:
        for args in (
            ["--source-ids", "x"],
            ["--source-ids", ""],
            ["--source-ids", "1", "--sweep-unregistered"],
        ):
            with self.subTest(args=args), self.assertRaises(CommandError):
                call_command("prune_library", *args, stdout=StringIO())


REAL_SOURCES = {
    # One of the 32 dev novels: a single chapter whose body lives in json.7z.
    "folder": "kitty and the dragon bookmark story",
    "site": "www.literotica.com",
}


class RealMetaTests(ImportFolderTestCase):
    """A real dev ``meta.json`` (still a v2 file) through the test suite.

    The folder is copied into the temp library, so the dev library is only read. Skipped when
    the repository's library is not there (a bare checkout has no crawls).
    """

    def setUp(self) -> None:
        super().setUp()
        real = os.path.join(
            os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            ),
            "..",
            "Lightnovels",
            REAL_SOURCES["folder"],
        )
        if not os.path.isdir(real):
            self.skipTest(f"no dev library at {real}")
        shutil.copytree(real, os.path.join(self.library, REAL_SOURCES["folder"]))
        self.path = os.path.join(
            self.library, REAL_SOURCES["folder"], REAL_SOURCES["site"], "meta.json"
        )

    def test_the_real_v2_source_is_refused_and_imports_nothing(self) -> None:
        # The dev library's saved crawls are v2 files, and the v2
        # importer path is deleted — the real file is refused with the clear error and
        # writes no rows. A re-crawl of the source would write a v3 record instead.
        with self.assertRaisesRegex(UnsupportedRecordVersion, "no longer supported"):
            NovelFromSource.from_meta_json(self.path)

        self.assertFalse(NovelFromSource.objects.exists())
        self.assertFalse(Novel.objects.exists())
        self.assertFalse(Chapter.objects.exists())
