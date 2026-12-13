"""One streamed read of ``json.7z`` per restore batch (crawler side, ).

A cold source keeps every body inside a solid ``json.7z``. Reading it member by member
restarts the block on every call, so a 3000-chapter source decompresses the archive 3000
times; the crawl therefore reads the bodies it needs in **one** ``7z x -so`` stream, split by
the sizes of one ``7z l -slt``, and only then writes.

The fixtures are real 7z archives and real 7z children, because that is what the item is
about: stream order, member sizes, exit code and the stderr noise of the child. The split
cannot verify anything by itself — a size that is off by one hands every later member another
chapter's body — so every way it can slip is pinned here.
"""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from unittest import mock

from django.test import SimpleTestCase

from lncrawl.core import downloader
from lncrawl.core.app import App
from lncrawl.models import Chapter
from lncrawler_api.tests.test_crawler_bodies import (
    HAS_7Z,
    CrawlCase,
    body,
    chapter,
    url,
)

LOGGER = "lncrawl.core.downloader"


class ColdSourceCase(CrawlCase):
    """A crawled source whose bodies are all inside ``json.7z``, as a cold source is."""

    def setUp(self) -> None:
        super().setUp()
        if not HAS_7Z:
            self.skipTest("7z not available")

    def toc(self, count: int) -> list[Chapter]:
        """A fresh TOC: a crawl mutates the chapters it is handed, so each one gets its own."""
        return [chapter(number) for number in range(1, count + 1)]

    def archive(self, store: bool = False) -> None:
        """Pack ``json/`` into ``json.7z`` and drop the folder, as the compressor does.

        ``store=True`` keeps the payload verbatim (``-mx=0``) so a test can corrupt a
        member's bytes in place.
        """
        command = ["7z", "a", "-bso0", "json.7z", "json"]
        if store:
            command.append("-mx=0")
        subprocess.run(command, cwd=self.source_dir, check=True, capture_output=True)
        shutil.rmtree(self.source_dir / "json")

    def cold_source(
        self, count: int = 6, store: bool = False
    ) -> tuple[dict[str, str], dict[str, Any]]:
        """Crawl ``count`` chapters, then pack their bodies: the folder is now cold.

        Returns ``(names, bodies_by_name)``: the body file each chapter URL was named, and the
        body its loose file held before packing, i.e. what a restore must give back.
        """
        bodies = self.site_bodies(count)
        self.crawl(self.toc(count), bodies)
        names: dict[str, str] = {}
        for entry in self.record().chapters:
            assert entry.body_file is not None  # narrowing for mypy
            names[entry.url] = entry.body_file
        bodies_by_name = {
            name: json.loads((self.source_dir / name).read_text(encoding="utf-8"))[
                "body"
            ]
            for name in names.values()
        }
        self.archive(store=store)
        self.assertFalse((self.source_dir / "json").exists())
        return names, bodies_by_name

    def site_bodies(self, count: int, marker: str = "marker") -> dict[str, str]:
        return {
            url(number): body(f"{marker}{number}") for number in range(1, count + 1)
        }

    def archive_path(self) -> Path:
        return self.source_dir / downloader.ARCHIVE_FILE_NAME

    def streams(self, popen: mock.MagicMock) -> list[Any]:
        """The ``7z x -so`` children started through the patched runner (``run`` uses it too)."""
        return [call.args[0] for call in popen.call_args_list if "-so" in call.args[0]]

    def listings(self, popen: mock.MagicMock) -> list[Any]:
        return [call.args[0] for call in popen.call_args_list if "-slt" in call.args[0]]

    def restored(
        self, chapters: list[Chapter], bodies: dict[str, str]
    ) -> tuple[dict[int, str | None], App, list[str]]:
        """Crawl, keeping each restored body: ``({chapter id: body}, app, calls)``."""
        seen: dict[int, str | None] = {}
        real = downloader._restore_chapter

        def spy(
            chapter_: Chapter,
            old_chapter: dict[str, Any],
            file_name: Path,
            output_path: str,
            previous: dict[str, Any] | None = None,
        ) -> None:
            result = real(chapter_, old_chapter, file_name, output_path, previous)
            seen[chapter_.id] = chapter_.body
            return result

        with mock.patch.object(downloader, "_restore_chapter", spy):
            app, calls = self.crawl(chapters, bodies)
        return seen, app, calls


