"""Tests for pruning and source view maintenance."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from lncrawler_api.management.commands.prune_library import Command
from lncrawler_api.models import (
    Chapter,
    Comment,
    ExternalSource,
    Job,
    Novel,
    NovelFromSource,
    WeeklySourceView,
)
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.services.novel_operations import FileJournal
from lncrawler_api.tests.helpers import MergeTestCase, bare_novel
from lncrawler_api.utils import chapter_utils
from lncrawler_api.utils.lncrawler_paths import normalize_source_name


class PruneLibraryTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.novel = bare_novel("story", "story")
        dead_ext = ExternalSource.objects.create(source_name="deadsite")
        live_ext = ExternalSource.objects.create(source_name="livesite")
        self.dead = self.make_source(
            self.novel, dead_ext, "S", "http://dead/s", "story", "deadsite", 2
        )
        self.keeper = self.make_source(
            self.novel, live_ext, "S", "http://live/s", "story", "livesite", 3
        )
        self.dead_chapter = self.dead.chapters.order_by("chapter_id").first()
        self.keeper_chapter = self.keeper.chapters.order_by("chapter_id").first()

    def test_sample_percent_uses_md5_bucket_subset(self) -> None:
        import hashlib
        import uuid as uuidlib

        from lncrawler_api.management.commands.prune_library import Command

        for _ in range(30):
            bare_novel(
                uuidlib.uuid4().hex,
                novel_path="sample",
            )

        cmd = cast(Any, Command())
        cmd.percent = 50
        sampled = set(cmd._sample(Novel.objects.all()).values_list("id", flat=True))
        all_ids = set(Novel.objects.values_list("id", flat=True))

        threshold = int(50 / 100 * 256)
        for nid in all_ids:
            bucket = int(hashlib.md5(str(nid).encode()).hexdigest()[:2], 16)
            self.assertEqual(nid in sampled, bucket < threshold)

        self.assertTrue(sampled)
        self.assertLess(len(sampled), len(all_ids))

        cmd.percent = 100
        self.assertEqual(
            cmd._sample(Novel.objects.all()).count(), Novel.objects.count()
        )

    def test_empty_source_with_stale_flag_is_rechecked_on_disk(self) -> None:
        from io import StringIO

        from lncrawler_api.management.commands.prune_library import Command

        Novel.objects.filter(pk=self.novel.pk).update(
            created_at=timezone.now() - timedelta(days=8)
        )
        # Simulate a stale flag: files are on disk but the column says empty.
        self.dead.chapters.update(has_content=False)

        cmd = cast(Any, Command())
        cmd.apply = True
        cmd.limit = 0
        cmd.percent = 100
        cmd.force = False
        cmd.age_cutoff = timezone.now() - timedelta(days=7)
        cmd.deleted = 0
        cmd.examined = 0
        cmd.stdout = StringIO()

        cmd._phase_empty_sources()

        self.assertEqual(cmd.deleted, 0)
        self.assertTrue(NovelFromSource.objects.filter(pk=self.dead.pk).exists())
        self.assertIn("content present on disk", cmd.stdout.getvalue())
        self.assertFalse(self.dead.chapters.filter(has_content=False).exists())

    def test_window_pages_all_candidates_then_wraps(self) -> None:
        import uuid as uuidlib

        from lncrawler_api.management.commands.prune_library import Command

        for _ in range(4):
            bare_novel(
                uuidlib.uuid4().hex,
                novel_path="paged",
            )

        cmd = cast(Any, Command())
        cmd.limit = 2
        cmd.percent = 100
        cmd.examined = 0
        cmd.cursor_scope = "-|100"
        cmd.cursor = {}
        cmd._save_cursor = lambda: None

        seen: list[Any] = []
        while True:
            batch = list(cmd._window(Novel.objects.all(), "novel"))
            if not batch:
                break
            seen.extend(n.pk for n in batch)
            cmd._advance("novel", batch[-1].pk, len(batch))
            if cmd._cursor_key("novel") not in cmd.cursor:
                break

        self.assertEqual(len(seen), Novel.objects.count())
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(cmd.examined, len(seen))


class PruneUnregisteredTests(TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="lncrawl-prune-unreg-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.imports = tempfile.mkdtemp(prefix="lncrawl-prune-imports-")
        self.addCleanup(shutil.rmtree, self.imports, True)
        for name, value in (
            ("LNCRAWL_OUTPUT_PATH", self.tmp),
            ("IMPORT_FOLDER_PATH", self.imports),
        ):
            override = override_settings(**{name: value})
            override.enable()
            self.addCleanup(override.disable)

        self.registered = bare_novel("kept", "kept")
        os.makedirs(os.path.join(self.tmp, "kept", "site"))
        NovelFromSource.objects.create(
            novel=self.registered,
            external_source=ExternalSource.objects.create(source_name="site"),
            title="Kept",
            source_url="http://x/kept",
            source_folder="site",
        )
        os.makedirs(os.path.join(self.tmp, "orphan"))

    def test_unregistered_folder_moved_to_imports(self) -> None:
        call_command("prune_library", "--apply", "--sweep-unregistered", verbosity=0)

        self.assertFalse(os.path.exists(os.path.join(self.tmp, "orphan")))
        self.assertTrue(os.path.isdir(os.path.join(self.imports, "orphan")))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "kept", "site")))

    def test_folder_of_an_active_crawl_is_not_swept(self) -> None:
        # A crawl of a new novel writes into its folder before the novel row exists.
        job = Job.objects.create(
            job_type=Job.JOB_TYPE_DOWNLOAD,
            status=Job.STATUS_DOWNLOADING,
            selected_novel={"title": "Orphan", "folder": "orphan"},
        )
        call_command("prune_library", "--apply", "--sweep-unregistered", verbosity=0)
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "orphan")))

        Job.objects.filter(pk=job.pk).update(status=Job.STATUS_FAILED)
        call_command("prune_library", "--apply", "--sweep-unregistered", verbosity=0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "orphan")))
        self.assertTrue(os.path.isdir(os.path.join(self.imports, "orphan")))

    def test_dry_run_changes_nothing(self) -> None:
        call_command("prune_library", "--sweep-unregistered", verbosity=0)

        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "orphan")))
        self.assertFalse(os.path.exists(os.path.join(self.imports, "orphan")))


class ConsolidateSourceViewsTests(TestCase):
    def setUp(self) -> None:
        novel = bare_novel("old", "old")
        ext = ExternalSource.objects.create(source_name="site")
        self.source = NovelFromSource.objects.create(
            novel=novel, external_source=ext, title="Old", source_url="http://x/old"
        )

    def test_old_daily_views_roll_into_weekly_buckets(self) -> None:
        today = timezone.localdate()
        monday = today - timedelta(days=today.isoweekday() - 1) - timedelta(weeks=5)

        WeeklySourceView.objects.create(
            source=self.source, granularity=WeeklySourceView.DAY, day=monday, views=3
        )
        WeeklySourceView.objects.create(
            source=self.source,
            granularity=WeeklySourceView.DAY,
            day=monday + timedelta(days=1),
            views=4,
        )
        recent = WeeklySourceView.objects.create(
            source=self.source, granularity=WeeklySourceView.DAY, day=today, views=5
        )

        call_command("consolidate_source_views")

        weekly = WeeklySourceView.objects.get(
            source=self.source, granularity=WeeklySourceView.WEEK, day=monday
        )
        self.assertEqual(weekly.views, 7)
        self.assertFalse(
            WeeklySourceView.objects.filter(
                source=self.source,
                granularity=WeeklySourceView.DAY,
                day__lt=today - timedelta(days=WeeklySourceView.CONSOLIDATION_DAYS),
            ).exists()
        )
        recent.refresh_from_db()
        self.assertEqual(recent.views, 5)

    def test_bot_and_user_daily_views_roll_into_separate_weekly_buckets(self) -> None:
        today = timezone.localdate()
        monday = today - timedelta(days=today.isoweekday() - 1) - timedelta(weeks=5)

        WeeklySourceView.objects.create(
            source=self.source, granularity=WeeklySourceView.DAY, day=monday, views=3
        )
        WeeklySourceView.objects.create(
            source=self.source,
            granularity=WeeklySourceView.DAY,
            day=monday,
            views=4,
            is_bot=True,
        )

        call_command("consolidate_source_views")

        user = WeeklySourceView.objects.get(
            source=self.source,
            granularity=WeeklySourceView.WEEK,
            day=monday,
            is_bot=False,
        )
        bot = WeeklySourceView.objects.get(
            source=self.source,
            granularity=WeeklySourceView.WEEK,
            day=monday,
            is_bot=True,
        )
        self.assertEqual(user.views, 3)
        self.assertEqual(bot.views, 4)

    def test_consolidation_is_idempotent(self) -> None:
        today = timezone.localdate()
        monday = today - timedelta(days=today.isoweekday() - 1) - timedelta(weeks=5)
        WeeklySourceView.objects.create(
            source=self.source, granularity=WeeklySourceView.DAY, day=monday, views=3
        )

        call_command("consolidate_source_views")
        call_command("consolidate_source_views")

        weekly = WeeklySourceView.objects.get(
            source=self.source, granularity=WeeklySourceView.WEEK, day=monday
        )
        self.assertEqual(weekly.views, 3)


def _ensure_crawler_path() -> None:
    crawler_path = str(Path(settings.BASE_DIR).parent / "lncrawler-crawler")
    if crawler_path not in sys.path:
        sys.path.insert(0, crawler_path)


def _fake_crawler(
    name: str,
    hosts: Iterable[str],
    is_disabled: bool = False,
    disable_reason: str | None = None,
) -> Any:
    return type(
        name,
        (),
        {
            "source_name": name,
            "base_url": [f"https://{host}/" for host in hosts],
            "is_disabled": is_disabled,
            "disable_reason": disable_reason,
        },
    )


class PruneHandledSourcesTests(TestCase):
    def _handled(self, classes: list[Any], disabled_rows: Iterable[Any] = ()) -> Any:
        _ensure_crawler_path()
        with (
            patch("lncrawl.core.sources.crawler_list", classes),
            patch("lncrawl.core.sources.load_sources"),
            patch(
                "lncrawl.core.sources.load_disabled", return_value=list(disabled_rows)
            ),
        ):
            return cast(Any, Command())._load_handled_sources()

    def test_a_yaml_disabled_host_is_not_handled(self) -> None:
        # The site has no crawler at all, so prune's handled set must not
        # contain it — its sources count as dead exactly as a stub's did.
        from lncrawl.core.sources import DisabledEntry

        alive = _fake_crawler("alive.com", ["alive.com"])
        row = DisabledEntry(
            "gone.example", "mtl", "machine-translated", ("m.gone.example",)
        )

        handled = self._handled([alive], [row])

        self.assertIn("alive.com", handled)
        self.assertNotIn("gone.example", handled)
        self.assertNotIn("m.gone.example", handled)

    def test_disabled_crawler_is_not_handled(self) -> None:
        alive = _fake_crawler("alive.com", ["alive.com"])
        dead = _fake_crawler("dead.com", ["dead.com"], is_disabled=True)

        handled = self._handled([alive, dead])

        self.assertIn("alive.com", handled)
        self.assertNotIn("dead.com", handled)

    def test_disable_reason_alone_excludes_crawler(self) -> None:
        alive = _fake_crawler("alive.com", ["alive.com"])
        reasoned = _fake_crawler("reasoned.com", ["reasoned.com"], disable_reason="x")

        handled = self._handled([alive, reasoned])

        self.assertIn("alive.com", handled)
        self.assertNotIn("reasoned.com", handled)

    def test_host_shared_with_enabled_crawler_stays_handled(self) -> None:
        disabled = _fake_crawler("old.com", ["shared.com"], is_disabled=True)
        enabled = _fake_crawler("new.com", ["shared.com"])

        handled = self._handled([disabled, enabled])

        self.assertIn("shared.com", handled)
        self.assertIn("new.com", handled)
        self.assertNotIn("old.com", handled)

    def test_a_crawler_key_is_handled_even_when_it_is_no_host_of_its_own(self) -> None:
        # A source with a `key` override is stored under that key, which is neither its
        # `source_name` nor any `base_url` host — unhandled, its novels would look dead.
        moved = _fake_crawler("moved.example", ["moved.example"])
        moved.key = "original.example"

        handled = self._handled([moved])

        self.assertIn("original.example", handled)
        self.assertIn("moved.example", handled)


def _fake_7z_stream(members: dict[str, bytes]) -> Any:
    """Stand-in for the archive read of ``json.7z``.

    ``members`` maps archive member paths to raw bytes, in archive order. Returns
    ``(listing, fake_popen, calls, payload_path)``: the listing for
    ``_list_archive_members``, and a ``subprocess.Popen`` stand-in that runs a real
    child writing the members back to back, as ``7z x -so`` does, so the module reads
    the stream for real. The payload goes through a file: argv is limited to a few
    hundred KB.
    """
    calls: list[Any] = []
    listing = [(name, len(body), False) for name, body in members.items()]
    handle, payload_path = tempfile.mkstemp(prefix="lncrawl-7z-payload-")
    with os.fdopen(handle, "wb") as payload:
        payload.write(b"".join(members.values()))
    real_popen = subprocess.Popen

    def fake_popen(cmd: Any, **kwargs: Any) -> Any:
        calls.append(cmd)
        child = [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read())",
            payload_path,
        ]
        return real_popen(child, stdout=kwargs["stdout"], stderr=kwargs["stderr"])

    return listing, fake_popen, calls, payload_path


@contextmanager
def _archive(members: dict[str, bytes]) -> Iterator[list[Any]]:
    """Patch the archive listing and stream for ``members``; yields the Popen calls."""
    listing, fake_popen, calls, payload_path = _fake_7z_stream(members)
    try:
        with (
            patch.object(chapter_utils, "_list_archive_members", return_value=listing),
            patch("subprocess.Popen", side_effect=fake_popen),
        ):
            yield calls
    finally:
        os.unlink(payload_path)


@contextmanager
def _archive_failing() -> Iterator[None]:
    """Patch the archive so its stream ends early with exit 2, as a corrupt 7z does."""
    listing = [("json/00001.json", 10, False)]
    real_popen = subprocess.Popen

    def fake_popen(cmd: Any, **kwargs: Any) -> Any:
        child = [sys.executable, "-c", "import sys; sys.exit(2)"]
        return real_popen(child, stdout=kwargs["stdout"], stderr=kwargs["stderr"])

    with (
        patch.object(chapter_utils, "_list_archive_members", return_value=listing),
        patch("subprocess.Popen", side_effect=fake_popen),
    ):
        yield


class ReadChaptersByNameTests(TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="lncrawl-read-noextract-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        open(os.path.join(self.tmp, "json.7z"), "wb").close()

    def _member(self, number: int, body: str = "<p>hi</p>") -> bytes:
        return json.dumps({"title": f"c{number}", "body": body}).encode("utf-8")

    def _read(self, numbers: Iterable[int]) -> dict[str, Any]:
        names = {f"json/{number:05}.json" for number in numbers}
        return dict(chapter_utils.iter_source_chapters(self.tmp, wanted_names=names))

    def test_batch_reads_missing_chapters_with_one_subprocess_call(self) -> None:
        with _archive(
            {
                "json/00001.json": self._member(1),
                "json/00002.json": self._member(2),
            }
        ) as calls:
            result = self._read([1, 2])

        self.assertEqual(
            result,
            {
                "json/00001.json": {"title": "c1", "body": "<p>hi</p>"},
                "json/00002.json": {"title": "c2", "body": "<p>hi</p>"},
            },
        )
        self.assertEqual(len(calls), 1)
        self.assertIn("-so", calls[0])

    def test_member_absent_from_archive_is_left_out(self) -> None:
        with _archive({"json/00001.json": self._member(1)}):
            result = self._read([1, 3])

        self.assertEqual(set(result), {"json/00001.json"})

    def test_invalid_json_member_is_skipped(self) -> None:
        with _archive(
            {
                "json/00001.json": self._member(1),
                "json/00002.json": b"{not json",
            }
        ):
            result = self._read([1, 2])

        self.assertEqual(set(result), {"json/00001.json"})

    def test_chapters_already_on_disk_skip_subprocess(self) -> None:
        json_dir = os.path.join(self.tmp, "json")
        os.makedirs(json_dir)
        with open(os.path.join(json_dir, "00001.json"), "w", encoding="utf-8") as fh:
            json.dump({"title": "disk", "body": "x"}, fh)
        with _archive({"json/00002.json": self._member(2)}) as calls:
            result = self._read([1])

        self.assertEqual(result, {"json/00001.json": {"title": "disk", "body": "x"}})
        self.assertEqual(calls, [])

    def test_mixed_disk_and_archive_uses_one_call_for_missing_only(self) -> None:
        json_dir = os.path.join(self.tmp, "json")
        os.makedirs(json_dir)
        with open(os.path.join(json_dir, "00001.json"), "w", encoding="utf-8") as fh:
            json.dump({"title": "disk"}, fh)
        with _archive(
            {
                "json/00002.json": self._member(2),
                "json/00003.json": self._member(3),
            }
        ) as calls:
            result = self._read([1, 2, 3])

        self.assertEqual(
            set(result), {"json/00001.json", "json/00002.json", "json/00003.json"}
        )
        self.assertEqual(len(calls), 1)

    def test_real_7z_batch_reads_without_extracting(self) -> None:
        if not shutil.which("7z"):
            self.skipTest("7z not available")

        os.remove(os.path.join(self.tmp, "json.7z"))
        json_dir = os.path.join(self.tmp, "json")
        os.makedirs(json_dir)
        for number in (1, 2):
            with open(
                os.path.join(json_dir, f"{number:05}.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump({"title": f"c{number}", "body": "<p>hello</p>"}, fh)
        subprocess.run(
            ["7z", "a", "json.7z", "json"],
            cwd=self.tmp,
            check=True,
            capture_output=True,
        )
        shutil.rmtree(json_dir)

        result = self._read([1, 2])

        self.assertEqual(
            result,
            {
                "json/00001.json": {"title": "c1", "body": "<p>hello</p>"},
                "json/00002.json": {"title": "c2", "body": "<p>hello</p>"},
            },
        )
        self.assertFalse(os.path.exists(json_dir))


def _words(prefix: str, chapter: int, count: int = 300) -> str:
    return " ".join(f"{prefix}{chapter}w{i}" for i in range(count))


class PruneFixtureBase(MergeTestCase):
    def _novel(self, slug: str, age_days: int = 8) -> Novel:
        novel = bare_novel(slug, slug)
        Novel.objects.filter(pk=novel.pk).update(
            created_at=timezone.now() - timedelta(days=age_days)
        )
        return novel

    def _text_source(
        self,
        novel: Novel,
        ext: ExternalSource,
        folder: str,
        bodies: dict[int, str],
        archived: bool = False,
    ) -> NovelFromSource:
        """Source with real chapter files; ``archived`` leaves only json.7z."""
        source_path = os.path.join(folder, ext.source_name)
        abs_dir = os.path.join(self.tmp, source_path)
        json_dir = os.path.join(abs_dir, "json")
        os.makedirs(json_dir, exist_ok=True)
        if novel.novel_path != folder:
            novel.novel_path = folder
            novel.save(update_fields=["novel_path"])
        source = NovelFromSource.objects.create(
            novel=novel,
            external_source=ext,
            title=folder.title(),
            source_url=f"http://{ext.source_name}/{folder}",
            source_folder=ext.source_name,
            source_slug=ext.source_name,
            language="en",
            status="Ongoing",
            synopsis="",
        )
        for number, body in bodies.items():
            with open(
                os.path.join(json_dir, f"{number:05}.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump({"title": f"Chapter {number}", "body": body}, fh)
            Chapter.objects.create(
                novel_from_source=source,
                chapter_id=number,
                url=f"{source.source_url}/ch{number}",
                title=f"Chapter {number}",
            )
        refresh_chapter_stats([source.pk])
        source.refresh_from_db()
        if archived:
            open(os.path.join(abs_dir, "json.7z"), "wb").close()
            shutil.rmtree(json_dir)
        return source

    def _prune_command(self) -> Any:
        cmd = cast(Any, Command())
        cmd.apply = False
        cmd.limit = 0
        cmd.percent = 100
        cmd.force = False
        cmd.sleep = 0
        cmd.root = self.tmp
        cmd.trash_root = os.path.join(self.tmp, ".prune_trash")
        cmd.examined = 0
        cmd.deleted = 0
        cmd.cursor = {}
        cmd.cursor_scope = "-|100"
        cmd.age_cutoff = timezone.now() - timedelta(days=7)
        cmd.stdout = StringIO()
        return cmd

    @staticmethod
    def _ext_names() -> dict[int, str]:
        return {
            ext.id: normalize_source_name(ext.source_name)
            for ext in ExternalSource.objects.all()
        }


class PhaseTwoRepairTests(PruneFixtureBase):
    def _archived_source(self, slug: str, bodies: dict[int, str]) -> NovelFromSource:
        novel = self._novel(slug)
        source = self._text_source(
            novel,
            ExternalSource.objects.create(source_name=f"{slug}-site"),
            slug,
            bodies,
            archived=True,
        )
        source.chapters.update(has_content=False)
        return source

    def _members(self, numbers: Iterable[int]) -> dict[str, bytes]:
        return {
            f"json/{n:05}.json": json.dumps(
                {"title": f"c{n}", "body": _words("r", n)}
            ).encode("utf-8")
            for n in numbers
        }

    def test_dry_run_changes_nothing_and_creates_no_json_folder(self) -> None:
        source = self._archived_source(
            "repair-dry", {1: _words("r", 1), 2: _words("r", 2)}
        )

        cmd = self._prune_command()
        with (
            patch.object(
                chapter_utils,
                "iter_source_chapters",
                wraps=chapter_utils.iter_source_chapters,
            ) as spy,
            _archive(self._members((1, 2))),
        ):
            cmd._phase_empty_sources()

        self.assertEqual(spy.call_count, 1)
        self.assertEqual(source.chapters.filter(has_content=True).count(), 0)
        self.assertFalse(
            os.path.exists(
                os.path.join(self.tmp, cast(str, source.source_path), "json")
            )
        )
        self.assertIn("content present on disk", cmd.stdout.getvalue())

    def test_apply_repairs_has_content_without_extracting(self) -> None:
        source = self._archived_source(
            "repair-apply", {1: _words("r", 1), 2: _words("r", 2)}
        )

        cmd = self._prune_command()
        cmd.apply = True
        with (
            patch.object(
                chapter_utils,
                "iter_source_chapters",
                wraps=chapter_utils.iter_source_chapters,
            ) as spy,
            _archive(self._members((1, 2))),
        ):
            cmd._phase_empty_sources()

        self.assertEqual(spy.call_count, 1)
        self.assertEqual(source.chapters.filter(has_content=True).count(), 2)
        self.assertFalse(
            os.path.exists(
                os.path.join(self.tmp, cast(str, source.source_path), "json")
            )
        )
        self.assertTrue(NovelFromSource.objects.filter(pk=source.pk).exists())
        # The repair flipped has_content, so the stored available count follows it.
        source.refresh_from_db()
        self.assertEqual(source.available_chapters_count, 2)

    def test_unreadable_archive_keeps_source(self) -> None:
        source = self._archived_source("unreadable", {1: _words("r", 1)})
        cmd = self._prune_command()
        cmd.apply = True
        with _archive_failing():
            cmd._phase_empty_sources()

        self.assertIn("unreadable", cmd.stdout.getvalue())
        self.assertTrue(NovelFromSource.objects.filter(pk=source.pk).exists())

    def test_a_v3_source_named_by_key_is_not_empty(self) -> None:
        """A body is ``json/<sha1(key)[:16]>.json`` since bodies are key-named: a position-named read sees none.

        Phase 2 must ask by ``body_ref``, or a readable v3 source looks genuinely empty
        and is deleted.
        """
        novel = self._novel("key-named")
        source = self._text_source(
            novel,
            ExternalSource.objects.create(source_name="keynamed-site"),
            "key-named",
            {1: _words("k", 1), 2: _words("k", 2)},
        )
        for chapter in source.chapters.all():
            name = f"json/body-{chapter.chapter_id:016x}.json"
            root = os.path.join(self.tmp, cast(str, source.source_path))
            os.replace(
                os.path.join(root, f"json/{chapter.chapter_id:05}.json"),
                os.path.join(root, name),
            )
            chapter.body_ref = name
            chapter.save(update_fields=["body_ref"])
        source.chapters.update(has_content=False)

        cmd = self._prune_command()
        cmd.apply = True
        cmd._phase_empty_sources()

        self.assertIn("content present on disk", cmd.stdout.getvalue())
        self.assertTrue(NovelFromSource.objects.filter(pk=source.pk).exists())
        self.assertEqual(source.chapters.filter(has_content=True).count(), 2)

    def test_zero_row_source_with_json_files_is_kept(self) -> None:
        novel = self._novel("zero-rows")
        source = self._text_source(
            novel,
            ExternalSource.objects.create(source_name="zerosite"),
            "zero-rows",
            {},
        )
        with open(
            os.path.join(self.tmp, cast(str, source.source_path), "json", "00001.json"),
            "w",
            encoding="utf-8",
        ) as fh:
            json.dump({"title": "c1", "body": _words("z", 1)}, fh)

        cmd = self._prune_command()
        cmd.apply = True
        cmd._phase_empty_sources()

        self.assertIn("chapter files on disk but no rows", cmd.stdout.getvalue())
        self.assertTrue(NovelFromSource.objects.filter(pk=source.pk).exists())


class DeletionTests(PruneFixtureBase):
    def setUp(self) -> None:
        super().setUp()
        novel = self._novel("deletion")
        self.dead = self._text_source(
            novel,
            ExternalSource.objects.create(source_name="deletion-site"),
            "deletion",
            {1: _words("d", 1), 2: _words("d", 2)},
        )
        self.comment = Comment.objects.create(
            chapter=self.dead.chapters.order_by("chapter_id").last(),
            author_name="anon",
            message="hi",
        )
        self.abs_dead = os.path.join(self.tmp, cast(str, self.dead.source_path))

    def test_folder_moves_only_after_successful_delete(self) -> None:
        cmd = self._prune_command()
        cmd.apply = True
        rel = cast(
            str, self.dead.source_path
        )  # delete unlinks the folder from the row in memory
        self.assertTrue(cmd._delete_source_named(self.dead, "test"))

        self.assertFalse(os.path.isdir(self.abs_dead))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, ".prune_trash", rel)))

    def test_failed_delete_leaves_folder_in_place(self) -> None:
        cmd = self._prune_command()
        cmd.apply = True
        with patch.object(NovelFromSource, "delete", side_effect=RuntimeError("boom")):
            deleted = cmd._delete_source_named(self.dead, "test")

        self.assertFalse(deleted)
        self.assertTrue(os.path.isdir(self.abs_dead))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".prune_trash")))

    def test_move_to_trash_refuses_paths_outside_library(self) -> None:
        outside = tempfile.mkdtemp(prefix="lncrawl-outside-")
        self.addCleanup(shutil.rmtree, outside, True)
        cmd = self._prune_command()
        cmd.apply = True

        rel = os.path.relpath(outside, self.tmp)
        self.assertIsNone(cmd._move_to_trash(rel, FileJournal()))
        self.assertIsNone(cmd._move_to_trash("../x", FileJournal()))
        self.assertIsNone(cmd._move_to_trash(".", FileJournal()))
        self.assertTrue(os.path.isdir(outside))
