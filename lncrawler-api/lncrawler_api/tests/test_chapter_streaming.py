"""Streamed reads of ``json.7z``: one ``7z x -so`` pass, no extraction.

The archive fixtures here are real 7z files, built in a temp folder: the whole
point of the item is the child process's behaviour (stream order, sizes, exit
code, stderr), which a stand-in cannot prove.
"""

import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Generator, Iterable
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from django.test import SimpleTestCase

from lncrawler_api.utils import chapter_utils
from lncrawler_api.utils.chapter_utils import (
    ArchiveStreamError,
    SourceLockTimeout,
    get_chapter,
    iter_source_chapters,
    source_lock,
)

HAS_7Z = shutil.which("7z") is not None
LOGGER = "lncrawler_api.utils.chapter_utils"


class StreamingTestCase(SimpleTestCase):
    """A temp source folder, real 7z archives, and the two content fixtures."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="lncrawl-stream-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = Path(self.tmp)

    def chapter(self, number: int, body: str) -> bytes:
        return json.dumps({"title": f"c{number}", "body": body}).encode("utf-8")

    def write_loose(self, bodies: dict[int, str]) -> Path:
        """Write ``{number: body}`` as ``json/<number:05>.json``; returns the folder."""
        json_dir = self.dir / "json"
        json_dir.mkdir(parents=True, exist_ok=True)
        for number, body in bodies.items():
            (json_dir / f"{number:05}.json").write_bytes(self.chapter(number, body))
        return json_dir

    def archive(
        self,
        bodies: dict[int, str],
        store: bool = False,
        extra: Iterable[tuple[str, bytes]] = (),
    ) -> Path:
        """Pack ``bodies`` into ``json.7z`` and drop ``json/``.

        ``store=True`` keeps the payload verbatim (``-mx=0``) so a test can corrupt a
        member's bytes in place. ``extra`` writes extra files (by name) into ``json/``
        before packing, e.g. a zero-byte member.
        """
        json_dir = self.write_loose(bodies)
        for name, data in extra:
            (json_dir / name).write_bytes(data)
        command = ["7z", "a", "-bso0", "json.7z", "json"]
        if store:
            command.append("-mx=0")
        subprocess.run(command, cwd=self.dir, check=True, capture_output=True)
        shutil.rmtree(json_dir)
        return self.dir / "json.7z"

    def extracted(self) -> dict[str, bytes]:
        """Extract ``json.7z`` into a scratch folder with 7z itself; returns {name: bytes}."""
        out = Path(tempfile.mkdtemp(prefix="lncrawl-stream-expected-"))
        self.addCleanup(shutil.rmtree, out, True)
        subprocess.run(
            ["7z", "x", "-bso0", f"-o{out}", "json.7z"],
            cwd=self.dir,
            check=True,
            capture_output=True,
        )
        return {
            path.name: path.read_bytes()
            for path in sorted((out / "json").glob("*.json"))
        }

    def skip_without_7z(self) -> None:
        if not HAS_7Z:
            self.skipTest("7z not available")

    def read_numbers(
        self, numbers: Iterable[int], strict: bool = False
    ) -> dict[int, dict[str, Any]]:
        """Read position-named bodies by name; return ``{number: chapter}``."""
        names = {f"json/{number:05}.json" for number in numbers}
        return {
            int(Path(name).stem): chapter
            for name, chapter in iter_source_chapters(
                str(self.dir), wanted_names=names, strict=strict
            )
        }


class StreamedReadTests(StreamingTestCase):
    def test_streamed_bodies_match_an_extraction(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one", 2: "two", 3: "three"})
        expected = {name: json.loads(data) for name, data in self.extracted().items()}

        result = self.read_numbers([1, 2, 3])

        self.assertEqual(
            result,
            {int(Path(name).stem): chapter for name, chapter in expected.items()},
        )
        # The read left nothing behind: no json/ folder, no temp file.
        self.assertFalse((self.dir / "json").exists())
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()),
            [chapter_utils.SOURCE_LOCK_FILE, "json.7z"],
        )

    def test_stream_order_is_the_listing_order(self) -> None:
        """``7z x -so`` writes members back to back in listing order, which is what cuts them."""
        self.skip_without_7z()
        bodies = {2: "two-two", 1: "one-one", 3: "three-three"}
        self.archive(bodies)
        members = chapter_utils._list_archive_members(self.dir / "json.7z")
        assert members is not None
        sizes = [
            (name, size) for name, size, is_folder in members if not is_folder and size
        ]
        stream = subprocess.run(
            ["7z", "x", "-so", "-bd", "json.7z"],
            cwd=self.dir,
            check=True,
            capture_output=True,
        ).stdout

        self.assertEqual(len(stream), sum(size for _name, size in sizes))
        offset = 0
        for name, size in sizes:
            piece = stream[offset : offset + size]
            offset += size
            number = int(Path(name).stem)
            self.assertEqual(
                json.loads(piece), {"title": f"c{number}", "body": bodies[number]}
            )

    def test_directory_entry_and_zero_byte_member_are_skipped(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one"}, extra=[("00002.json", b"")])
        members = chapter_utils._list_archive_members(self.dir / "json.7z")
        assert members is not None

        # What the fixture really contains: the folder entry and the empty member.
        self.assertTrue(any(is_folder for _name, _size, is_folder in members))
        self.assertTrue(any(size == 0 for _name, size, _folder in members))

        result = self.read_numbers([1, 2])

        self.assertEqual(result, {1: {"title": "c1", "body": "one"}})

    def test_one_stream_serves_every_chapter(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one", 2: "two", 5: "five"})
        with patch("subprocess.Popen", wraps=subprocess.Popen) as popen:
            result = dict(iter_source_chapters(str(self.dir)))

        self.assertEqual(
            set(result), {"json/00001.json", "json/00002.json", "json/00005.json"}
        )
        streams = [call for call in popen.call_args_list if "-so" in call.args[0]]
        self.assertEqual(len(streams), 1)

    def test_wanted_ids_already_on_disk_never_touch_the_archive(self) -> None:
        self.skip_without_7z()
        self.archive({1: "from-archive"})
        self.write_loose({1: "from-disk"})
        with patch.object(
            chapter_utils,
            "_list_archive_members",
            side_effect=AssertionError("listed the archive"),
        ):
            result = self.read_numbers([1])

        self.assertEqual(result, {1: {"title": "c1", "body": "from-disk"}})

    def test_no_wanted_ids_takes_no_lock(self) -> None:
        self.skip_without_7z()
        result = iter_source_chapters(str(self.dir), wanted_names=set())

        self.assertEqual(list(result), [])
        self.assertFalse((self.dir / chapter_utils.SOURCE_LOCK_FILE).exists())


class LooseFileFallbackTests(StreamingTestCase):
    def test_loose_file_wins_and_the_member_is_still_consumed(self) -> None:
        """The member's bytes are read and dropped, so the next member stays aligned."""
        self.skip_without_7z()
        self.archive({1: "from-archive", 2: "second"})
        self.write_loose({1: "from-disk"})

        result = self.read_numbers([1, 2])

        self.assertEqual(result[1], {"title": "c1", "body": "from-disk"})
        self.assertEqual(result[2], {"title": "c2", "body": "second"})

    def test_truncated_loose_file_falls_back_to_the_member(self) -> None:
        self.skip_without_7z()
        self.archive({1: "from-archive"})
        self.write_loose({1: "irrelevant"})
        (self.dir / "json" / "00001.json").write_bytes(b'{"title": "trunc')

        with self.assertLogs(LOGGER, "WARNING"):
            result = self.read_numbers([1])

        self.assertEqual(result, {1: {"title": "c1", "body": "from-archive"}})

    def test_an_unparsable_member_is_fatal_in_strict_mode(self) -> None:
        """prune/empty keeps a source whose chapter is present but broken, so it must raise."""
        self.skip_without_7z()
        self.archive({1: "one"}, extra=[("00002.json", b"not json at all")])

        with self.assertLogs(LOGGER, "WARNING"):
            self.assertEqual(set(self.read_numbers([1, 2])), {1})
        with (
            self.assertLogs(LOGGER, "WARNING"),
            self.assertRaises(chapter_utils.ChapterReadError),
        ):
            self.read_numbers([1, 2], strict=True)

    def test_a_broken_member_nobody_asked_for_does_not_fail_a_strict_read(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one"}, extra=[("00002.json", b"not json at all")])

        with self.assertNoLogs(LOGGER, "WARNING"):
            result = self.read_numbers([1], strict=True)

        self.assertEqual(result, {1: {"title": "c1", "body": "one"}})

    def test_truncated_loose_file_without_a_member_is_absent_and_strict_raises(
        self,
    ) -> None:
        self.skip_without_7z()
        (self.dir / "json").mkdir()
        (self.dir / "json" / "00001.json").write_bytes(b'{"title": "trunc')

        with self.assertLogs(LOGGER, "WARNING"):
            self.assertEqual(self.read_numbers([1]), {})
        with (
            self.assertLogs(LOGGER, "WARNING"),
            self.assertRaises(chapter_utils.ChapterReadError),
        ):
            self.read_numbers([1], strict=True)


class CorruptArchiveTests(StreamingTestCase):
    def test_an_unlistable_archive_is_a_failed_read(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one"})

        with patch.object(chapter_utils, "_list_archive_members", return_value=None):
            with self.assertRaises(ArchiveStreamError):
                self.read_numbers([1])
            with self.assertRaises(ArchiveStreamError):
                self.read_numbers([1], strict=True)

    def test_a_listing_that_under_reports_is_a_failed_read(self) -> None:
        """7z exits 0 when its reader goes away: only the trailing bytes prove the desync."""
        self.skip_without_7z()
        self.archive({1: "body-one", 2: "body-two"})
        listing = chapter_utils._list_archive_members(self.dir / "json.7z")
        assert listing is not None
        short = [(name, max(size - 1, 0), folder) for name, size, folder in listing]

        with patch.object(chapter_utils, "_list_archive_members", return_value=short):
            with self.assertRaises(ArchiveStreamError):
                self.read_numbers([1, 2])
            with self.assertRaises(ArchiveStreamError):
                self.read_numbers([1, 2], strict=True)

    def test_a_corrupt_archive_discards_even_the_loose_bodies(self) -> None:
        self.skip_without_7z()
        archive = self.archive({1: "body-one", 2: "body-two"}, store=True)
        data = archive.read_bytes()
        offset = data.index(b"body-two")
        archive.write_bytes(data[:offset] + b"X" + data[offset + 1 :])
        self.write_loose({3: "loose"})

        with self.assertRaises(ArchiveStreamError):
            self.read_numbers([1, 2, 3])

    def test_a_child_that_never_ends_the_stream_is_a_failed_read(self) -> None:
        """A child that wrote the listed bytes and never closes must not read as clean EOF."""
        payload = json.dumps({"title": "c1", "body": "one"}).encode("utf-8")
        listing = [("json/00001.json", len(payload), False)]
        (self.dir / "json.7z").write_bytes(b"placeholder")
        real_popen = subprocess.Popen
        child = [
            sys.executable,
            "-c",
            (
                "import sys, time\n"
                "sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))\n"
                "sys.stdout.flush()\n"
                "time.sleep(30)\n"
            ),
            payload.hex(),
        ]

        def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
            return real_popen(
                child,
                stdin=subprocess.DEVNULL,
                stdout=kwargs["stdout"],
                stderr=kwargs["stderr"],
            )

        with (
            patch.object(chapter_utils, "_list_archive_members", return_value=listing),
            patch("subprocess.Popen", side_effect=fake_popen),
            patch.object(chapter_utils, "ARCHIVE_READ_TIMEOUT", 0.2),
        ):
            with self.assertRaises(ArchiveStreamError):
                self.read_numbers([1])
            with self.assertRaises(ArchiveStreamError):
                self.read_numbers([1], strict=True)

    def test_corrupt_member_discards_every_body_and_strict_raises(self) -> None:
        """A CRC failure yields the full byte count of garbage: sizes cannot catch it."""
        self.skip_without_7z()
        archive = self.archive(
            {1: "body-one", 2: "body-two", 3: "body-three"}, store=True
        )
        data = archive.read_bytes()
        offset = data.index(b"body-two")
        archive.write_bytes(data[:offset] + b"X" + data[offset + 1 :])

        with self.assertRaises(ArchiveStreamError):
            self.read_numbers([1, 2, 3])
        with self.assertRaises(ArchiveStreamError):
            self.read_numbers([1, 2, 3], strict=True)


class SingleChapterReadTests(StreamingTestCase):
    def test_cold_chapter_read_writes_nothing_to_disk(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one", 2: "two"})
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["json.7z"])

        chapter = get_chapter(str(self.dir), 2)

        self.assertEqual(chapter, {"title": "c2", "body": "two"})
        # Only the lock file appears: no json/, no extracted member, no temp file.
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()),
            [chapter_utils.SOURCE_LOCK_FILE, "json.7z"],
        )

    def test_a_truncated_loose_file_falls_back_to_the_member(self) -> None:
        self.skip_without_7z()
        self.archive({1: "from-archive"})
        self.write_loose({1: "irrelevant"})
        (self.dir / "json" / "00001.json").write_bytes(b'{"title": "trunc')

        with self.assertLogs(LOGGER, "WARNING"):
            self.assertEqual(
                get_chapter(str(self.dir), 1), {"title": "c1", "body": "from-archive"}
            )

    def test_missing_member_reads_as_none(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one"})

        self.assertIsNone(get_chapter(str(self.dir), 9))

    def test_corrupt_member_reads_as_none(self) -> None:
        self.skip_without_7z()
        archive = self.archive({1: "body-one"}, store=True)
        data = archive.read_bytes()
        offset = data.index(b"body-one")
        archive.write_bytes(data[:offset] + b"X" + data[offset + 1 :])

        with self.assertLogs(LOGGER, "WARNING"):
            self.assertIsNone(get_chapter(str(self.dir), 1))


class SourceLockTests(StreamingTestCase):
    def test_stopping_the_generator_early_releases_the_lock(self) -> None:
        self.skip_without_7z()
        self.archive({1: "one", 2: "two"})
        stream = cast(
            "Generator[tuple[str, dict[str, Any]]]",
            iter_source_chapters(str(self.dir)),
        )
        next(stream)
        stream.close()

        with source_lock(self.dir, timeout=1):
            pass

    def test_shared_readers_do_not_block_each_other(self) -> None:
        with (
            source_lock(self.dir, shared=True),
            source_lock(self.dir, shared=True, timeout=1),
        ):
            pass

    def test_a_reader_waits_for_a_writer_and_times_out(self) -> None:
        with (
            source_lock(self.dir),
            self.assertRaises(SourceLockTimeout),
            source_lock(self.dir, shared=True, timeout=0.1),
        ):
            pass

    def test_a_writer_waits_for_a_reader_and_times_out(self) -> None:
        with (
            source_lock(self.dir, shared=True),
            self.assertRaises(SourceLockTimeout),
            source_lock(self.dir, timeout=0.1),
        ):
            pass
