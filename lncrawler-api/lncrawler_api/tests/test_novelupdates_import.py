"""Tests for the NovelUpdates import service."""

import json
from typing import Any

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    NovelBookmark,
    NovelFromSource,
    ReadingHistory,
)
from lncrawler_api.tests.helpers import make_novel, payload


class NovelUpdatesImportTests(TestCase):
    """Read-only import of a NovelUpdates XML reading-list export."""

    SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<nu_readinglist>
<list>Reading (Manual)<series><title>D-Genesis</title><chp>v0c0</chp></series>
<series><title>Overgeared</title><chp>v0c1</chp></series>
<series><title>Kumo Desu ga, Nani ka?</title><chp>c823</chp></series>
<series><title>Untracked Thing</title><chp/></series>
</list>
<list>Completed<series><title>D-Genesis</title><chp/></series></list>
</nu_readinglist>"""

    def setUp(self) -> None:
        from lncrawler_api.models import Volume

        self.user = get_user_model().objects.create_user(
            username="importer", email="importer@example.com", password="pw12345!"
        )
        self.novel = make_novel(
            title="D-Genesis",
            slug="d-genesis",
            novel_path="d-genesis",
        )
        self.source = NovelFromSource.objects.create(
            novel=self.novel,
            external_source=ExternalSource.objects.create(source_name="Test"),
            title="D-Genesis",
            source_url="http://src/dgenesis",
            source_slug="d-genesis",
            language="en",
            status="Ongoing",
            synopsis="",
        )
        for number in (1, 823):
            Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=number,
                url=f"http://src/dgenesis/{number}",
                title=f"Chapter {number}",
            )
        Volume.objects.create(
            novel_from_source=self.source, volume_id=1, title="Vol 1", start_chapter=1
        )

    def test_parse_chp_forms(self) -> None:
        from lncrawler_api.services.novelupdates_import_service import parse_chp

        self.assertEqual(parse_chp("v0c0"), (0, 0))
        self.assertEqual(parse_chp("v0c1"), (0, 1))
        self.assertEqual(parse_chp("c823"), (0, 823))
        self.assertEqual(parse_chp("57"), (0, 57))
        self.assertEqual(parse_chp("v2c5"), (2, 5))
        self.assertEqual(parse_chp(""), (0, 0))
        self.assertEqual(parse_chp(None), (0, 0))

    def test_folder_name_strips_manual_suffix(self) -> None:
        from lncrawler_api.services.novelupdates_import_service import folder_name_for

        self.assertEqual(folder_name_for("Reading (Manual)"), "Reading")
        self.assertEqual(folder_name_for("Completed"), "Completed")

    def test_parse_reads_lists_titles_and_progress(self) -> None:
        from lncrawler_api.services.novelupdates_import_service import parse_nu_export

        entries = parse_nu_export(self.SAMPLE.encode("utf-8"))
        self.assertEqual(len(entries), 5)
        self.assertEqual(entries[0]["list_name"], "Reading (Manual)")
        self.assertEqual(entries[0]["title"], "D-Genesis")
        self.assertEqual(entries[2]["chapter"], 823)
        self.assertEqual(entries[3]["chapter"], 0)
        self.assertEqual(entries[4]["list_name"], "Completed")

    def test_parse_rejects_foreign_xml(self) -> None:
        from lncrawler_api.services.novelupdates_import_service import (
            InvalidImport,
            parse_nu_export,
        )

        with self.assertRaises(InvalidImport):
            parse_nu_export(b"<foo><bar/></foo>")

    def test_parse_endpoint_matches_by_title(self) -> None:
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.user)
        response = self.client.post(
            reverse("parse_novelupdates_import"),
            data={
                "file": SimpleUploadedFile(
                    "nu.xml",
                    self.SAMPLE.encode("utf-8"),
                    content_type="application/xml",
                )
            },
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["count"], 5)
        first = payload(response)["entries"][0]
        self.assertEqual(first["title"], "D-Genesis")
        self.assertEqual(first["status"], "matched")
        self.assertEqual(first["folder"], "Reading")
        entries = {entry["title"]: entry for entry in payload(response)["entries"]}
        self.assertEqual(entries["Untracked Thing"]["status"], "unmatched")

    def test_parse_serializes_a_shared_novel_once(self) -> None:
        from unittest.mock import patch

        from django.core.files.uploadedfile import SimpleUploadedFile

        from lncrawler_api.serializers.novels_serializers import NovelSerializer

        self.client.force_login(self.user)
        counts: dict[Any, int] = {}
        original = NovelSerializer.to_representation

        def counting(serializer: NovelSerializer, instance: Any) -> Any:
            counts[instance.pk] = counts.get(instance.pk, 0) + 1
            return original(serializer, instance)

        with patch.object(NovelSerializer, "to_representation", counting):
            response = self.client.post(
                reverse("parse_novelupdates_import"),
                data={
                    "file": SimpleUploadedFile(
                        "nu.xml",
                        self.SAMPLE.encode("utf-8"),
                        content_type="application/xml",
                    )
                },
            )
        self.assertEqual(response.status_code, 200, payload(response))
        # The sample lists D-Genesis twice; both entries reuse one serialization.
        self.assertEqual(counts.get(self.novel.pk), 1)
        entries = payload(response)["entries"]
        matched = [e for e in entries if e["title"] == "D-Genesis"]
        self.assertEqual(len(matched), 2)
        self.assertEqual(matched[0]["novel"], matched[1]["novel"])

    def _apply(
        self, entries: list[Any]
    ) -> Any:  # test-client response (django-stubs gap, cf. helpers.payload)
        self.client.force_login(self.user)
        return self.client.post(
            reverse("apply_novelupdates_import"),
            data=json.dumps({"entries": entries}),
            content_type="application/json",
        )

    def test_apply_creates_bookmark_folder_and_progress(self) -> None:
        response = self._apply(
            [
                {
                    "novel_id": str(self.novel.id),
                    "folder": "Reading",
                    "volume": 0,
                    "chapter": 823,
                }
            ]
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["bookmarked"], 1)
        self.assertEqual(payload(response)["folders_created"], 1)
        self.assertEqual(payload(response)["progress_set"], 1)

        bookmark = NovelBookmark.objects.get(user=self.user, novel=self.novel)
        assert bookmark.folder is not None  # narrowing for mypy
        self.assertEqual(bookmark.folder.name, "Reading")
        history = ReadingHistory.objects.get(user=self.user, novel=self.novel)
        assert history.current_chapter is not None  # narrowing for mypy
        self.assertEqual(history.current_chapter.chapter_id, 823)

        again = self._apply([{"novel_id": str(self.novel.id), "chapter": 823}])
        self.assertEqual(payload(again)["already_bookmarked"], 1)
        self.assertEqual(payload(again)["bookmarked"], 0)

    def test_apply_volume_fallback_uses_start_chapter(self) -> None:
        response = self._apply(
            [{"novel_id": str(self.novel.id), "volume": 1, "chapter": 0}]
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["progress_set"], 1)
        history = ReadingHistory.objects.get(user=self.user, novel=self.novel)
        assert history.current_chapter is not None  # narrowing for mypy
        self.assertEqual(history.current_chapter.chapter_id, 1)

    def test_apply_requires_authentication(self) -> None:
        response = self.client.post(
            reverse("apply_novelupdates_import"),
            data=json.dumps({"entries": []}),
            content_type="application/json",
        )
        self.assertIn(response.status_code, (401, 403))

    def test_parse_requires_authentication(self) -> None:
        response = self.client.post(reverse("parse_novelupdates_import"))
        self.assertIn(response.status_code, (401, 403))

    def test_apply_rejects_non_dict_entries(self) -> None:
        response = self._apply(
            [1, "x", None, {"novel_id": str(self.novel.id), "chapter": 1}]
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(NovelBookmark.objects.exists())

    def test_apply_rejects_invalid_entry_fields(self) -> None:
        cases: list[list[Any]] = [
            [{"novel_id": "not-a-uuid"}],
            [{"chapter": 1}],
            [{"novel_id": str(self.novel.id), "chapter": -1}],
            [{"novel_id": str(self.novel.id), "volume": "abc"}],
            [{"novel_id": str(self.novel.id), "folder": "x" * 256}],
        ]
        for entries in cases:
            with self.subTest(entries=entries):
                response = self._apply(entries)
                self.assertEqual(response.status_code, 400)
        self.assertFalse(NovelBookmark.objects.exists())

    def test_apply_skips_an_unknown_novel(self) -> None:
        import uuid

        response = self._apply([{"novel_id": str(uuid.uuid4()), "chapter": 1}])
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["bookmarked"], 0)
        self.assertEqual(payload(response)["skipped"], 1)

    def test_parse_rejects_a_missing_file(self) -> None:
        self.client.force_login(self.user)
        response = self.client.post(reverse("parse_novelupdates_import"), data={})
        self.assertEqual(response.status_code, 400)

    def test_apply_does_not_regress_progress(self) -> None:
        ReadingHistory.objects.create(
            user=self.user,
            novel=self.novel,
            source=self.source,
            current_chapter=Chapter.objects.get(
                novel_from_source=self.source, chapter_id=823
            ),
        )
        response = self._apply([{"novel_id": str(self.novel.id), "chapter": 1}])
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["progress_set"], 0)
        history = ReadingHistory.objects.get(user=self.user, novel=self.novel)
        assert history.current_chapter is not None  # narrowing for mypy
        self.assertEqual(history.current_chapter.chapter_id, 823)

    def test_exact_match_lowers_titles_in_the_database(self) -> None:
        """Greek final sigma and Turkish İ: Python and Postgres lower differently.

        ``'ΟΣ'.lower()`` ends in a final sigma (``'ος'``) where Postgres
        ``lower`` gives ``'οσ'``, and ``'İ'`` lowers to ``'i`` + combining
        dot in Python but plain ``'i'`` in Postgres. Lowering the input
        titles in Python lost both exact hits (the old ``__iexact`` query
        lowered both sides in the database and found them).
        """
        from lncrawler_api.services.novelupdates_import_service import match_entries

        cases = [
            ("greek-sigma", "ΟΣ"),
            ("turkish-i", "İstanbul"),
        ]
        novels = {
            title: make_novel(title=title, slug=slug, novel_path=slug)
            for slug, title in cases
        }

        entries = match_entries([{"title": title} for _slug, title in cases])

        for entry in entries:
            self.assertEqual(entry["status"], "matched", entry["title"])
            self.assertEqual(entry["novel"].pk, novels[entry["title"]].pk)

    def test_parse_ambiguous_when_titles_collide(self) -> None:
        from django.core.files.uploadedfile import SimpleUploadedFile

        make_novel(title="D-Genesis", slug="d-genesis-2", novel_path="d-genesis-2")
        self.client.force_login(self.user)
        sample = (
            b"<nu_readinglist><list>Reading<series><title>D-Genesis</title>"
            b"<chp/></series></list></nu_readinglist>"
        )
        response = self.client.post(
            reverse("parse_novelupdates_import"),
            data={
                "file": SimpleUploadedFile(
                    "nu.xml", sample, content_type="application/xml"
                )
            },
        )
        self.assertEqual(response.status_code, 200, payload(response))
        entry = payload(response)["entries"][0]
        self.assertEqual(entry["status"], "ambiguous")
        self.assertIsNone(entry["novel"])
        self.assertEqual(len(entry["candidates"]), 2)
