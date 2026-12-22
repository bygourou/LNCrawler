"""Tests for the NovelUpdates import service."""

import json
import uuid
from typing import Any, cast

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from auth_app.models import ApiToken, CustomUser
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

        self.user = CustomUser.objects.create_user(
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
            reverse("api:parse_novelupdates_import"),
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

        from lncrawler_api.payloads.novels import NovelPayload

        self.client.force_login(self.user)
        counts: dict[Any, int] = {}
        original = NovelPayload.build

        def counting(payload: NovelPayload, instance: Any) -> Any:
            counts[instance.pk] = counts.get(instance.pk, 0) + 1
            return original(payload, instance)

        with patch.object(NovelPayload, "build", counting):
            response = self.client.post(
                reverse("api:parse_novelupdates_import"),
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
            reverse("api:apply_novelupdates_import"),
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
            reverse("api:apply_novelupdates_import"),
            data=json.dumps({"entries": []}),
            content_type="application/json",
        )
        self.assertIn(response.status_code, (401, 403))

    def test_parse_requires_authentication(self) -> None:
        response = self.client.post(reverse("api:parse_novelupdates_import"))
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

        from lncrawler_api.models import LibraryFolder

        response = self._apply(
            [{"novel_id": str(uuid.uuid4()), "chapter": 1, "folder": "Ghost"}]
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["bookmarked"], 0)
        self.assertEqual(payload(response)["skipped"], 1)
        # A skipped novel creates neither bookmark nor folder.
        self.assertEqual(payload(response)["folders_created"], 0)
        self.assertFalse(LibraryFolder.objects.exists())

    def test_apply_folders_created_in_entry_order(self) -> None:
        from lncrawler_api.models import LibraryFolder

        # Same novel twice (its second bookmark reuses the first, as
        # in the frontend replay): both folders are still created, in
        # the order first seen.
        response = self._apply(
            [
                {"novel_id": str(self.novel.id), "folder": "b"},
                {"novel_id": str(self.novel.id), "folder": "a"},
            ]
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["folders_created"], 2)
        # All import folders sit at position=0, so the library's
        # (position, created_at) listing is creation order: entry
        # order (what clients already get), not alphabetical.
        names = [
            folder.name
            for folder in LibraryFolder.objects.filter(user=self.user).order_by(
                "position", "created_at"
            )
        ]
        self.assertEqual(names, ["b", "a"])

    def test_apply_folder_created_by_concurrent_apply_is_reused(self) -> None:
        """A folder appearing between the preload and the bulk INSERT
        is reused, not shadowed by bulk_create's phantom return row."""
        from unittest.mock import patch

        from django.db.models.query import QuerySet

        from lncrawler_api.models import LibraryFolder

        original_bulk_create = QuerySet.bulk_create

        def racing_bulk_create(qs: Any, objs: Any, *args: Any, **kwargs: Any) -> Any:
            if qs.model is LibraryFolder and any(
                obj.name == "RaceFolder" for obj in objs
            ):
                LibraryFolder.objects.get_or_create(user=self.user, name="RaceFolder")
            return original_bulk_create(qs, objs, *args, **kwargs)

        with patch.object(QuerySet, "bulk_create", racing_bulk_create):
            response = self._apply(
                [{"novel_id": str(self.novel.id), "folder": "RaceFolder"}]
            )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["bookmarked"], 1)
        self.assertEqual(payload(response)["folders_created"], 0)
        folder = LibraryFolder.objects.get(user=self.user, name="RaceFolder")
        bookmark = NovelBookmark.objects.get(user=self.user, novel=self.novel)
        self.assertEqual(bookmark.folder_id, folder.pk)
        self.assertEqual(
            LibraryFolder.objects.filter(user=self.user, name="RaceFolder").count(),
            1,
        )

    def test_parse_rejects_a_missing_file(self) -> None:
        self.client.force_login(self.user)
        response = self.client.post(reverse("api:parse_novelupdates_import"), data={})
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
            reverse("api:parse_novelupdates_import"),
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

    # -- Characterization of the two endpoints (pinned on the published API, kept on
    # Ninja). Literal paths keep these valid across the port.

    PARSE_URL = "/imports/novelupdates/parse/"
    APPLY_URL = "/imports/novelupdates/apply/"

    def _file(self, content: bytes, name: str = "nu.xml") -> SimpleUploadedFile:
        return SimpleUploadedFile(name, content, content_type="text/xml")

    def _invalid(
        self, detail: str, errors: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"detail": detail, "code": "invalid"}
        if errors is not None:
            body["errors"] = errors
        return body

    def test_anonymous_is_401_with_token_scheme(self) -> None:
        expected = {
            "detail": "Authentication credentials were not provided.",
            "code": "not_authenticated",
        }
        for url, kwargs in (
            (self.PARSE_URL, {"data": {"file": self._file(self.SAMPLE.encode())}}),
            (self.PARSE_URL, {}),
            (
                self.APPLY_URL,
                {
                    "data": json.dumps({"entries": []}),
                    "content_type": "application/json",
                },
            ),
        ):
            with self.subTest(url=url):
                response = self.client.post(url, **cast(Any, kwargs))
                self.assertEqual(response.status_code, 401)
                self.assertEqual(payload(response), expected)
                self.assertEqual(response.headers["WWW-Authenticate"], "Token")

    def test_token_auth_and_bad_token(self) -> None:
        key = ApiToken.objects.create(user=self.user).key
        ok = self.client.post(
            self.APPLY_URL,
            data=json.dumps({"entries": []}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Token {key}",
        )
        self.assertEqual(ok.status_code, 200, payload(ok))
        bad = self.client.post(
            self.APPLY_URL,
            data=json.dumps({"entries": []}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Token bogus",
        )
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(
            payload(bad), {"detail": "Invalid token.", "code": "authentication_failed"}
        )
        self.assertEqual(bad.headers["WWW-Authenticate"], "Token")

    def test_parse_missing_file(self) -> None:
        self.client.force_login(self.user)
        expected = self._invalid(
            "No file was submitted.", {"file": ["No file was submitted."]}
        )
        for label, kwargs in (
            ("multipart empty", {"data": {}}),
            ("no body", {}),
            (
                "json empty object",
                {"data": json.dumps({}), "content_type": "application/json"},
            ),
            (
                "urlencoded without file",
                {
                    "data": "other=1",
                    "content_type": "application/x-www-form-urlencoded",
                },
            ),
        ):
            with self.subTest(label=label):
                response = self.client.post(self.PARSE_URL, **cast(Any, kwargs))
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)

    def test_parse_file_must_be_a_file(self) -> None:
        self.client.force_login(self.user)
        message = (
            "The submitted data was not a file. Check the encoding type on the form."
        )
        expected = self._invalid(message, {"file": [message]})
        cases = (
            ("multipart text", {"data": {"file": "hello"}}),
            (
                "urlencoded text",
                {
                    "data": "file=hello",
                    "content_type": "application/x-www-form-urlencoded",
                },
            ),
            (
                "json string",
                {
                    "data": json.dumps({"file": "hello"}),
                    "content_type": "application/json",
                },
            ),
            (
                "json int",
                {"data": json.dumps({"file": 123}), "content_type": "application/json"},
            ),
            (
                "json empty string",
                {"data": json.dumps({"file": ""}), "content_type": "application/json"},
            ),
        )
        for label, kwargs in cases:
            with self.subTest(label=label):
                response = self.client.post(self.PARSE_URL, **cast(Any, kwargs))
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        null_file = self.client.post(
            self.PARSE_URL,
            data=json.dumps({"file": None}),
            content_type="application/json",
        )
        self.assertEqual(null_file.status_code, 400)
        self.assertEqual(
            payload(null_file),
            self._invalid(
                "This field may not be null.", {"file": ["This field may not be null."]}
            ),
        )

    def test_parse_empty_and_too_large_files(self) -> None:
        self.client.force_login(self.user)
        empty = self.client.post(self.PARSE_URL, {"file": self._file(b"")})
        self.assertEqual(empty.status_code, 400)
        self.assertEqual(
            payload(empty),
            self._invalid(
                "The submitted file is empty.",
                {"file": ["The submitted file is empty."]},
            ),
        )
        big = self.client.post(
            self.PARSE_URL, {"file": self._file(b"x" * (5 * 1024 * 1024 + 1))}
        )
        self.assertEqual(big.status_code, 400)
        self.assertEqual(
            payload(big),
            self._invalid(
                "The uploaded file is too large (max 5 MB).",
                {"file": ["The uploaded file is too large (max 5 MB)."]},
            ),
        )

    def test_parse_accepts_a_file_over_the_memory_upload_limit(self) -> None:
        # 3 MB of XML comment: over Django's DATA_UPLOAD_MAX_MEMORY_SIZE
        # (2.5 MB) but under the 5 MB import cap. The upload must stream
        # through the upload handlers, not be read whole as request.body.
        self.client.force_login(self.user)
        content = (
            b"<nu_readinglist><!--" + b"x" * 3_000_000 + b"--><list>Reading"
            b"<series><title>Untracked Thing</title><chp/></series></list>"
            b"</nu_readinglist>"
        )
        response = self.client.post(self.PARSE_URL, {"file": self._file(content)})
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["count"], 1)

    def test_parse_rejects_garbage_and_foreign_content(self) -> None:
        self.client.force_login(self.user)
        cases = (
            (b"\xff\xfe not xml <<<", "This is not a valid XML file."),
            (b"hello world", "This is not a valid XML file."),
            (
                b"<foo><bar/></foo>",
                "This does not look like a NovelUpdates reading-list export.",
            ),
            (
                b"<nu_readinglist><list>Reading</list></nu_readinglist>",
                "No series were found in this export.",
            ),
        )
        for content, detail in cases:
            with self.subTest(detail=detail):
                response = self.client.post(
                    self.PARSE_URL, {"file": self._file(content)}
                )
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response), {"detail": detail, "code": "invalid_import"}
                )

    def test_parse_non_object_and_malformed_bodies(self) -> None:
        self.client.force_login(self.user)
        cases = (
            ("[]", "Invalid data. Expected a dictionary, but got list."),
            ('"x"', "Invalid data. Expected a dictionary, but got str."),
            ("123", "Invalid data. Expected a dictionary, but got int."),
            ("true", "Invalid data. Expected a dictionary, but got bool."),
            ("null", "No data provided"),
        )
        for raw, detail in cases:
            with self.subTest(raw=raw):
                response = self.client.post(
                    self.PARSE_URL, data=raw, content_type="application/json"
                )
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), self._invalid(detail))
        malformed = self.client.post(
            self.PARSE_URL, data="{oops", content_type="application/json"
        )
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(payload(malformed)["code"], "parse_error")
        self.assertTrue(payload(malformed)["detail"].startswith("JSON parse error - "))

    def test_parse_with_token_header(self) -> None:
        key = ApiToken.objects.create(user=self.user).key
        response = self.client.post(
            self.PARSE_URL,
            {"file": self._file(self.SAMPLE.encode())},
            HTTP_AUTHORIZATION=f"Token {key}",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["count"], 5)

    def _apply_raw(self, raw: str) -> Any:
        self.client.force_login(self.user)
        return self.client.post(
            self.APPLY_URL, data=raw, content_type="application/json"
        )

    def test_apply_requires_entries(self) -> None:
        expected = self._invalid(
            "This field is required.", {"entries": ["This field is required."]}
        )
        for raw in ("{}", json.dumps({"foo": 1})):
            with self.subTest(raw=raw):
                response = self._apply_raw(raw)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        # Characterization (accepted, pinned; same as reviews): a
        # zero-byte body never reaches the view (Ninja reports the
        # missing payload), so it collapses to the generic invalid
        # body instead of the entries-required error. Still a 400.
        empty = self._apply_raw("")
        self.assertEqual(empty.status_code, 400)
        self.assertEqual(payload(empty), self._invalid("Invalid input."))

    def test_apply_non_object_bodies(self) -> None:
        cases = (
            ("[]", "Invalid data. Expected a dictionary, but got list."),
            ('"x"', "Invalid data. Expected a dictionary, but got str."),
            ("123", "Invalid data. Expected a dictionary, but got int."),
            ("true", "Invalid data. Expected a dictionary, but got bool."),
            ("null", "No data provided"),
        )
        for raw, detail in cases:
            with self.subTest(raw=raw):
                response = self._apply_raw(raw)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), self._invalid(detail))
        malformed = self._apply_raw("{not json")
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(payload(malformed)["code"], "parse_error")
        self.assertTrue(payload(malformed)["detail"].startswith("JSON parse error - "))

    def test_media_type_differences(self) -> None:
        self.client.force_login(self.user)
        # Parse answers 415 for an unclaimed media type, as it always has.
        plain = self.client.post(
            self.PARSE_URL, data=b"hello", content_type="text/plain"
        )
        self.assertEqual(plain.status_code, 415)
        self.assertEqual(
            payload(plain),
            {
                "detail": 'Unsupported media type "text/plain" in request.',
                "code": "unsupported_media_type",
            },
        )
        # A present body with no Content-Type matched no parser:
        # 415 for "". An empty body parsed as empty data ("no file").
        no_type = self.client.post(self.PARSE_URL, data=b"hello", content_type="")
        self.assertEqual(no_type.status_code, 415)
        self.assertEqual(
            payload(no_type),
            {
                "detail": 'Unsupported media type "" in request.',
                "code": "unsupported_media_type",
            },
        )
        empty_no_type = self.client.post(self.PARSE_URL, data=b"", content_type="")
        self.assertEqual(empty_no_type.status_code, 400, payload(empty_no_type))
        self.assertEqual(
            payload(empty_no_type),
            self._invalid(
                "No file was submitted.", {"file": ["No file was submitted."]}
            ),
        )
        # Characterization (accepted, pinned; same as friends/chat/
        # downloader): apply is JSON-only now, so text/plain carrying
        # JSON parses anyway (the published API answered 415) and a form body is a JSON
        # parse error (the published API read it as form data). The frontend sends
        # JSON, so neither is reachable from the UI.
        accepted = self.client.post(
            self.APPLY_URL,
            data=json.dumps({"entries": []}),
            content_type="text/plain",
        )
        self.assertEqual(accepted.status_code, 200, payload(accepted))
        form = self.client.post(self.APPLY_URL, data={"entries": "[]"})
        self.assertEqual(form.status_code, 400)
        self.assertEqual(payload(form)["code"], "parse_error")

    def test_parse_bad_content_length_without_content_type(self) -> None:
        # A non-integer CONTENT_LENGTH reads as 0: "no file", not a 415.
        self.client.force_login(self.user)
        response = self.client.post(
            self.PARSE_URL, data=b"hello", content_type="", CONTENT_LENGTH="abc"
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            self._invalid(
                "No file was submitted.", {"file": ["No file was submitted."]}
            ),
        )

    def test_apply_entries_must_be_a_list(self) -> None:
        cases = (
            (None, "This field may not be null."),
            (
                {"novel_id": str(uuid.uuid4())},
                'Expected a list of items but got type "dict".',
            ),
            ("abc", 'Expected a list of items but got type "str".'),
            (5, 'Expected a list of items but got type "int".'),
            (True, 'Expected a list of items but got type "bool".'),
        )
        for entries, message in cases:
            with self.subTest(entries=entries):
                response = self._apply_raw(json.dumps({"entries": entries}))
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response), self._invalid(message, {"entries": [message]})
                )

    def test_apply_entry_must_be_an_object(self) -> None:
        cases: tuple[tuple[Any, str, str], ...] = (
            (
                1,
                "Invalid data. Expected a dictionary, but got int.",
                "entries.0.non_field_errors",
            ),
            (
                "x",
                "Invalid data. Expected a dictionary, but got str.",
                "entries.0.non_field_errors",
            ),
            (
                [],
                "Invalid data. Expected a dictionary, but got list.",
                "entries.0.non_field_errors",
            ),
            (None, "This field may not be null.", "entries.0"),
        )
        for entry, message, key in cases:
            with self.subTest(entry=entry):
                response = self._apply_raw(json.dumps({"entries": [entry]}))
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response), self._invalid(message, {key: [message]})
                )
        self.assertFalse(NovelBookmark.objects.exists())

    def test_apply_entry_field_errors_carry_their_index(self) -> None:
        novel_id = str(self.novel.id)
        cases = (
            ([{"chapter": 1}], "entries.0.novel_id", "This field is required."),
            ([{"novel_id": None}], "entries.0.novel_id", "This field may not be null."),
            (
                [{"novel_id": "not-a-uuid"}],
                "entries.0.novel_id",
                "Must be a valid UUID.",
            ),
            ([{"novel_id": 1.5}], "entries.0.novel_id", "Must be a valid UUID."),
            (
                [{"novel_id": novel_id, "folder": None}],
                "entries.0.folder",
                "This field may not be null.",
            ),
            (
                [{"novel_id": novel_id, "folder": True}],
                "entries.0.folder",
                "Not a valid string.",
            ),
            (
                [{"novel_id": novel_id, "folder": []}],
                "entries.0.folder",
                "Not a valid string.",
            ),
            (
                [{"novel_id": novel_id, "folder": "x" * 256}],
                "entries.0.folder",
                "Ensure this field has no more than 255 characters.",
            ),
            (
                [{"novel_id": novel_id, "chapter": None}],
                "entries.0.chapter",
                "This field may not be null.",
            ),
            (
                [{"novel_id": novel_id, "chapter": -1}],
                "entries.0.chapter",
                "Ensure this value is greater than or equal to 0.",
            ),
            (
                [{"novel_id": novel_id, "chapter": 2**31}],
                "entries.0.chapter",
                "Ensure this value is less than or equal to 2147483647.",
            ),
            (
                [{"novel_id": novel_id, "chapter": "abc"}],
                "entries.0.chapter",
                "A valid integer is required.",
            ),
            (
                [{"novel_id": novel_id, "chapter": 1.5}],
                "entries.0.chapter",
                "A valid integer is required.",
            ),
            (
                [{"novel_id": novel_id, "chapter": True}],
                "entries.0.chapter",
                "A valid integer is required.",
            ),
            (
                [{"novel_id": novel_id, "chapter": ""}],
                "entries.0.chapter",
                "A valid integer is required.",
            ),
            (
                [{"novel_id": novel_id, "volume": -1}],
                "entries.0.volume",
                "Ensure this value is greater than or equal to 0.",
            ),
        )
        for entries, key, message in cases:
            with self.subTest(key=key, entries=entries):
                response = self._apply_raw(json.dumps({"entries": entries}))
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response), self._invalid(message, {key: [message]})
                )
        self.assertFalse(NovelBookmark.objects.exists())

    def test_apply_second_entry_errors_are_indexed(self) -> None:
        response = self._apply_raw(
            json.dumps(
                {
                    "entries": [
                        {"novel_id": str(self.novel.id), "chapter": 1},
                        {"novel_id": "bad", "chapter": -1},
                    ]
                }
            )
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response)["errors"],
            {
                "entries.1.novel_id": ["Must be a valid UUID."],
                "entries.1.chapter": [
                    "Ensure this value is greater than or equal to 0."
                ],
            },
        )
        self.assertFalse(NovelBookmark.objects.exists())

    def test_apply_accepts_text_coercions_and_extra_keys(self) -> None:
        # The published API coerced these instead of rejecting: numeric folder, string/
        # floaty integers, int novel_id, unknown keys ignored.
        response = self._apply_raw(
            json.dumps(
                {
                    "entries": [
                        {
                            "novel_id": str(self.novel.id),
                            "folder": 123,
                            "chapter": "823",
                            "volume": 2.0,
                            "unknown": "ignored",
                        }
                    ],
                    "also_unknown": 1,
                }
            )
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["bookmarked"], 1)
        int_id = self._apply_raw(json.dumps({"entries": [{"novel_id": 123}]}))
        self.assertEqual(int_id.status_code, 200, payload(int_id))
        self.assertEqual(payload(int_id)["skipped"], 1)

    def test_frontend_replay_parse_then_apply(self) -> None:
        """Replay NovelUpdatesImportPage.tsx exactly: multipart {file}, then
        apply entries built from parse output with folder trimmed-or-omitted
        (``folder.trim() || undefined``) and volume/chapter omitted when 0."""
        self.client.force_login(self.user)
        parsed = self.client.post(
            self.PARSE_URL, {"file": self._file(self.SAMPLE.encode())}
        )
        self.assertEqual(parsed.status_code, 200, payload(parsed))
        entries = payload(parsed)["entries"]
        frontend_entries = []
        for entry in entries:
            novel = entry["novel"]
            if novel is None:
                continue
            item: dict[str, Any] = {"novel_id": novel["id"]}
            folder = entry["folder"].strip()
            if folder:
                item["folder"] = folder
            if entry["volume"] > 0:
                item["volume"] = entry["volume"]
            if entry["chapter"] > 0:
                item["chapter"] = entry["chapter"]
            frontend_entries.append(item)
        # D-Genesis appears twice (Reading v0c0 -> no volume/chapter keys,
        # Completed -> no progress either); both rows are sent.
        self.assertEqual(len(frontend_entries), 2)
        self.assertEqual(
            frontend_entries[0], {"novel_id": str(self.novel.id), "folder": "Reading"}
        )
        applied = self.client.post(
            self.APPLY_URL,
            data=json.dumps({"entries": frontend_entries}),
            content_type="application/json",
        )
        self.assertEqual(applied.status_code, 200, payload(applied))
        self.assertEqual(payload(applied)["bookmarked"], 1)
        self.assertEqual(payload(applied)["already_bookmarked"], 1)

    def test_frontend_replay_blank_folder_is_omitted(self) -> None:
        """A list named only ``(Manual)`` parses to folder ""; the
        frontend's ``trim() || undefined`` omits the key entirely."""
        self.client.force_login(self.user)
        sample = (
            b"<nu_readinglist><list>(Manual)<series><title>D-Genesis</title>"
            b"<chp>c1</chp></series></list></nu_readinglist>"
        )
        parsed = self.client.post(self.PARSE_URL, {"file": self._file(sample)})
        self.assertEqual(parsed.status_code, 200, payload(parsed))
        entry = payload(parsed)["entries"][0]
        self.assertEqual(entry["folder"], "")
        applied = self.client.post(
            self.APPLY_URL,
            data=json.dumps(
                {"entries": [{"novel_id": entry["novel"]["id"], "chapter": 1}]}
            ),
            content_type="application/json",
        )
        self.assertEqual(applied.status_code, 200, payload(applied))
        self.assertEqual(payload(applied)["bookmarked"], 1)
        self.assertEqual(payload(applied)["folders_created"], 0)
