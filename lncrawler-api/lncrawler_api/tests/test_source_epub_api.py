"""Source EPUB download/prepare: the HTTP contract of the two Ninja operations.

Pins what the DRF views answered -- status, body, the headers a client reads,
the validation/404/451 texts, anonymous vs token vs session callers and job
ownership. The literal texts were frozen from the DRF responses before the
port; the pending job body is compared key by key with DRF's field order.
"""

import os
import time
from collections.abc import Iterable
from typing import Any, cast
from unittest.mock import patch

from django.http import FileResponse
from django.test import Client, SimpleTestCase
from django.urls import reverse
from pydantic import BaseModel
from rest_framework.authtoken.models import Token

import lncrawler_api.routers  # noqa: F401 -- importing registers the Ninja routers on ninja_api
from api_project.ninja_api import ninja_api
from auth_app.models import CustomUser
from lncrawler_api.models import Chapter, ExternalSource, Job, Volume
from lncrawler_api.schemas.core import JobSearchResults, SelectedNovel
from lncrawler_api.services import epub_service
from lncrawler_api.services.epub_service import epub_job_key, run_epub_job
from lncrawler_api.tests.helpers import MergeTestCase, assert_same_json, make_novel

DOWNLOAD = "/novels/book/book/download/"
PREPARE = "/novels/book/book/download/prepare/"
EPUB = "application/epub+zip"
JOB_KEYS = [
    "id",
    "status",
    "status_display",
    "job_type",
    "query",
    "created_at",
    "updated_at",
    "progress",
    "total_items",
    "progress_unit",
    "progress_percentage",
    "search_results",
    "selected_novel",
    "output_path",
    "output_files",
    "error_message",
    "import_message",
]
VOLUME_400 = {
    "detail": "A valid integer is required.",
    "code": "invalid",
    "errors": {"volume": ["A valid integer is required."]},
}
VOLUME_404 = {"detail": "Volume not found for this source.", "code": "not_found"}
DMCA_451 = {
    "detail": "This work is unavailable due to a DMCA takedown request.",
    "code": "unavailable_for_legal_reasons",
}


def _streamed(response: object) -> bytes:
    """The bytes a FileResponse streams (Django serves a sync iterator for a local file)."""
    return b"".join(
        cast(Iterable[bytes], cast(FileResponse, response).streaming_content)
    )


def _null_snapshot(schema: type[BaseModel]) -> dict[str, None]:
    """An empty job snapshot as the shared Ninja Job schema renders it: every field null."""
    return {name: None for name in schema.model_fields}


def _pending_body(job: Job) -> dict[str, Any]:
    """The 202 body for a fresh build job.

    DRF rendered the empty ``search_results``/``selected_novel`` snapshots as
    ``{}``; the shared Job schema renders them as all-null objects (pinned by
    ``test_an_empty_job_snapshot_renders_its_fields_as_null``).
    """
    return {
        "state": "pending",
        "job": {
            "id": str(job.id),
            "status": "created",
            "status_display": "Created",
            "job_type": "epub",
            "query": job.query,
            "created_at": job.created_at.isoformat().replace("+00:00", "Z"),
            "updated_at": job.updated_at.isoformat().replace("+00:00", "Z"),
            "progress": 0,
            "total_items": 0,
            "progress_unit": "chapters",
            "progress_percentage": 0,
            "search_results": _null_snapshot(JobSearchResults),
            "selected_novel": _null_snapshot(SelectedNovel),
            "output_path": None,
            "output_files": [],
            "error_message": None,
            "import_message": None,
        },
    }


class SourceEpubApiTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.novel = make_novel(title="Book", slug="book", novel_path="book")
        self.source = self.make_source(
            self.novel,
            ExternalSource.objects.create(source_name="site"),
            "Book",
            "http://site/book",
            "book",
            "book",
            chapters=2,
        )
        Chapter.objects.filter(novel_from_source=self.source).update(has_content=True)
        self.source_path = str(self.source.absolute_source_path)
        self.user = CustomUser.objects.create_user(
            email="epub-api@example.com", password="pw-epub-api-123", username="epubapi"
        )
        self.token = Token.objects.create(user=self.user)

    def _cache_path(self) -> str:
        return epub_service._cached_book_path(self.source, None)

    def _build(self, volume: int | None = None) -> None:
        job = Job.objects.create(
            job_type=Job.JOB_TYPE_EPUB, query=epub_job_key(self.source.id, volume)
        )
        assert job.query is not None
        run_epub_job(job.id, job.query)

    def _drop_jobs_and_cache(self) -> None:
        Job.objects.all().delete()
        if os.path.exists(self._cache_path()):
            os.remove(self._cache_path())

    def test_fresh_cache_serves_the_book_with_its_headers_and_bytes(self) -> None:
        self._build()
        with open(self._cache_path(), "rb") as handle:
            expected = handle.read()

        response = Client().get(DOWNLOAD)

        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response, FileResponse)
        self.assertEqual(response["Content-Type"], EPUB)
        self.assertEqual(response["Content-Length"], str(len(expected)))
        self.assertEqual(
            response["Content-Disposition"], 'attachment; filename="book_book.epub"'
        )
        self.assertEqual(_streamed(response), expected)

    def test_missing_cache_queues_a_build_job_for_an_anonymous_caller(self) -> None:
        response = Client().get(DOWNLOAD)

        self.assertEqual(response.status_code, 202)
        job = Job.objects.get()
        assert job.query is not None
        self.assertEqual(job.query, f"epub:{self.source.id}:full")
        self.assertIsNone(job.user_id)
        self.assertEqual(response.json()["state"], "pending")
        self.assertEqual(list(response.json()), ["state", "job"])
        self.assertEqual(list(response.json()["job"]), JOB_KEYS)
        assert_same_json(self, response.json(), _pending_body(job))

    def test_an_empty_job_snapshot_renders_its_fields_as_null(self) -> None:
        # NEW behaviour, not DRF's: JobSerializer sent an empty snapshot as {}.
        response = Client().post(PREPARE)

        job = response.json()["job"]
        self.assertEqual(job["search_results"], _null_snapshot(JobSearchResults))
        self.assertEqual(job["selected_novel"], _null_snapshot(SelectedNovel))

    def test_stale_cache_queues_a_job_and_returns_202(self) -> None:
        self._build()
        ancient = time.time() - 10 * 365 * 86400
        os.utime(self._cache_path(), (ancient, ancient))
        Job.objects.all().delete()

        response = Client().get(DOWNLOAD)

        self.assertEqual(response.status_code, 202)
        job = Job.objects.get()
        assert_same_json(self, response.json(), _pending_body(job))

    def test_prepare_reports_ready_for_a_fresh_cache(self) -> None:
        self._build()

        response = Client().post(PREPARE)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"state": "ready", "job": None})
        self.assertEqual(list(response.json()), ["state", "job"])

    def test_prepare_queues_a_pending_job_when_not_cached(self) -> None:
        response = Client().post(PREPARE)

        self.assertEqual(response.status_code, 202)
        job = Job.objects.get()
        assert_same_json(self, response.json(), _pending_body(job))

    def test_prepare_reuses_the_active_job(self) -> None:
        first = Client().post(PREPARE).json()["job"]["id"]
        second = Client().post(PREPARE)

        self.assertEqual(second.status_code, 202)
        self.assertEqual(second.json()["job"]["id"], first)
        self.assertEqual(Job.objects.count(), 1)

    def test_the_job_belongs_to_the_authenticated_caller(self) -> None:
        self._drop_jobs_and_cache()
        response = Client().post(PREPARE, HTTP_AUTHORIZATION=f"Token {self.token.key}")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(Job.objects.get().user_id, self.user.pk)

        self._drop_jobs_and_cache()
        session = Client()
        session.force_login(self.user)
        response = session.get(DOWNLOAD)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(Job.objects.get().user_id, self.user.pk)

    def test_invalid_volume_is_400_on_both_routes(self) -> None:
        for suffix in ("?volume=abc", "?volume=1.5"):
            with self.subTest(suffix=suffix):
                get = Client().get(DOWNLOAD + suffix)
                self.assertEqual(get.status_code, 400)
                self.assertEqual(get.json(), VOLUME_400)
                post = Client().post(PREPARE + suffix)
                self.assertEqual(post.status_code, 400)
                self.assertEqual(post.json(), VOLUME_400)
        self.assertEqual(Job.objects.count(), 0)

    def test_blank_volume_means_the_whole_novel(self) -> None:
        response = Client().get(DOWNLOAD + "?volume=")

        self.assertEqual(response.status_code, 202)
        self.assertEqual(Job.objects.get().query, f"epub:{self.source.id}:full")

    def test_negative_and_huge_volumes_are_404(self) -> None:
        for volume in ("-1", "99999999999999999999"):
            with self.subTest(volume=volume):
                get = Client().get(f"{DOWNLOAD}?volume={volume}")
                self.assertEqual(get.status_code, 404)
                self.assertEqual(get.json(), VOLUME_404)
                post = Client().post(f"{PREPARE}?volume={volume}")
                self.assertEqual(post.status_code, 404)
                self.assertEqual(post.json(), VOLUME_404)

    def test_the_last_repeated_volume_value_is_the_one_checked(self) -> None:
        response = Client().get(DOWNLOAD + "?volume=abc&volume=1")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), VOLUME_404)

    def test_a_known_volume_is_served_under_its_own_name(self) -> None:
        Volume.objects.create(novel_from_source=self.source, volume_id=1, title="One")
        Chapter.objects.filter(novel_from_source=self.source).update(volume=1)
        self._build(volume=1)

        response = Client().get(DOWNLOAD + "?volume=1")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="book_book_v1.epub"',
        )

    def test_unknown_novel_and_source_are_404_on_both_routes(self) -> None:
        cases = {
            "/novels/nope/book/download/": "No novel found matching 'nope'.",
            "/novels/book/nope/download/": "No NovelFromSource matches the given query.",
        }
        for url, detail in cases.items():
            with self.subTest(url=url):
                expected = {"detail": detail, "code": "not_found"}
                get = Client().get(url)
                self.assertEqual(get.status_code, 404)
                self.assertEqual(get.json(), expected)
                post = Client().post(url.replace("/download/", "/download/prepare/"))
                self.assertEqual(post.status_code, 404)
                self.assertEqual(post.json(), expected)

    def test_an_unknown_novel_wins_over_an_invalid_volume(self) -> None:
        response = Client().get("/novels/nope/book/download/?volume=abc")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"detail": "No novel found matching 'nope'.", "code": "not_found"},
        )

    def test_dmca_is_451_before_the_volume_is_checked(self) -> None:
        self.novel.is_dmca = True
        self.novel.save(update_fields=["is_dmca"])

        get = Client().get(DOWNLOAD + "?volume=abc")
        post = Client().post(PREPARE)

        self.assertEqual(get.status_code, 451)
        self.assertEqual(get.json(), DMCA_451)
        self.assertEqual(post.status_code, 451)
        self.assertEqual(post.json(), DMCA_451)
        self.assertEqual(Job.objects.count(), 0)

    def test_no_downloadable_chapters_is_404_without_a_job(self) -> None:
        Chapter.objects.filter(novel_from_source=self.source).update(has_content=False)
        expected = {
            "detail": "No downloadable chapters found for this selection.",
            "code": "not_found",
        }

        post = Client().post(PREPARE)
        get = Client().get(DOWNLOAD)

        self.assertEqual(post.status_code, 404)
        self.assertEqual(post.json(), expected)
        self.assertEqual(get.status_code, 404)
        self.assertEqual(get.json(), expected)
        self.assertEqual(Job.objects.count(), 0)

    def test_an_invalid_token_is_401_with_the_token_challenge(self) -> None:
        for response in (
            Client().get(DOWNLOAD, HTTP_AUTHORIZATION="Token nope"),
            Client().post(PREPARE, HTTP_AUTHORIZATION="Token nope"),
        ):
            self.assertEqual(response.status_code, 401)
            self.assertEqual(
                response.json(),
                {"detail": "Invalid token.", "code": "authentication_failed"},
            )
            self.assertEqual(response["WWW-Authenticate"], "Token")

    def test_a_session_post_without_the_csrf_token_is_403(self) -> None:
        session = Client(enforce_csrf_checks=True)
        session.force_login(self.user)

        post = session.post(PREPARE)
        get = session.get(DOWNLOAD)

        self.assertEqual(post.status_code, 403)
        self.assertEqual(
            post.json(),
            {
                "detail": "CSRF Failed: CSRF cookie not set.",
                "code": "permission_denied",
            },
        )
        self.assertEqual(get.status_code, 202)

    def test_wrong_methods_are_405_json(self) -> None:
        post = Client().post(DOWNLOAD)
        get = Client().get(PREPARE)
        head = Client().head(DOWNLOAD)
        # NEW behaviour, not DRF's: DRF answered OPTIONS with the view's metadata (200).
        options = Client().options(DOWNLOAD)
        self.assertEqual(options.status_code, 405)

        self.assertEqual(post.status_code, 405)
        self.assertEqual(
            post.json(),
            {"detail": 'Method "POST" not allowed.', "code": "method_not_allowed"},
        )
        self.assertEqual(get.status_code, 405)
        self.assertEqual(
            get.json(),
            {"detail": 'Method "GET" not allowed.', "code": "method_not_allowed"},
        )
        self.assertEqual(head.status_code, 405)

    def test_a_non_ascii_filename_is_mime_encoded_in_content_disposition(self) -> None:
        name = "Résumé_中.epub"
        cache_dir = os.path.join(self.source_path, "epub_cache")
        os.makedirs(cache_dir, exist_ok=True)
        with open(os.path.join(cache_dir, name), "wb") as handle:
            handle.write(b"PK\x03\x04fake")

        with patch.object(epub_service, "_book_filename", return_value=name):
            response = Client().get(DOWNLOAD)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Disposition"],
            "=?utf-8?b?YXR0YWNobWVudDsgZmlsZW5hbWU9IlLDqXN1bcOpX+S4rS5lcHViIg==?=",
        )
        self.assertEqual(_streamed(response), b"PK\x03\x04fake")

    def test_the_frontend_calls_still_resolve(self) -> None:
        # useEpubDownload: POST prepare (no body, CSRF header), poll the job,
        # then GET the book once the job completed; the cache is fresh after.
        frontend = Client(enforce_csrf_checks=True)
        frontend.get("/csrf-token/")
        csrf = frontend.cookies["csrftoken"].value

        prepared = frontend.post(PREPARE, HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(prepared.status_code, 202)
        job_id = prepared.json()["job"]["id"]
        job = Job.objects.get(id=job_id)
        assert job.query is not None
        run_epub_job(job.id, job.query)

        ready = frontend.post(PREPARE, HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(ready.json(), {"state": "ready", "job": None})
        book = frontend.get(DOWNLOAD)
        self.assertEqual(book.status_code, 200)
        self.assertEqual(book["Content-Type"], EPUB)


class SourceEpubOpenApiTests(SimpleTestCase):
    """The operations' published contract (the merge step regenerates the file)."""

    def _operation(self, operation_id: str) -> dict[str, Any]:
        """The operation with this id, its responses keyed by status text."""
        schema = ninja_api.get_openapi_schema(path_prefix="")
        for path_item in schema["paths"].values():
            for operation in path_item.values():
                if (
                    isinstance(operation, dict)
                    and operation.get("operationId") == operation_id
                ):
                    operation["responses"] = {
                        str(status): body
                        for status, body in operation["responses"].items()
                    }
                    return operation
        self.fail(f"no operation {operation_id}")

    def test_download_publishes_the_binary_book_and_the_pending_envelope(self) -> None:
        operation = self._operation("download_source_epub")

        self.assertEqual(operation["tags"], ["novels"])
        self.assertEqual(
            operation["responses"]["200"]["content"],
            {
                "application/epub+zip": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        )
        self.assertEqual(
            operation["responses"]["202"]["content"]["application/json"]["schema"],
            {"$ref": "#/components/schemas/EpubPrepare"},
        )
        self.assertIn(
            {"in": "query", "name": "volume", "schema": {"type": "integer"}},
            operation["parameters"],
        )

    def test_prepare_publishes_the_envelope_for_200_and_202(self) -> None:
        operation = self._operation("prepare_source_epub")

        self.assertEqual(operation["tags"], ["novels"])
        for status in ("200", "202"):
            self.assertEqual(
                operation["responses"][status]["content"]["application/json"]["schema"],
                {"$ref": "#/components/schemas/EpubPrepare"},
            )

    def test_the_reverse_names_resolve_under_the_api_namespace(self) -> None:
        self.assertEqual(
            reverse("api:download_source_epub", args=["book", "book"]), DOWNLOAD
        )
        self.assertEqual(
            reverse("api:prepare_source_epub", args=["book", "book"]), PREPARE
        )
