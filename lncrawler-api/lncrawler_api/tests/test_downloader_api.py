"""Characterization tests for the downloader/jobs endpoints (10 operations).

Pins exact status codes and bodies as the published API gives them: success
shapes (including which nested snapshot keys are omitted), every validation
error, malformed/non-object bodies, query-param and pagination edges, and
the auth matrix (anonymous / session / token / other user's job). The
published API had no permission checks here (anonymous access allowed), so anonymous
access and other users' jobs are part of the pinned behaviour.

Literal paths are used on purpose: they survive the Ninja port
unchanged, unlike ``reverse()`` names, which move to the ``api:``
namespace with the migration.
"""

import json
import uuid
from typing import Any

from django.test import Client, TestCase

from auth_app.models import ApiToken, CustomUser
from lncrawler_api.models import Job
from lncrawler_api.tests.helpers import payload

SEARCH_START = "/downloader/search/start/"
DIRECT_START = "/downloader/download/start-direct/"

JOB_KEYS = {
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
}


def post_json(client: Any, url: str, data: Any, **extra: Any) -> Any:
    return client.post(
        url, data=json.dumps(data), content_type="application/json", **extra
    )


def invalid(field: str, message: str) -> dict[str, Any]:
    return {
        "detail": message,
        "code": "invalid",
        "errors": {field: [message]},
    }


def completed_search_job(**kwargs: Any) -> Job:
    kwargs.setdefault(
        "search_results",
        {
            "results": [
                {
                    "index": 0,
                    "title": "Solo",
                    "sources": [
                        {"index": 0, "url": "http://a.invalid/0"},
                        {"index": 1, "url": "http://a.invalid/1"},
                    ],
                },
                {
                    "index": 1,
                    "title": "Solo 2",
                    "sources": [{"index": 0, "url": "http://b.invalid/0"}],
                },
            ]
        },
    )
    return Job.objects.create(
        status=Job.STATUS_SEARCH_COMPLETED,
        job_type=Job.JOB_TYPE_SEARCH,
        query="solo leveling",
        **kwargs,
    )


