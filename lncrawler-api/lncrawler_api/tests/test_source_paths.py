"""Stored paths are names relative to their parent.

The properties return the full paths the API always returned. A rename of the novel folder changes
``Novel.novel_path`` only; a source move changes ``novel`` and ``source_folder`` only.
"""

import os
import shutil
import tempfile

from django.test import TestCase, override_settings

from lncrawler_api.models import NovelFromSource
from lncrawler_api.services.novel_operations import file_journal, move_source_to_novel
from lncrawler_api.tests.helpers import bare_novel, make_source
from lncrawler_api.utils.media_utils import build_media_url


class PathTestCase(TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="lncrawl-source-paths-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        output = override_settings(LNCRAWL_OUTPUT_PATH=self.tmp)
        output.enable()
        self.addCleanup(output.disable)

    def write(self, *parts: str) -> str:
        path = os.path.join(self.tmp, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"x")
        return path


class SourcePathPropertyTests(PathTestCase):
    def test_missing_folder_or_file_gives_none(self) -> None:
        novel = bare_novel("lotm", "lotm")
        source = make_source(novel, source_folder=None, cover_file=None)

        self.assertIsNone(source.source_path)
        self.assertIsNone(source.cover_path)
        self.assertIsNone(source.cover_min_path)
        self.assertIsNone(source.overview_picture_path)
        self.assertIsNone(source.absolute_source_path)


class RenameAndMoveTests(PathTestCase):
    def test_renaming_the_novel_folder_moves_every_computed_path(self) -> None:
        novel = bare_novel("lotm", "lotm")
        source = make_source(
            novel,
            source_folder="site",
            cover_file="cover.jpg",
            cover_min_file="cover.min.webp",
            overview_picture_file="overview.jpg",
        )
        stored_before = NovelFromSource.objects.values().get(pk=source.pk)

        novel.novel_path = "lord of the mysteries"
        novel.save(update_fields=["novel_path"])

        renamed = NovelFromSource.objects.select_related("novel").get(pk=source.pk)
        folder = os.path.join("lord of the mysteries", "site")
        self.assertEqual(renamed.source_path, folder)
        self.assertEqual(renamed.cover_path, os.path.join(folder, "cover.jpg"))
        self.assertEqual(renamed.cover_min_path, os.path.join(folder, "cover.min.webp"))
        self.assertEqual(
            renamed.overview_picture_path, os.path.join(folder, "overview.jpg")
        )
        # Only the novel folder changed: the source row itself is untouched.
        self.assertEqual(
            NovelFromSource.objects.values().get(pk=source.pk), stored_before
        )

    def test_moving_a_source_changes_only_its_novel_and_folder(self) -> None:
        src_novel = bare_novel("alpha", "alpha")
        dst_novel = bare_novel("beta", "beta")
        source = make_source(
            src_novel,
            source_folder="site",
            cover_file="cover.jpg",
            cover_min_file="cover.min.webp",
            overview_picture_file="overview.jpg",
        )
        for name in ("cover.jpg", "cover.min.webp", "overview.jpg"):
            self.write("alpha", "site", name)
        before = dict(NovelFromSource.objects.values().get(pk=source.pk))

        source = NovelFromSource.objects.get(pk=source.pk)
        with file_journal() as files:
            move_source_to_novel(source, dst_novel, files=files)

        after = dict(NovelFromSource.objects.values().get(pk=source.pk))
        changed = {key for key in before if before[key] != after[key]}
        self.assertLessEqual(changed, {"novel_id", "source_slug", "updated_at"})
        self.assertEqual(after["novel_id"], dst_novel.pk)
        self.assertEqual(after["source_folder"], "site")
        self.assertTrue(
            os.path.isfile(os.path.join(self.tmp, "beta", "site", "cover.jpg"))
        )
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "alpha", "site")))

        moved = NovelFromSource.objects.select_related("novel").get(pk=source.pk)
        self.assertEqual(moved.cover_path, os.path.join("beta", "site", "cover.jpg"))
        assert moved.cover_path is not None
        media_url = build_media_url(moved.cover_path)
        assert media_url is not None
        self.assertIn("/beta/site/cover.jpg", media_url)

    def test_moving_a_source_into_a_folder_name_already_taken_changes_the_folder_too(
        self,
    ) -> None:
        src_novel = bare_novel("alpha", "alpha")
        dst_novel = bare_novel("beta", "beta")
        make_source(dst_novel, source_folder="site")
        source = make_source(src_novel, source_folder="site", cover_file="cover.jpg")
        self.write("alpha", "site", "cover.jpg")
        before = dict(NovelFromSource.objects.values().get(pk=source.pk))

        source = NovelFromSource.objects.get(pk=source.pk)
        with file_journal() as files:
            move_source_to_novel(source, dst_novel, files=files)

        after = dict(NovelFromSource.objects.values().get(pk=source.pk))
        changed = {key for key in before if before[key] != after[key]}
        self.assertLessEqual(
            changed, {"novel_id", "source_folder", "source_slug", "updated_at"}
        )
        self.assertNotEqual(after["source_folder"], "site")
        moved = NovelFromSource.objects.select_related("novel").get(pk=source.pk)
        self.assertEqual(
            moved.cover_path,
            os.path.join("beta", str(after["source_folder"]), "cover.jpg"),
        )
        assert moved.absolute_source_path is not None
        self.assertTrue(
            os.path.isfile(moved.absolute_source_path + os.sep + "cover.jpg")
        )
