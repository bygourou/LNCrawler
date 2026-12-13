"""Atomic writes: a writer killed mid-write never leaves a truncated file.

Covers the shared helper (``lncrawl.utils.atomic``) and its call sites: meta.json,
chapter JSON files and covers.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
from PIL import Image

from lncrawler_api.utils.crawler_path import CRAWLER_DIR, ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core import downloader, novel_info
from lncrawl.core.app import App
from lncrawl.core.crawler import Crawler
from lncrawl.utils import atomic

# A writer that dies inside the atomic block, after a partial write and before
# fsync/rename: what a crash, a watchdog kill or a reboot does.
KILLED_WRITER = """
import os
import sys
from lncrawl.utils.atomic import atomic_temp

with atomic_temp(sys.argv[1]) as tmp:
    with open(tmp, "w", encoding="utf-8") as fp:
        fp.write('{"novel": {"title": "trunc')
        fp.flush()
        os._exit(9)
"""

# The same kill at the real call site: save_metadata writes its meta.json, then
# dies before the rename (the fsync hook stands in for the crash).
KILLED_METADATA_WRITER = """
import os
import sys

import lncrawl.utils.atomic as atomic
from lncrawl.core.app import App
from lncrawl.core.crawler import Crawler
from lncrawl.core.novel_info import save_metadata


class Src(Crawler):
    base_url = "https://site.example"
    source_name = "site.example"
    language = "en"


app = App()
app.crawler = Src()
app.crawler.novel_url = "https://site.example/novel"
app.crawler.novel_title = "New Title"
app.output_path = sys.argv[1]
app.good_file_name = "a-novel"