class JobShapeTests(TestCase):
    def test_get_job_minimal_body(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        response = self.client.get(f"/downloader/jobs/{job.id}/")
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(set(body), JOB_KEYS)
        self.assertEqual(body["id"], str(job.id))
        self.assertEqual(body["status"], "created")
        self.assertEqual(body["status_display"], "Created")
        self.assertEqual(body["job_type"], "search")
        self.assertEqual(body["query"], "some query")
        self.assertEqual(body["progress"], 0)
        self.assertEqual(body["total_items"], 0)
        self.assertEqual(body["progress_unit"], "chapters")
        self.assertEqual(body["progress_percentage"], 0)
        # Model JSON defaults serialize as the empty snapshot / list.
        self.assertEqual(body["search_results"], {})
        self.assertEqual(body["selected_novel"], {})
        self.assertIsNone(body["output_path"])
        self.assertEqual(body["output_files"], [])
        self.assertIsNone(body["error_message"])
        self.assertIsNone(body["import_message"])
        self.assertTrue(body["created_at"].endswith("Z"))
        self.assertTrue(body["updated_at"].endswith("Z"))

    def test_get_job_drops_unknown_snapshot_keys_and_omits_missing(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_SEARCH_COMPLETED,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
            progress=3,
            total_items=7,
            progress_unit="sources",
            error_message="boom err",
            search_results={
                "status": "success",
                "partial": True,
                "extra_key": "dropme",
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "extra": 1,
                        "sources": [
                            {
                                "index": 0,
                                "url": "http://a.invalid/x",
                                "info": "Webnovel",
                                "cover": "http://a.invalid/c.jpg",
                            },
                            {"index": 1, "url": "http://b.invalid/x"},
                        ],
                    }
                ],
            },
            selected_novel={"title": "Solo", "chapters": 3},
            output_path="out/path",
            output_files=["a.json"],
            import_message="imported ok",
        )
        response = self.client.get(f"/downloader/jobs/{job.id}/")
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(body["progress_percentage"], 42)
        self.assertEqual(
            body["search_results"],
            {
                "status": "success",
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "sources": [
                            {
                                "index": 0,
                                "url": "http://a.invalid/x",
                                "info": "Webnovel",
                                "cover": "http://a.invalid/c.jpg",
                            },
                            {"index": 1, "url": "http://b.invalid/x"},
                        ],
                    }
                ],
                "partial": True,
            },
        )
        # Partial stored dict: only the present keys come back.
        self.assertEqual(body["selected_novel"], {"title": "Solo", "chapters": 3})

    def test_get_job_snapshot_none_and_scalar_values(self) -> None:
        # Hand-built row: the published API emitted null for a stored None (info /
        # folder / novel_url) and str() for scalar text values.
        job = Job.objects.create(
            status=Job.STATUS_SEARCH_COMPLETED,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo leveling",
            search_results={
                "status": 123,
                "novel_url": None,
                "results": [
                    {
                        "index": 0,
                        "title": 456,
                        "sources": [
                            {
                                "index": 0,
                                "url": "http://a.invalid/x",
                                "info": None,
                                "cover": 789,
                            }
                        ],
                    }
                ],
            },
            selected_novel={
                "title": "Solo",
                "volumes": 2,
                "chapters": 3,
                "url": "http://a.invalid/x",
                "folder": None,
            },
        )
        response = self.client.get(f"/downloader/jobs/{job.id}/")
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(body["search_results"]["status"], "123")
        self.assertIsNone(body["search_results"]["novel_url"])
        group = body["search_results"]["results"][0]
        self.assertEqual(group["title"], "456")
        source = group["sources"][0]
        self.assertIsNone(source["info"])
        self.assertEqual(source["cover"], "789")
        self.assertIsNone(body["selected_novel"]["folder"])

    def test_search_status_shape_and_failed_is_200(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_FAILED,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo",
            error_message="search exploded",
            search_results={"direct_novel": True},
        )
        response = self.client.get(f"/downloader/search/status/{job.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {
                "status": "failed",
                "status_display": "Failed",
                "query": "solo",
                "search_completed": False,
                "progress": 0,
                "total_items": 0,
                "progress_percentage": 0,
                # A stored snapshot exists (len > 0) even with no results.
                "has_results": True,
                "result_count": 0,
                "error": "search exploded",
            },
        )

    def test_download_status_shape(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_DOWNLOAD_COMPLETED,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            selected_novel={"title": "Solo", "chapters": 3},
            progress=5,
            total_items=10,
        )
        response = self.client.get(f"/downloader/download/status/{job.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {
                "job_status": "download_completed",
                "status_display": "Download Completed",
                "download_completed": True,
                "progress": 5,
                "total_chapters": 10,
                "total_items": 10,
                "progress_unit": "chapters",
                "progress_percentage": 50,
                "selected_novel": {"title": "Solo", "chapters": 3},
            },
        )

    def test_download_status_failed_is_409_with_error_message(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_FAILED,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            error_message="crawl exploded",
        )
        response = self.client.get(f"/downloader/download/status/{job.id}/")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            payload(response),
            {"detail": "crawl exploded", "code": "invalid_job_state"},
        )

    def test_search_results_completed_flags_added_and_drops_absent_optionals(
        self,
    ) -> None:
        job = completed_search_job(
            search_results={
                "status": "success",
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "sources": [
                            {"index": 0, "url": "http://a.invalid/0", "info": "W"},
                            {"index": 1, "url": "http://a.invalid/1"},
                        ],
                    }
                ],
            }
        )
        response = self.client.get(f"/downloader/search/results/{job.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "sources": [
                            {
                                "index": 0,
                                "url": "http://a.invalid/0",
                                "info": "W",
                                "added": False,
                            },
                            {"index": 1, "url": "http://a.invalid/1", "added": False},
                        ],
                    }
                ],
                "is_partial": False,
            },
        )

    def test_search_results_searching_and_created_are_partial(self) -> None:
        searching = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo",
            search_results={
                "status": "success",
                "partial": True,
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "sources": [{"index": 0, "url": "http://a.invalid/0"}],
                    }
                ],
            },
        )
        response = self.client.get(f"/downloader/search/results/{searching.id}/")
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertTrue(body["is_partial"])
        self.assertEqual(body["results"][0]["sources"][0]["added"], False)

        created = Job.objects.create(
            status=Job.STATUS_CREATED, job_type=Job.JOB_TYPE_SEARCH, query="solo"
        )
        response = self.client.get(f"/downloader/search/results/{created.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response), {"results": [], "is_partial": True})

    def test_search_results_failed_and_wrong_state(self) -> None:
        failed = Job.objects.create(
            status=Job.STATUS_FAILED,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo",
            error_message="search exploded",
        )
        response = self.client.get(f"/downloader/search/results/{failed.id}/")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            payload(response),
            {"detail": "search exploded", "code": "invalid_job_state"},
        )

        downloading = Job.objects.create(
            status=Job.STATUS_DOWNLOADING, job_type=Job.JOB_TYPE_DOWNLOAD, query="solo"
        )
        response = self.client.get(f"/downloader/search/results/{downloading.id}/")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            payload(response),
            {
                "detail": "Search not completed",
                "code": "invalid_job_state",
                "context": {"current_status": "Downloading"},
            },
        )

    def test_download_results_shapes(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_DOWNLOAD_COMPLETED,
            job_type=Job.JOB_TYPE_DOWNLOAD,
            selected_novel={"title": "Solo", "chapters": 3},
            output_path="out",
            output_files=["f.json"],
            output_slug="solo/site",
        )
        response = self.client.get(f"/downloader/download/results/{job.id}/")
        self.assertEqual(response.status_code, 200)
        # import_message is absent from the service dict but still emitted null.
        self.assertEqual(
            payload(response),
            {
                "output_path": "out",
                "output_files": ["f.json"],
                "selected_novel": {"title": "Solo", "chapters": 3},
                "output_slug": "solo/site",
                "import_message": None,
            },
        )

        job.import_message = "Imported!"
        job.output_path = None
        job.output_files = None
        job.selected_novel = None
        job.output_slug = None
        job.save()
        response = self.client.get(f"/downloader/download/results/{job.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response),
            {
                "output_path": None,
                "output_files": None,
                "selected_novel": None,
                "output_slug": None,
                "import_message": "Imported!",
            },
        )

    def test_download_results_not_completed_is_409_with_context(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        response = self.client.get(f"/downloader/download/results/{job.id}/")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            payload(response),
            {
                "detail": "Download not completed",
                "code": "invalid_job_state",
                "context": {"current_status": "Created"},
            },
        )