class StreamedRestoreTests(ColdSourceCase):
    def test_a_cold_source_is_read_with_one_stream(self) -> None:
        names, _bodies_by_name = self.cold_source(6)

        with mock.patch("subprocess.Popen", wraps=subprocess.Popen) as popen:
            app, calls = self.crawl(self.toc(6), self.site_bodies(6))

        self.assertEqual(calls, [])
        # One child for the whole archive — no member argument is passed, so this is not one
        # call per chapter (which is what a solid archive punishes) — and one listing.
        streams = self.streams(popen)
        self.assertEqual(len(streams), 1)
        self.assertEqual(
            streams[0], ["7z", "x", "-so", "-bd", str(self.archive_path())]
        )
        self.assertEqual(len(self.listings(popen)), 1)
        for number in range(1, 7):
            with self.subTest(number=number):
                self.assertEqual(app.chapters[number - 1].body_file, names[url(number)])
                self.assertIn(
                    f"marker{number}", self.stored(names[url(number)])["body"]
                )
        # Nothing was extracted: the archive is still the only copy on disk.
        self.assertFalse((self.source_dir / "json").exists())
        self.assertTrue(self.archive_path().is_file())

    def test_the_restored_bodies_are_the_ones_the_loose_files_held(self) -> None:
        names, bodies_by_name = self.cold_source(5)

        seen, _app, calls = self.restored(self.toc(5), self.site_bodies(5))

        self.assertEqual(calls, [])
        self.assertEqual(
            [seen[number] for number in range(1, 6)],
            [bodies_by_name[names[url(number)]] for number in range(1, 6)],
        )

    def test_member_order_differs_from_chapter_order_and_the_split_still_matches(
        self,
    ) -> None:
        # The members are named by key, so the archive's order (its listing order) is not the
        # chapter order: a split that assumed the chapter order would hand out other bodies.
        names, bodies_by_name = self.cold_source(6)
        members = downloader._list_archive_members(self.archive_path())
        assert members is not None  # narrowing for mypy; the archive was just built
        listing = [
            downloader._member_name(name)
            for name, size, is_folder in members
            if not is_folder and size
        ]
        self.assertNotEqual(listing, [names[url(number)] for number in range(1, 7)])

        seen, _app, calls = self.restored(self.toc(6), self.site_bodies(6))

        self.assertEqual(calls, [])
        for number in range(1, 7):
            with self.subTest(number=number):
                self.assertEqual(seen[number], bodies_by_name[names[url(number)]])


