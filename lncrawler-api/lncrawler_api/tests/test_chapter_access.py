"""``chapter_access``: the one way to a chapter's body and to the number readers see.

Every reader of a body goes through ``body_path`` and every
payload that shows a chapter goes through ``display_number``. These tests pin what the two
functions answer, and — the point of ``body_ref`` — *which file is opened*: a
renumbered legacy row must read its own body, not the file its new position names.
"""

import json
import os
import shutil
import subprocess
import tempfile
from decimal import Decimal
from typing import Any, cast
from unittest.mock import patch

from django.test import TestCase

from lncrawler_api.models import Chapter, ExternalSource
from lncrawler_api.payloads.chapters import ChapterPayload
from lncrawler_api.serializers import NovelSourceSerializer
from lncrawler_api.tests.helpers import MergeTestCase, make_novel, make_source
from lncrawler_api.utils import chapter_access, chapter_utils
from lncrawler_api.utils.chapter_utils import get_chapter

LOGGER = "lncrawler_api.utils.chapter_utils"


class ChapterAccessTests(TestCase):
    """The two entry points, on unsaved rows: no file and no query involved."""

    def test_a_read_with_neither_a_body_nor_a_position_is_simply_none(self) -> None:
        self.assertIsNone(get_chapter("/nonexistent"))
        self.assertIsNone(get_chapter(cast(str, None)))

    def test_an_unreadable_folder_logs_the_body_name_not_a_position(self) -> None:
        # A file where the source folder should be: the read fails before any lock is taken,
        # and the warning must name the body — most reads pass no position at all.
        with (
            tempfile.NamedTemporaryFile(suffix=".json") as handle,
            self.assertLogs(LOGGER, level="WARNING") as logs,
        ):
            self.assertIsNone(get_chapter(handle.name, 3))
        self.assertIn("json/00003.json", "\n".join(logs.output))


class ChapterBodyReadTests(MergeTestCase):
    """Real files: a chapter reads the body its ``body_ref`` names."""

    def setUp(self) -> None:
        super().setUp()
        self.novel = make_novel("Bodies", "bodies")
        self.source = self.make_source(
            self.novel,
            ExternalSource.objects.create(source_name="site"),
            title="Bodies",
            url="http://bodies/1",
            novel_folder="bodies",
            source_folder="site",
        )
        self.source_path = cast(str, self.source.absolute_source_path)

    def write_body(self, name: str, body: str) -> None:
        """Write ``json/<name>`` (a v3 key-named file or a legacy position-named one)."""
        json_dir = os.path.join(self.source_path, "json")
        os.makedirs(json_dir, exist_ok=True)
        with open(os.path.join(json_dir, name), "w", encoding="utf-8") as handle:
            json.dump({"title": name, "body": body}, handle)

    def chapter(self, **fields: Any) -> Chapter:
        return Chapter.objects.create(
            novel_from_source=self.source,
            url=f"http://bodies/{fields.get('chapter_id', 1)}",
            title="The Fool",
            **fields,
        )

    def test_a_body_ref_names_the_file_that_is_read(self) -> None:
        # A v3 body is named by its key, never by the position.
        self.write_body("00003.json", "the other chapter's body")
        self.write_body("0123456789abcdef.json", "this chapter's body")
        chapter = self.chapter(chapter_id=3, body_ref="json/0123456789abcdef.json")

        self.assertEqual(
            chapter_access.body_path(chapter), "json/0123456789abcdef.json"
        )
        self.assertEqual(chapter.body, "this chapter's body")
        self.assertEqual(
            get_chapter(
                self.source_path,
                body_path=chapter_access.body_path(chapter),
            ),
            {"title": "0123456789abcdef.json", "body": "this chapter's body"},
        )

    def test_a_renumbered_legacy_row_reads_its_own_body(self) -> None:
        # An import renumbers the row and writes the old file name in body_ref, so the
        # file does not move; the position-named file now belongs to another chapter.
        self.write_body("00003.json", "the chapter now at position 3")
        self.write_body("00007.json", "the renumbered chapter")
        chapter = self.chapter(chapter_id=3, body_ref="json/00007.json")

        self.assertEqual(chapter.body, "the renumbered chapter")
        # The position-based read, still used by the v2 importer, is unchanged.
        result = get_chapter(self.source_path, 3)
        assert result is not None
        self.assertEqual(result["body"], "the chapter now at position 3")

    def test_a_row_without_body_ref_reads_the_position_file(self) -> None:
        # A v2 row: body_ref NULL until an import writes it.
        self.write_body("00003.json", "position 3 body")
        chapter = self.chapter(chapter_id=3)

        self.assertIsNone(chapter.body_ref)
        self.assertEqual(chapter.body, "position 3 body")

    def test_display_title_shows_the_number_readers_see(self) -> None:
        self.assertEqual(
            self.chapter(chapter_id=1, number=Decimal("5.50")).display_title,
            "5.5. The Fool",
        )
        self.assertEqual(self.chapter(chapter_id=12).display_title, "12. The Fool")

    def test_a_body_ref_that_leaves_the_source_folder_is_refused(self) -> None:
        # `body_ref` comes from a crawl record and `Chapter.body` feeds a public payload: a
        # name that leaves the folder, is absolute, or looks like a 7z option is not read.
        outside = os.path.join(self.source_path, "..", "other", "meta.json")
        os.makedirs(os.path.dirname(outside), exist_ok=True)
        with open(outside, "w", encoding="utf-8") as handle:
            json.dump({"title": "x", "body": "another source's body"}, handle)
        self.write_body("00003.json", "the position file")
        chapter = self.chapter(chapter_id=3)

        cases = {
            "traversal": "json/../../other/meta.json",
            "absolute": os.path.join(self.source_path, "json", "00003.json"),
            "7z option": "-oX.json",
            # A bare name has no folder: it reads nothing, rather than falling into json/.
            "no json folder": "00003.json",
        }
        for label, name in cases.items():
            with self.subTest(label):
                chapter.body_ref = name
                with patch.object(
                    chapter_utils,
                    "_read_archive_member",
                    side_effect=AssertionError("an unsafe name must never reach 7z"),
                ):
                    self.assertIsNone(chapter.body)
                self.assertIsNone(get_chapter(self.source_path, body_path=name))

    def test_a_body_ref_inside_the_archive_is_read(self) -> None:
        # The name `body_path` gives is also the json.7z member: a cold source has no
        # loose `json/` folder at all.
        if not shutil.which("7z"):
            self.skipTest("7z not available")
        name = "0123456789abcdef.json"
        self.write_body(name, "archived body")
        self.write_body("00003.json", "the position file")
        subprocess.run(
            ["7z", "a", "-bso0", "json.7z", "json"],
            cwd=self.source_path,
            check=True,
            capture_output=True,
        )
        shutil.rmtree(os.path.join(self.source_path, "json"))
        chapter = self.chapter(chapter_id=3, body_ref=f"json/{name}")

        self.assertEqual(chapter.body, "archived body")
        self.assertEqual(
            get_chapter(
                self.source_path,
                body_path=chapter_access.body_path(chapter),
            ),
            {"title": name, "body": "archived body"},
        )