class JobNotFoundTests(TestCase):
    def test_unknown_job_is_job_not_found_on_every_operation(self) -> None:
        job_id = uuid.uuid4()
        expected = {
            "detail": f"Job with ID {job_id} not found",
            "code": "job_not_found",
        }
        cases = [
            ("get", f"/downloader/jobs/{job_id}/"),
            ("get", f"/downloader/search/status/{job_id}/"),
            ("get", f"/downloader/search/results/{job_id}/"),
            ("get", f"/downloader/download/status/{job_id}/"),
            ("get", f"/downloader/download/results/{job_id}/"),
            ("post", f"/downloader/jobs/cancel/{job_id}/"),
            ("post", f"/downloader/download/start/{job_id}/"),
        ]
        for method, url in cases:
            with self.subTest(method=method, url=url):
                if method == "post":
                    response = (
                        post_json(self.client, url, {})
                        if "start" in url
                        else self.client.post(url)
                    )
                else:
                    response = self.client.get(url)
                self.assertEqual(response.status_code, 404, payload(response))
                self.assertEqual(payload(response), expected)

    def test_malformed_job_id_is_plain_not_found(self) -> None:
        expected = {"detail": "Not found.", "code": "not_found"}
        cases = [
            ("get", "/downloader/jobs/not-a-uuid/"),
            ("get", "/downloader/search/status/not-a-uuid/"),
            ("get", "/downloader/search/results/not-a-uuid/"),
            ("get", "/downloader/download/status/not-a-uuid/"),
            ("get", "/downloader/download/results/not-a-uuid/"),
            ("post", "/downloader/jobs/cancel/not-a-uuid/"),
            ("post", "/downloader/download/start/not-a-uuid/"),
        ]
        for method, url in cases:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 404, payload(response))
                self.assertEqual(payload(response), expected)