class ArchiveIntegrityTests(ColdSourceCase):
    """Each way the split can slip: the pass yields nothing, and the chapters are fetched again."""

    def assert_whole_pass_discarded(
        self, count: int, calls: list[str], names: dict[str, str]
    ) -> None:
        # Every chapter of the pass had to be fetched: none of its bodies was accepted.
        self.assertEqual(sorted(calls), [url(number) for number in range(1, count + 1)])
        for number in range(1, count + 1):
            with self.subTest(number=number):
                self.assertIn(f"fresh{number}", self.stored(names[url(number)])["body"])

    def doctored_listing(
        self, shorten: int = 0, extra: Iterable[tuple[str, int, bool]] = ()
    ) -> Callable[[Path], list[tuple[str, int, bool]] | None]:
        """The real listing with a member's size off, or a member the archive does not hold."""
        real = downloader._list_archive_members

        def listing(archive: Path) -> list[tuple[str, int, bool]] | None:
            members = real(archive)
            if members is None:
                return None
            if shorten:
                members = [
                    (name, max(size - shorten, 0), is_folder)
                    for name, size, is_folder in members
                ]
            return members + list(extra)

        return listing

    def test_a_listing_that_under_reports_fails_the_whole_pass(self) -> None:
        # 7z exits 0 when its reader goes away: only the bytes past the last member prove it.
        names, _bodies_by_name = self.cold_source(4)

        with (
            self.assertLogs(LOGGER, level="ERROR") as logs,
            mock.patch.object(
                downloader,
                "_list_archive_members",
                side_effect=self.doctored_listing(shorten=1),
            ),
        ):
            _app, calls = self.crawl(self.toc(4), self.site_bodies(4, "fresh"))

        self.assertIn("bytes past its last listed member", "\n".join(logs.output))
        self.assert_whole_pass_discarded(4, calls, names)

    def test_a_listing_that_over_reports_fails_the_whole_pass(self) -> None:
        # A signed-off name with a size that the archive does not hold: the stream ends inside
        # that member, and no body of the pass may be handed out.
        names, _bodies_by_name = self.cold_source(3)
        phantom = ("json/phantom.json", 1024, False)

        with (
            self.assertLogs(LOGGER, level="ERROR") as logs,
            mock.patch.object(
                downloader,
                "_list_archive_members",
                side_effect=self.doctored_listing(extra=[phantom]),
            ),
        ):
            _app, calls = self.crawl(self.toc(3), self.site_bodies(3, "fresh"))

        self.assertIn("bytes early", "\n".join(logs.output))
        self.assert_whole_pass_discarded(3, calls, names)

    def corrupt_member(self, marker: str) -> None:
        """Flip one byte inside a stored member's payload, so its block CRC no longer matches."""
        data = self.archive_path().read_bytes()
        offset = data.index(marker.encode("utf-8"))
        self.archive_path().write_bytes(data[:offset] + b"X" + data[offset + 1 :])

    def test_a_corrupt_block_fails_the_whole_pass(self) -> None:
        # The byte count is untouched, so the sizes cannot catch it: 7z hands out the full
        # length of garbage and only its exit code and stderr say the block failed.
        names, _bodies_by_name = self.cold_source(3, store=True)
        self.corrupt_member("marker2")

        with self.assertLogs(LOGGER, level="ERROR") as logs:
            _app, calls = self.crawl(self.toc(3), self.site_bodies(3, "fresh"))

        self.assertIn("7z failed reading", "\n".join(logs.output))
        self.assert_whole_pass_discarded(3, calls, names)

    def test_stderr_noise_with_a_zero_exit_fails_the_whole_pass(self) -> None:
        # A build that reports the failure on stderr and still exits 0: the bytes it wrote are
        # the ones to distrust, so the whole source is fetched again.
        names, _bodies_by_name = self.cold_source(3)
        stream = subprocess.run(
            ["7z", "x", "-so", "-bd", str(self.archive_path())],
            check=True,
            capture_output=True,
        ).stdout
        real_popen = subprocess.Popen
        child = [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))\n"
                "sys.stdout.buffer.flush()\n"
                "sys.stderr.write('ERROR: Data Error in json/00001.json\\n')\n"
                "sys.stderr.flush()\n"
            ),
            stream.hex(),
        ]

        def fake_popen(command: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
            # The stream is the child that lies about its stderr; the listing is the real 7z.
            if "-so" not in command:
                return real_popen(command, **kwargs)
            return real_popen(
                child,
                stdin=subprocess.DEVNULL,
                stdout=kwargs["stdout"],
                stderr=kwargs["stderr"],
            )

        with (
            self.assertLogs(LOGGER, level="ERROR") as logs,
            mock.patch("subprocess.Popen", side_effect=fake_popen),
        ):
            _app, calls = self.crawl(self.toc(3), self.site_bodies(3, "fresh"))

        self.assertIn("Data Error", "\n".join(logs.output))
        self.assert_whole_pass_discarded(3, calls, names)

    def test_a_member_the_listing_does_not_hold_is_fetched_alone(self) -> None:
        # The record names a body the archive lost: that chapter is fetched and the rest of the
        # pass is still good (a member that is not there consumes no bytes to stay aligned).
        bodies = self.site_bodies(3)
        self.crawl(self.toc(3), bodies)
        names = {entry.url: entry.body_file for entry in self.record().chapters}
        third_name = names[url(3)]
        assert third_name is not None  # narrowing for mypy
        (self.source_dir / third_name).unlink()
        self.archive()

        with self.assertLogs(LOGGER, level="WARNING") as logs:
            _app, calls = self.crawl(self.toc(3), self.site_bodies(3, "fresh"))

        self.assertEqual(calls, [url(3)])
        self.assertIn("is not in", "\n".join(logs.output))
        self.assertIn("marker1", self.stored(names[url(1)])["body"])
        self.assertIn("marker2", self.stored(names[url(2)])["body"])
        self.assertIn("fresh3", self.stored(names[url(3)])["body"])


class LoneChapterTests(ColdSourceCase):
    def test_a_lone_chapter_uses_the_single_member_read(self) -> None:
        # One body is not worth a listing plus a whole-archive stream: it is read by name.
        names, bodies_by_name = self.cold_source(1)

        with mock.patch("subprocess.Popen", wraps=subprocess.Popen) as popen:
            seen, _app, calls = self.restored(self.toc(1), self.site_bodies(1))

        self.assertEqual(calls, [])
        streams = self.streams(popen)
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0][-1], names[url(1)])
        self.assertEqual(self.listings(popen), [])
        self.assertEqual(seen[1], bodies_by_name[names[url(1)]])