atomic.os.fsync = lambda fd: os._exit(9)
save_metadata(app)
"""


class _TempDirMixin(SimpleTestCase):
    def make_tmp(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="lncrawl-atomic-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp

    def run_killed_writer(self, tmp_dir: Path, script_source: str, arg: Path) -> None:
        """Run a writer script that kills itself with exit code 9 mid-write."""
        script = Path(tmp_dir) / "writer.py"
        script.write_text(textwrap.dedent(script_source), encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            [str(CRAWLER_DIR), str(CRAWLER_DIR.parent), env.get("PYTHONPATH", "")]
        )
        # No raise on a non-zero exit: 9 is the writer killing itself.
        result = subprocess.run(
            [sys.executable, str(script), str(arg)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 9, result.stderr)


class AtomicWriteTests(_TempDirMixin, SimpleTestCase):
    def test_str_and_bytes_payloads_replace_the_target(self) -> None:
        target = self.make_tmp() / "data.bin"
        atomic.atomic_write(target, "texte")
        self.assertEqual(target.read_text(encoding="utf-8"), "texte")
        atomic.atomic_write(target, b"\x00\x01")
        self.assertEqual(target.read_bytes(), b"\x00\x01")
        self.assertFalse(target.with_name(target.name + ".tmp").exists())

    def test_a_missing_folder_raises_and_writes_nothing(self) -> None:
        gone = self.make_tmp() / "gone"
        with self.assertRaises(FileNotFoundError):
            atomic.atomic_write(gone / "meta.json", "{}")
        self.assertFalse(gone.exists())

    def test_a_missing_folder_is_named_without_the_temp_file(self) -> None:
        # The message reaches the job error and the issue fingerprint.
        gone = self.make_tmp() / "gone"
        with self.assertRaises(FileNotFoundError) as raised:
            atomic.atomic_write(gone / "meta.json", "{}")
        self.assertIn(str(gone), str(raised.exception))
        self.assertNotIn(".tmp", str(raised.exception))

    def test_fsync_runs_before_the_rename(self) -> None:
        target = self.make_tmp() / "meta.json"
        calls: list[str] = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd: int) -> None:
            calls.append("fsync")
            real_fsync(fd)

        def replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            calls.append("replace")
            real_replace(src, dst)

        with (
            mock.patch.object(os, "fsync", fsync),
            mock.patch.object(os, "replace", replace),
        ):
            atomic.atomic_write(target, "texte")
        self.assertEqual(calls, ["fsync", "replace"])

    def test_a_failing_fsync_keeps_the_target_and_removes_the_temp(self) -> None:
        target = self.make_tmp() / "meta.json"
        target.write_text("ancien", encoding="utf-8")
        with (
            mock.patch.object(os, "fsync", side_effect=OSError("io error")),
            self.assertRaises(OSError),
        ):
            atomic.atomic_write(target, "nouveau")
        self.assertEqual(target.read_text(encoding="utf-8"), "ancien")
        self.assertFalse(target.with_name(target.name + ".tmp").exists())

    def test_a_failing_writer_keeps_the_target_and_removes_the_temp(self) -> None:
        target = self.make_tmp() / "meta.json"
        target.write_text('{"novel": "complete"}', encoding="utf-8")
        tmp = target.with_name(target.name + ".tmp")
        with self.assertRaises(OSError), atomic.atomic_temp(target) as tmp_path:
            tmp_path.write_text('{"novel": "trunc', encoding="utf-8")
            raise OSError("disk full")
        self.assertEqual(target.read_text(encoding="utf-8"), '{"novel": "complete"}')
        self.assertFalse(tmp.exists())

    def test_a_killed_writer_leaves_the_previous_file_intact(self) -> None:
        tmp_dir = self.make_tmp()
        target = tmp_dir / "meta.json"
        target.write_text('{"novel": {"title": "complete"}}', encoding="utf-8")
        self.run_killed_writer(tmp_dir, KILLED_WRITER, target)
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")),
            {"novel": {"title": "complete"}},
        )
        # The partial bytes stay in the temp file, never under the real name.
        tmp = target.with_name(target.name + ".tmp")
        self.assertEqual(tmp.read_text(encoding="utf-8"), '{"novel": {"title": "trunc')

    def test_a_killed_writer_on_a_new_file_leaves_no_json(self) -> None:
        tmp_dir = self.make_tmp()
        target = tmp_dir / "meta.json"
        self.run_killed_writer(tmp_dir, KILLED_WRITER, target)
        self.assertFalse(target.exists())


class _FakeCrawler(Crawler):
    base_url = "https://site.example"
    source_name = "site.example"
    language = "en"


def make_app(output_path: Path) -> App:
    app = App()
    app.crawler = _FakeCrawler()
    app.crawler.novel_url = "https://site.example/novel"
    app.crawler.novel_title = "A Novel"
    app.output_path = str(output_path)
    app.good_file_name = "a-novel"
    return app


class MetadataWriteTests(_TempDirMixin, SimpleTestCase):
    def test_metadata_is_written_without_leaving_a_temp_file(self) -> None:
        tmp = self.make_tmp()
        novel_info.save_metadata(make_app(tmp))
        meta_file = tmp / "meta.json"
        self.assertEqual(
            json.loads(meta_file.read_text(encoding="utf-8"))["novel"]["title"],
            "A Novel",
        )
        self.assertFalse(meta_file.with_name(meta_file.name + ".tmp").exists())

    def test_metadata_write_failure_is_not_swallowed(self) -> None:
        # A failed write must fail the job, not leave the crawl reporting success.
        with (
            mock.patch.object(
                novel_info, "atomic_write", side_effect=OSError("disk full")
            ),
            self.assertRaises(OSError),
        ):
            novel_info.save_metadata(make_app(self.make_tmp()))

    def test_metadata_write_into_a_missing_folder_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            novel_info.save_metadata(make_app(self.make_tmp() / "gone"))

    def test_a_killed_metadata_write_leaves_the_previous_meta_json(self) -> None:
        tmp = self.make_tmp()
        meta_file = tmp / "meta.json"
        meta_file.write_text('{"novel": {"title": "Old Title"}}', encoding="utf-8")
        # The writer script takes its output folder, not a file.
        self.run_killed_writer(tmp, KILLED_METADATA_WRITER, tmp)
        self.assertEqual(
            json.loads(meta_file.read_text(encoding="utf-8"))["novel"]["title"],
            "Old Title",
        )


class ChapterWriteTests(_TempDirMixin, SimpleTestCase):
    def setUp(self) -> None:
        self.output = self.make_tmp()
        self.file_name = self.output / "json" / "00001.json"
        self.file_name.parent.mkdir()

    def test_chapter_file_is_replaced_without_leaving_a_temp_file(self) -> None:
        self.file_name.write_text('{"title": "old"}', encoding="utf-8")
        downloader._write_chapter_json(
            str(self.output), self.file_name, {"title": "new", "body": "text"}
        )
        self.assertEqual(
            json.loads(self.file_name.read_text(encoding="utf-8"))["title"], "new"
        )
        self.assertFalse(
            self.file_name.with_name(self.file_name.name + ".tmp").exists()
        )

    def test_failed_chapter_write_keeps_the_old_file(self) -> None:
        self.file_name.write_text('{"title": "old"}', encoding="utf-8")
        with (
            mock.patch.object(os, "replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            downloader._write_chapter_json(
                str(self.output), self.file_name, {"title": "new"}
            )
        self.assertEqual(
            json.loads(self.file_name.read_text(encoding="utf-8")), {"title": "old"}
        )
        self.assertFalse(
            self.file_name.with_name(self.file_name.name + ".tmp").exists()
        )


class _ImageCrawler:
    """``download_image`` returns a fresh image per call, as the real crawler does."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def download_image(self, url: str) -> Image.Image:
        if self.fail:
            raise OSError("image download failed")
        return Image.new("RGB", (8, 8), "red")


class CoverWriteTests(_TempDirMixin, SimpleTestCase):
    def setUp(self) -> None:
        self.tmp = self.make_tmp()
        self.cover = self.tmp / "cover.jpg"

    def fetch(self, fail: bool = False) -> None:
        app = mock.Mock()
        app.crawler = _ImageCrawler(fail=fail)
        downloader._fetch_content_image(
            app, "https://site.example/cover.jpg", self.cover, force=True
        )

    def test_cover_is_replaced_without_leaving_a_temp_file(self) -> None:
        self.cover.write_bytes(b"old cover")
        self.fetch()
        with Image.open(self.cover) as img:
            self.assertEqual(img.format, "JPEG")
        self.assertFalse(self.cover.with_name(self.cover.name + ".tmp").exists())

    def test_failed_cover_write_keeps_the_old_file(self) -> None:
        self.cover.write_bytes(b"old cover")
        with self.assertRaises(OSError):
            self.fetch(fail=True)
        self.assertEqual(self.cover.read_bytes(), b"old cover")
        self.assertFalse(self.cover.with_name(self.cover.name + ".tmp").exists())