class StartSearchTests(TestCase):
    def test_success_creates_unattributed_job(self) -> None:
        response = post_json(self.client, SEARCH_START, {"query": "some query"})
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(set(body), JOB_KEYS)
        self.assertEqual(body["status"], "created")
        self.assertEqual(body["job_type"], "search")
        self.assertEqual(body["query"], "some query")
        job = Job.objects.get(id=body["id"])
        self.assertIsNone(job.user)

    def test_query_is_not_trimmed(self) -> None:
        response = post_json(self.client, SEARCH_START, {"query": "  some query  "})
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["query"], "  some query  ")

    def test_validation_errors(self) -> None:
        cases = [
            ({}, invalid("query", "This field is required.")),
            ({"query": None}, invalid("query", "This field may not be null.")),
            ({"query": ""}, invalid("query", "This field may not be blank.")),
            (
                {"query": "   "},
                invalid("query", "Query must be at least 3 characters long"),
            ),
            (
                {"query": "ab"},
                invalid("query", "Query must be at least 3 characters long"),
            ),
            (
                {"query": "  ab  "},
                invalid("query", "Query must be at least 3 characters long"),
            ),
            ({"query": True}, invalid("query", "Not a valid string.")),
            ({"query": ["abc"]}, invalid("query", "Not a valid string.")),
            ({"query": {"x": 1}}, invalid("query", "Not a valid string.")),
            (
                {"query": "ab\x00cd"},
                invalid("query", "Null characters are not allowed."),
            ),
            (
                {"query": "ab\ud800cd"},
                invalid("query", "Surrogate characters are not allowed: U+D800."),
            ),
        ]
        for data, expected in cases:
            with self.subTest(data=data):
                response = post_json(self.client, SEARCH_START, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        self.assertFalse(Job.objects.exists())

    def test_numeric_query_is_coerced_to_string(self) -> None:
        for value, stored in ((123, "123"), (12.5, "12.5")):
            with self.subTest(value=value):
                response = post_json(self.client, SEARCH_START, {"query": value})
                self.assertEqual(response.status_code, 201, payload(response))
                self.assertEqual(payload(response)["query"], stored)

    def test_extra_fields_are_ignored(self) -> None:
        response = post_json(
            self.client, SEARCH_START, {"query": "some query", "bogus": 1}
        )
        self.assertEqual(response.status_code, 201, payload(response))

    def test_empty_body_is_the_required_error(self) -> None:
        response = self.client.post(
            SEARCH_START, data=b"", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(payload(response), invalid("query", "This field is required."))

    def test_malformed_json_is_parse_error(self) -> None:
        response = self.client.post(
            SEARCH_START, data="{not json", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        body = payload(response)
        self.assertEqual(body["code"], "parse_error")
        self.assertTrue(body["detail"].startswith("JSON parse error - "))

    def test_non_object_body(self) -> None:
        # Ported characterization (accepted difference, same as chat and
        # library folders): the published API detailed "Invalid data. Expected a
        # dictionary, but got list." / "No data provided"; Ninja strips
        # the offending input from its errors and reports the missing
        # required field instead.
        expected = invalid("query", "This field is required.")
        for raw in ("[1, 2]", "null", '"hi"', "123"):
            with self.subTest(raw=raw):
                response = self.client.post(
                    SEARCH_START, data=raw, content_type="application/json"
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(payload(response), expected)


class StartDirectDownloadTests(TestCase):
    def test_success(self) -> None:
        response = post_json(
            self.client, DIRECT_START, {"novel_url": "http://example.invalid/novel"}
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(body["job_type"], "download")
        self.assertEqual(body["query"], "Direct Download")
        job = Job.objects.get(id=body["id"])
        self.assertEqual(job.target_url, "http://example.invalid/novel")
        self.assertIsNone(job.user)

    def test_bare_http_passes_the_startswith_check(self) -> None:
        response = post_json(self.client, DIRECT_START, {"novel_url": "http"})
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(Job.objects.get(id=payload(response)["id"]).target_url, "http")

    def test_validation_errors(self) -> None:
        url_msg = "Valid URL is required (must start with http)"
        cases = [
            ({}, invalid("novel_url", "This field is required.")),
            ({"novel_url": None}, invalid("novel_url", "This field may not be null.")),
            ({"novel_url": ""}, invalid("novel_url", "This field may not be blank.")),
            ({"novel_url": "ftp://x/1"}, invalid("novel_url", url_msg)),
            ({"novel_url": " http://x/1"}, invalid("novel_url", url_msg)),
            ({"novel_url": 123}, invalid("novel_url", url_msg)),
            ({"novel_url": True}, invalid("novel_url", "Not a valid string.")),
            ({"novel_url": ["http://x"]}, invalid("novel_url", "Not a valid string.")),
        ]
        for data, expected in cases:
            with self.subTest(data=data):
                response = post_json(self.client, DIRECT_START, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        self.assertFalse(Job.objects.exists())

    def test_empty_body_is_the_required_error(self) -> None:
        response = self.client.post(
            DIRECT_START, data=b"", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response), invalid("novel_url", "This field is required.")
        )

    def test_non_object_body(self) -> None:
        # Characterization (accepted difference, same as start-search):
        # a required-field operation reports the missing inner field
        # instead of the published "Invalid data. Expected a dictionary, ...",
        # and starts no job.
        expected = invalid("novel_url", "This field is required.")
        for raw in ("[]", '"x"', "123", "null", "true"):
            with self.subTest(raw=raw):
                response = self.client.post(
                    DIRECT_START, data=raw, content_type="application/json"
                )
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        self.assertFalse(Job.objects.exists())


class StartDownloadTests(TestCase):
    def setUp(self) -> None:
        self.job = completed_search_job()
        self.url = f"/downloader/download/start/{self.job.id}/"

    def _reset(self) -> None:
        Job.objects.filter(pk=self.job.pk).update(
            status=Job.STATUS_SEARCH_COMPLETED,
            job_type=Job.JOB_TYPE_SEARCH,
            target_url=None,
            error_message=None,
        )
        self.job.refresh_from_db()

    def test_defaults_from_empty_object_and_empty_body(self) -> None:
        response = post_json(self.client, self.url, {})
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["id"], str(self.job.id))
        self.assertEqual(payload(response)["job_type"], "download")
        self._reset()
        response = self.client.post(self.url, data=b"", content_type="application/json")
        self.assertEqual(response.status_code, 201, payload(response))
        self._reset()
        # A truly empty body (no content at all) also means defaults.
        # (The test client's default multipart encoding of "no data" is
        # a form body, which Ninja no longer accepts -- see MediaTypeTests.)
        response = self.client.post(self.url, data=b"", content_type="text/plain")
        self.assertEqual(response.status_code, 201, payload(response))

    def test_indices_coercions(self) -> None:
        # Integer semantics as published: numeric strings, integral floats,
        # "1.0" and whitespace all parse; underscores parse via int().
        cases = [
            ({"novel_index": "1", "source_index": "0"}, "http://b.invalid/0"),
            ({"novel_index": 1.0, "source_index": 0.0}, "http://b.invalid/0"),
            ({"novel_index": "1.0"}, "http://b.invalid/0"),
            ({"novel_index": " 1 "}, "http://b.invalid/0"),
            ({"novel_index": 0, "source_index": 1}, "http://a.invalid/1"),
        ]
        for data, target in cases:
            with self.subTest(data=data):
                response = post_json(self.client, self.url, data)
                self.assertEqual(response.status_code, 201, payload(response))
                self.job.refresh_from_db()
                self.assertEqual(self.job.target_url, target)
                self._reset()

    def test_negative_index_wraps_around(self) -> None:
        # Characterization quirk: -1 indexes the last group in the service.
        response = post_json(self.client, self.url, {"novel_index": -1})
        self.assertEqual(response.status_code, 201, payload(response))
        self.job.refresh_from_db()
        self.assertEqual(self.job.target_url, "http://b.invalid/0")

    def test_index_validation_errors(self) -> None:
        cases = [
            (
                {"novel_index": "abc"},
                invalid("novel_index", "A valid integer is required."),
            ),
            (
                {"novel_index": "1e0"},
                invalid("novel_index", "A valid integer is required."),
            ),
            (
                {"novel_index": 1.5},
                invalid("novel_index", "A valid integer is required."),
            ),
            (
                {"novel_index": True},
                invalid("novel_index", "A valid integer is required."),
            ),
            (
                {"novel_index": [1]},
                invalid("novel_index", "A valid integer is required."),
            ),
            (
                {"novel_index": None},
                invalid("novel_index", "This field may not be null."),
            ),
            (
                {"source_index": "x"},
                invalid("source_index", "A valid integer is required."),
            ),
            ({"novel_url": None}, invalid("novel_url", "This field may not be null.")),
            ({"novel_url": True}, invalid("novel_url", "Not a valid string.")),
        ]
        for data, expected in cases:
            with self.subTest(data=data):
                response = post_json(self.client, self.url, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)

    def test_index_out_of_range_is_service_400(self) -> None:
        for data in (
            {"novel_index": 5},
            {"novel_index": 0, "source_index": 9},
            {"novel_index": "1_0"},
        ):
            with self.subTest(data=data):
                response = post_json(self.client, self.url, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": "Invalid novel or source index",
                        "code": "invalid_job_input",
                    },
                )

    def test_novel_url_paths(self) -> None:
        # Blank means "use the indices".
        response = post_json(self.client, self.url, {"novel_url": ""})
        self.assertEqual(response.status_code, 201, payload(response))
        self.job.refresh_from_db()
        self.assertEqual(self.job.target_url, "http://a.invalid/0")
        self._reset()

        response = post_json(self.client, self.url, {"novel_url": "http://b.invalid/0"})
        self.assertEqual(response.status_code, 201, payload(response))
        self._reset()

        for data in (
            {"novel_url": "http://zzz.invalid/0"},
            {"novel_url": " http://b.invalid/0 "},
            {"novel_url": 123},
        ):
            with self.subTest(data=data):
                response = post_json(self.client, self.url, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": "Selected novel is not in the search results",
                        "code": "invalid_job_input",
                    },
                )

    def test_malformed_json_is_parse_error_even_with_optional_body(self) -> None:
        response = self.client.post(
            self.url, data="{nope", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(payload(response)["code"], "parse_error")

    def test_non_object_body(self) -> None:
        # The published invalid error, with type(data).__name__ per
        # form; null is the shared "No data provided" (as on the other
        # routes). Validation runs before the job lookup/service call, so
        # no job is started or changed. Empty bodies keep the defaults
        # (see test_defaults_from_empty_object_and_empty_body).
        cases = [
            ("[]", "Invalid data. Expected a dictionary, but got list."),
            ('"x"', "Invalid data. Expected a dictionary, but got str."),
            ("123", "Invalid data. Expected a dictionary, but got int."),
            ("null", "No data provided"),
            ("true", "Invalid data. Expected a dictionary, but got bool."),
        ]
        for raw, detail in cases:
            with self.subTest(raw=raw):
                response = self.client.post(
                    self.url, data=raw, content_type="application/json"
                )
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    {"detail": detail, "code": "invalid"},
                )
        self.assertEqual(Job.objects.count(), 1)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, Job.STATUS_SEARCH_COMPLETED)
        self.assertIsNone(self.job.target_url)
        # Validation precedes the job lookup: an unknown id still gets
        # the 400, not the service's 404.
        response = self.client.post(
            f"/downloader/download/start/{uuid.uuid4()}/",
            data="[]",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response)["detail"],
            "Invalid data. Expected a dictionary, but got list.",
        )

    def test_search_not_completed_states(self) -> None:
        created = Job.objects.create(status=Job.STATUS_CREATED, query="solo")
        response = post_json(
            self.client, f"/downloader/download/start/{created.id}/", {}
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            payload(response),
            {
                "detail": "Cannot start download: search not completed",
                "code": "invalid_job_state",
                "context": {"current_status": "Created"},
            },
        )

    def test_searching_with_url_starts_a_new_job_leaving_search_alone(self) -> None:
        searching = Job.objects.create(
            status=Job.STATUS_SEARCHING,
            job_type=Job.JOB_TYPE_SEARCH,
            query="solo",
            search_results={
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "sources": [{"index": 0, "url": "http://a.invalid/0"}],
                    }
                ]
            },
        )
        # A URL outside the results is rejected before the state check.
        response = post_json(
            self.client,
            f"/downloader/download/start/{searching.id}/",
            {"novel_url": "http://nope.invalid/"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(payload(response)["code"], "invalid_job_input")
        # Indices while searching hit the state check.
        response = post_json(
            self.client, f"/downloader/download/start/{searching.id}/", {}
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(payload(response)["context"], {"current_status": "Searching"})
        # A known URL downloads into a fresh job.
        response = post_json(
            self.client,
            f"/downloader/download/start/{searching.id}/",
            {"novel_url": "http://a.invalid/0"},
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertNotEqual(payload(response)["id"], str(searching.id))
        searching.refresh_from_db()
        self.assertEqual(searching.status, Job.STATUS_SEARCHING)


class CancelJobTests(TestCase):
    def test_cancel_is_204_and_marks_failed(self) -> None:
        job = Job.objects.create(status=Job.STATUS_DOWNLOADING, query="some query")
        response = self.client.post(f"/downloader/jobs/cancel/{job.id}/")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        job.refresh_from_db()
        self.assertEqual(job.status, Job.STATUS_FAILED)
        self.assertEqual(job.error_message, "Job cancelled by user")

    def test_cancel_ignores_even_a_malformed_body(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        response = self.client.post(
            f"/downloader/jobs/cancel/{job.id}/",
            data="{not json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 204)

    def test_cancel_completed_is_409(self) -> None:
        job = Job.objects.create(
            status=Job.STATUS_DOWNLOAD_COMPLETED, query="some query"
        )
        response = self.client.post(f"/downloader/jobs/cancel/{job.id}/")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            payload(response),
            {"detail": "Job already completed", "code": "invalid_job_state"},
        )


class ListJobsTests(TestCase):
    def setUp(self) -> None:
        Job.objects.create(
            status=Job.STATUS_CREATED, job_type=Job.JOB_TYPE_SEARCH, query="q1"
        )
        Job.objects.create(
            status=Job.STATUS_DOWNLOADING, job_type=Job.JOB_TYPE_DOWNLOAD, query="q2"
        )
        Job.objects.create(
            status=Job.STATUS_CREATED, job_type=Job.JOB_TYPE_EPUB, query="q3"
        )
        Job.objects.create(
            status=Job.STATUS_FAILED, job_type=Job.JOB_TYPE_VERIFY, query="q4"
        )

    def _types(self, response: Any) -> list[tuple[Any, Any]]:
        return [(j["job_type"], j["status"]) for j in payload(response)["results"]]

    def test_envelope_order_and_epub_exclusion(self) -> None:
        response = self.client.get("/downloader/jobs/")
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(
            set(body), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(body["count"], 3)
        self.assertEqual(body["total_pages"], 1)
        self.assertIsNone(body["next"])
        self.assertIsNone(body["previous"])
        # Newest first; the epub job never appears.
        self.assertEqual(
            self._types(response),
            [
                ("verify", "failed"),
                ("download", "downloading"),
                ("search", "created"),
            ],
        )
        # Even an explicit epub filter yields the (empty) non-epub list.
        response = self.client.get("/downloader/jobs/", {"job_type": "epub"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["count"], 0)
        self.assertEqual(payload(response)["results"], [])

    def test_list_item_pins_nested_search_results(self) -> None:
        # The whole item, nested snapshot included: key order, null vs absent,
        # dropped unknown keys. The list and get_job must agree on it.
        job = Job.objects.create(
            status=Job.STATUS_SEARCH_COMPLETED,
            job_type=Job.JOB_TYPE_SEARCH,
            query="nested",
            search_results={
                "status": "success",
                "partial": False,
                "extra_key": "dropme",
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "sources": [
                            {
                                "index": 0,
                                "url": "http://a.invalid/x",
                                "info": "Webnovel",
                                "cover": None,
                                "added": True,
                                "extra": 1,
                            },
                            {"index": 1, "url": "http://b.invalid/x"},
                        ],
                    },
                    {"index": 1, "title": "Empty", "sources": []},
                    {"index": 2, "title": None, "sources": None},
                ],
            },
            selected_novel={
                "title": "Solo",
                "volumes": 1,
                "chapters": 3,
                "url": "http://a.invalid/x",
            },
            output_files=["a.json"],
        )
        expected = {
            "id": str(job.id),
            "status": "search_completed",
            "status_display": "Search Completed",
            "job_type": "search",
            "query": "nested",
            "progress": 0,
            "total_items": 0,
            "progress_unit": "chapters",
            "progress_percentage": 0,
            "search_results": {
                "status": "success",
                "results": [
                    {
                        "index": 0,
                        "title": "Solo",
                        "sources": [
                            {
                                "index": 0,
                                "url": "http://a.invalid/x",
                                "info": "Webnovel",
                                "cover": None,
                                "added": True,
                            },
                            {"index": 1, "url": "http://b.invalid/x"},
                        ],
                    },
                    {"index": 1, "title": "Empty", "sources": []},
                    {"index": 2, "title": None, "sources": None},
                ],
                "partial": False,
            },
            "selected_novel": {
                "title": "Solo",
                "volumes": 1,
                "chapters": 3,
                "url": "http://a.invalid/x",
            },
            "output_path": None,
            "output_files": ["a.json"],
            "error_message": None,
            "import_message": None,
        }
        listed = next(
            j
            for j in payload(self.client.get("/downloader/jobs/"))["results"]
            if j["id"] == str(job.id)
        )
        single = payload(self.client.get(f"/downloader/jobs/{job.id}/"))
        for item in (listed, single):
            self.assertEqual(
                list(item),
                [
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
                ],
            )
            self.assertTrue(item.pop("created_at").endswith("Z"))
            self.assertTrue(item.pop("updated_at").endswith("Z"))
            self.assertEqual(item, expected)

    def test_job_type_filter_and_errors(self) -> None:
        response = self.client.get("/downloader/jobs/", {"job_type": "download"})
        self.assertEqual(self._types(response), [("download", "downloading")])

        # epub is a valid choice, but epub jobs are excluded from the list: empty.
        response = self.client.get("/downloader/jobs/", {"job_type": "epub"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["count"], 0)
        self.assertEqual(payload(response)["results"], [])

        response = self.client.get("/downloader/jobs/?job_type=banana")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            invalid("job_type", '"banana" is not a valid choice.'),
        )

        response = self.client.get("/downloader/jobs/?job_type=search,download")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            invalid("job_type", '"search,download" is not a valid choice.'),
        )

        # Empty means unfiltered; a repeated param keeps the last value.
        response = self.client.get("/downloader/jobs/?job_type=")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["count"], 3)
        response = self.client.get(
            "/downloader/jobs/?job_type=search&job_type=download"
        )
        self.assertEqual(self._types(response), [("download", "downloading")])

    def test_job_type_and_active_errors_report_both_keys(self) -> None:
        response = self.client.get("/downloader/jobs/?job_type=banana&active=banana")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            {
                "detail": '"banana" is not a valid choice.',
                "code": "invalid",
                "errors": {
                    "job_type": ['"banana" is not a valid choice.'],
                    "active": ["Must be a valid boolean."],
                },
            },
        )

    def test_bad_filter_and_bad_page_report_both_keys(self) -> None:
        response = self.client.get("/downloader/jobs/?job_type=banana&page=abc")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            {
                "detail": '"banana" is not a valid choice.',
                "code": "invalid",
                "errors": {
                    "job_type": ['"banana" is not a valid choice.'],
                    "page": ["Must be a positive integer."],
                },
            },
        )

    def test_active_filter_values(self) -> None:
        active = [("download", "downloading"), ("search", "created")]
        everything = [
            ("verify", "failed"),
            ("download", "downloading"),
            ("search", "created"),
        ]
        for value in ("1", "true", "True", "TRUE", "yes", "YES", "on", "t", "y"):
            with self.subTest(active=value):
                response = self.client.get("/downloader/jobs/", {"active": value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._types(response), active)
        for value in ("0", "false", "FALSE", "no", "off", "f", "n", ""):
            with self.subTest(active=value):
                response = self.client.get("/downloader/jobs/", {"active": value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._types(response), everything)

        response = self.client.get("/downloader/jobs/", {"active": "banana"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response), invalid("active", "Must be a valid boolean.")
        )

    def test_pagination_edges(self) -> None:
        cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
            ({"page": 0}, invalid("page", "Must be a positive integer.")),
            ({"page": -1}, invalid("page", "Must be a positive integer.")),
            ({"page": "abc"}, invalid("page", "Must be a positive integer.")),
            ({"page": "1_0"}, invalid("page", "Must be a positive integer.")),
            ({"page": ""}, invalid("page", "Must be a positive integer.")),
            ({"page_size": 0}, invalid("page_size", "Must be a positive integer.")),
            ({"page_size": "abc"}, invalid("page_size", "Must be a positive integer.")),
            ({"page_size": 101}, invalid("page_size", "Must be at most 100.")),
        ]
        for params, expected in cases:
            with self.subTest(params=params):
                response = self.client.get("/downloader/jobs/", params)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)

        response = self.client.get("/downloader/jobs/", {"page": 99})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response), {"detail": "Invalid page.", "code": "not_found"}
        )

        response = self.client.get("/downloader/jobs/", {"page_size": 2})
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(body["count"], 3)
        self.assertEqual(body["total_pages"], 2)
        self.assertEqual(
            body["next"], "http://testserver/downloader/jobs/?page=2&page_size=2"
        )
        self.assertIsNone(body["previous"])

        response = self.client.get("/downloader/jobs/?page=1&page=2&page_size=2")
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(len(body["results"]), 1)
        self.assertEqual(
            body["previous"], "http://testserver/downloader/jobs/?page_size=2"
        )

        # Whitespace around the number is tolerated by int().
        response = self.client.get("/downloader/jobs/", {"page": " 1 "})
        self.assertEqual(response.status_code, 200)