class LockedColdSourceTests(ColdSourceCase):
    def test_a_lock_held_elsewhere_fails_the_crawl_before_any_7z_call(self) -> None:
        self.cold_source(3)
        holder = os.open(
            self.source_dir / downloader.SOURCE_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644
        )
        try:
            fcntl.flock(holder, fcntl.LOCK_EX)
            with (
                mock.patch.dict(os.environ, {"LNCRAWL_LOCK_TIMEOUT": "0.2"}),
                mock.patch("subprocess.Popen", wraps=subprocess.Popen) as popen,
                self.assertRaises(downloader.SourceLockTimeout),
            ):
                self.crawl(self.toc(3), self.site_bodies(3))
        finally:
            fcntl.flock(holder, fcntl.LOCK_UN)
            os.close(holder)

        # The bounded acquire fails instead of hanging, and the archive is never touched.
        self.assertEqual(self.streams(popen), [])
        self.assertEqual(self.listings(popen), [])


class ListingTests(SimpleTestCase):
    """The listing the split depends on, and the names it yields."""

    def temp_dir(self) -> Path:
        folder = Path(tempfile.mkdtemp(prefix="lncrawl-listing-"))
        self.addCleanup(shutil.rmtree, folder, True)
        return folder

    def test_an_archive_that_is_not_there_gives_no_listing(self) -> None:
        self.assertIsNone(
            downloader._list_archive_members(self.temp_dir() / "absent.7z")
        )

    def test_a_garbage_archive_gives_no_listing(self) -> None:
        archive = self.temp_dir() / "json.7z"
        archive.write_bytes(b"not an archive")

        self.assertIsNone(downloader._list_archive_members(archive))

    def test_a_member_name_is_the_folder_relative_body_name(self) -> None:
        self.assertEqual(downloader._member_name("json/00001.json"), "json/00001.json")
        self.assertEqual(downloader._member_name("00001.json"), "json/00001.json")
        self.assertEqual(downloader._member_name("json\\00001.json"), "json/00001.json")