class ChapterNumberSerializerTests(TestCase):
    """The payloads that carry the new fields (the frontend only reads what it knows)."""

    def setUp(self) -> None:
        self.novel = make_novel("Payloads", "payloads")
        self.source = make_source(self.novel)

    def chapter(self, **fields: Any) -> Chapter:
        return Chapter.objects.create(
            novel_from_source=self.source,
            url="http://payloads/1",
            title="The Fool",
            **fields,
        )

    def test_chapter_card_and_content_carry_the_number(self) -> None:
        numbered = self.chapter(chapter_id=3, number=Decimal("5.50"))
        legacy = self.chapter(chapter_id=4)
        for profile in ("card", "content"):
            data = ChapterPayload(profile=profile).build(numbered)
            self.assertEqual(data["number"], 5.5, profile)
            # Unchanged for the frontend: the position stays, display_title still numbers it.
            self.assertEqual(data["chapter_id"], 3, profile)
            self.assertEqual(data["display_title"], "5.5. The Fool", profile)
        self.assertEqual(ChapterPayload(profile="card").build(legacy)["number"], 4)

    def test_source_detail_carries_genres_and_the_work_and_translation_types(
        self,
    ) -> None:
        from lncrawler_api.models import Tag

        fantasy = Tag.objects.create(name="Fantasy", is_genre=True)
        isekai = Tag.objects.create(name="Isekai", is_genre=True)
        dragons = Tag.objects.create(name="Dragons")
        self.source.tags.add(fantasy, isekai, dragons)
        self.source.genres.add(fantasy, isekai)
        self.source.work_type = "light_novel"
        self.source.translation_type = "mtl"
        self.source.save(update_fields=["work_type", "translation_type"])

        data = NovelSourceSerializer(self.source, profile="detail").data
        self.assertEqual(data["genres"], ["Fantasy", "Isekai"])
        # The detail profile splits the flagged tags out: only the plain tag stays in `tags`.
        self.assertEqual(data["tags"], ["Dragons"])
        self.assertEqual(data["work_type"], "light_novel")
        self.assertEqual(data["translation_type"], "mtl")

    def test_detail_genres_come_from_is_genre_tags_not_the_genres_link(self) -> None:
        from lncrawler_api.models import Tag

        # Pinned semantics: detail `genres` is tags intersect is_genre, not the genres M2M.
        flagged = Tag.objects.create(name="Fantasy", is_genre=True)
        plain = Tag.objects.create(name="Dragons")
        self.source.tags.add(flagged, plain)
        # The flagged tag has no genres link; the plain tag does.
        self.source.genres.add(plain)

        data = NovelSourceSerializer(self.source, profile="detail").data
        self.assertEqual(data["genres"], ["Fantasy"])
        self.assertEqual(data["tags"], ["Dragons"])

    def test_card_profile_keeps_the_full_tag_list(self) -> None:
        from lncrawler_api.models import Tag

        fantasy = Tag.objects.create(name="Fantasy", is_genre=True)
        dragons = Tag.objects.create(name="Dragons")
        self.source.tags.add(fantasy, dragons)

        data = NovelSourceSerializer(self.source, profile="card").data
        self.assertEqual(set(data["tags"]), {"Fantasy", "Dragons"})

    def test_a_disabled_source_is_dimmed_like_a_dead_one(self) -> None:
        # `dead` (the site is gone) and `disabled` (its crawler is off) both dim.
        rows = {}
        for status in ("alive", "dead", "disabled"):
            external = ExternalSource.objects.create(
                source_name=f"site-{status}", status=status
            )
            rows[status] = make_source(self.novel, external=external)

        flags = {
            status: NovelSourceSerializer(row, profile="summary").data["is_disabled"]
            for status, row in rows.items()
        }
        self.assertEqual(flags, {"alive": False, "dead": True, "disabled": True})