class DownloaderAuthTests(TestCase):
    """Anonymous access and an optional user: no ownership checks anywhere (pinned)."""

    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(
            username="owner", email="owner@example.com", password="x"
        )
        self.other = CustomUser.objects.create_user(
            username="other", email="other@example.com", password="x"
        )
        self.token = ApiToken.objects.create(user=self.user)
        self.job = Job.objects.create(
            status=Job.STATUS_CREATED, query="some query", user=self.user
        )

    def test_anonymous_reads_any_job(self) -> None:
        for url in (
            f"/downloader/jobs/{self.job.id}/",
            f"/downloader/search/status/{self.job.id}/",
            "/downloader/jobs/",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_other_user_reads_and_cancels_any_job(self) -> None:
        # Characterization (observation): status/results/cancel never check
        # ownership beyond the job lookup -- kept exactly as published.
        self.client.force_login(self.other)
        self.assertEqual(
            self.client.get(f"/downloader/jobs/{self.job.id}/").status_code, 200
        )
        self.assertEqual(
            self.client.get(f"/downloader/search/status/{self.job.id}/").status_code,
            200,
        )
        response = self.client.post(f"/downloader/jobs/cancel/{self.job.id}/")
        self.assertEqual(response.status_code, 204)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, Job.STATUS_FAILED)

    def test_token_user_is_attributed(self) -> None:
        headers = {"authorization": f"Token {self.token.key}"}
        response = post_json(
            self.client, SEARCH_START, {"query": "some query"}, headers=headers
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(Job.objects.get(id=payload(response)["id"]).user, self.user)

        response = post_json(
            self.client,
            DIRECT_START,
            {"novel_url": "http://example.invalid/novel"},
            headers=headers,
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(Job.objects.get(id=payload(response)["id"]).user, self.user)

    def test_session_user_is_attributed_and_fills_missing_owner(self) -> None:
        self.client.force_login(self.user)
        response = post_json(self.client, SEARCH_START, {"query": "some query"})
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(Job.objects.get(id=payload(response)["id"]).user, self.user)

        job = completed_search_job()
        response = post_json(self.client, f"/downloader/download/start/{job.id}/", {})
        self.assertEqual(response.status_code, 201, payload(response))
        job.refresh_from_db()
        self.assertEqual(job.user, self.user)

        # ...but never overwrites an existing owner.
        owned = completed_search_job(user=self.other)
        response = post_json(self.client, f"/downloader/download/start/{owned.id}/", {})
        self.assertEqual(response.status_code, 201, payload(response))
        owned.refresh_from_db()
        self.assertEqual(owned.user, self.other)

    def test_invalid_token_is_401_on_reads_and_writes(self) -> None:
        headers = {"authorization": "Token deadbeef"}
        expected = {"detail": "Invalid token.", "code": "authentication_failed"}
        for response in (
            self.client.get(f"/downloader/jobs/{self.job.id}/", headers=headers),
            self.client.get("/downloader/jobs/", headers=headers),
            post_json(
                self.client, SEARCH_START, {"query": "some query"}, headers=headers
            ),
        ):
            self.assertEqual(response.status_code, 401, payload(response))
            self.assertEqual(payload(response), expected)
            self.assertEqual(response.headers["WWW-Authenticate"], "Token")

    def test_token_header_edge_forms(self) -> None:
        response = post_json(
            self.client,
            SEARCH_START,
            {"query": "some query"},
            headers={"authorization": "Token"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            payload(response)["detail"],
            "Invalid token header. No credentials provided.",
        )

        # A non-Token scheme falls through to anonymous.
        response = post_json(
            self.client,
            SEARCH_START,
            {"query": "some query"},
            headers={"authorization": f"Bearer {self.token.key}"},
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertIsNone(Job.objects.get(id=payload(response)["id"]).user)

    def test_session_writes_still_get_the_csrf_check(self) -> None:
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)

        response = post_json(csrf_client, SEARCH_START, {"query": "some query"})
        self.assertEqual(response.status_code, 403, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "CSRF Failed: CSRF cookie not set.",
                "code": "permission_denied",
            },
        )

        csrf_client.get("/csrf-token/")
        response = post_json(csrf_client, SEARCH_START, {"query": "some query"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            payload(response),
            {"detail": "CSRF Failed: CSRF token missing.", "code": "permission_denied"},
        )

        response = post_json(
            csrf_client,
            SEARCH_START,
            {"query": "some query"},
            HTTP_X_CSRFTOKEN=csrf_client.cookies["csrftoken"].value,
        )
        self.assertEqual(response.status_code, 201, payload(response))

        # Anonymous unsafe requests get no CSRF check.
        anon = Client(enforce_csrf_checks=True)
        response = post_json(anon, SEARCH_START, {"query": "some query"})
        self.assertEqual(response.status_code, 201, payload(response))


class DownloaderMethodTests(TestCase):
    def test_wrong_methods_are_json_405(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        for method, url in [
            ("get", SEARCH_START),
            ("get", f"/downloader/jobs/cancel/{job.id}/"),
            ("post", f"/downloader/jobs/{job.id}/"),
            ("delete", "/downloader/jobs/"),
            ("put", f"/downloader/download/status/{job.id}/"),
        ]:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 405, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": f'Method "{method.upper()}" not allowed.',
                        "code": "method_not_allowed",
                    },
                )
                self.assertIn("Allow", response.headers)


class MediaTypeTests(TestCase):
    """Ported characterization (accepted differences, same as library
    folders and chat): the published API accepted form bodies and rejected
    text/plain with 415; Ninja parses the body as JSON regardless of
    content type and has no form parser, so a form body is now a 400
    parse error and text/plain JSON is accepted. The frontend sends JSON."""

    def test_form_body_is_rejected(self) -> None:
        response = self.client.post(SEARCH_START, data={"query": "some query"})
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(payload(response)["code"], "parse_error")

    def test_text_plain_json_is_accepted(self) -> None:
        response = self.client.post(
            SEARCH_START,
            data=json.dumps({"query": "some query"}),
            content_type="text/plain",
        )
        self.assertEqual(response.status_code, 201, payload(response))
