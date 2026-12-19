"""Endpoint-level checks of the API error contract (detail + code + context/errors)."""

import json
import uuid

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from lncrawler_api.models import Chapter, Job
from lncrawler_api.tests.helpers import make_novel, make_source, payload


class DownloaderErrorContractTests(TestCase):
    def setUp(self) -> None:
        self.client = Client()

    def test_job_not_found_is_404_with_code(self) -> None:
        job_id = uuid.uuid4()
        response = self.client.get(reverse("api:get_search_status", args=[job_id]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response),
            {"detail": f"Job with ID {job_id} not found", "code": "job_not_found"},
        )

    @override_settings(DEBUG=False)
    def test_non_uuid_job_id_is_404_not_500(self) -> None:
        for method, url in (
            ("get", "/downloader/search/status/not-a-uuid/"),
            ("get", "/downloader/search/results/not-a-uuid/"),
            ("post", "/downloader/download/start/not-a-uuid/"),
            ("get", "/downloader/download/status/not-a-uuid/"),
            ("get", "/downloader/download/results/not-a-uuid/"),
            ("post", "/downloader/jobs/cancel/not-a-uuid/"),
            ("get", "/downloader/jobs/not-a-uuid/"),
        ):
            with self.subTest(url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(), {"detail": "Not found.", "code": "not_found"}
                )

    def test_invalid_job_state_is_409_with_current_status(self) -> None:
        job = Job.objects.create(status=Job.STATUS_CREATED, query="some query")
        response = self.client.get(reverse("api:get_download_results", args=[job.id]))
        self.assertEqual(response.status_code, 409)
        body = payload(response)
        self.assertEqual(body["code"], "invalid_job_state")
        self.assertEqual(body["detail"], "Download not completed")
        self.assertEqual(body["context"], {"current_status": "Created"})

    def test_short_query_is_400(self) -> None:
        response = self.client.post(
            reverse("api:start_search"),
            {"query": "ab"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        body = payload(response)
        self.assertEqual(body["detail"], "Query must be at least 3 characters long")
        self.assertEqual(
            body["errors"], {"query": ["Query must be at least 3 characters long"]}
        )

    def test_invalid_download_index_is_400(self) -> None:
        response = self.client.post(
            reverse("api:start_download", args=[uuid.uuid4()]),
            {"novel_index": "abc"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("novel_index", payload(response)["errors"])

    def test_invalid_job_type_query_is_400(self) -> None:
        response = self.client.get(reverse("api:list_jobs"), {"job_type": "banana"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("job_type", payload(response)["errors"])

    def test_invalid_active_query_is_400(self) -> None:
        response = self.client.get(reverse("api:list_jobs"), {"active": "banana"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("active", payload(response)["errors"])

    def test_valid_job_type_query_is_accepted(self) -> None:
        response = self.client.get(reverse("api:list_jobs"), {"job_type": "download"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["results"], [])

    def test_invalid_json_is_400(self) -> None:
        response = self.client.post(
            reverse("api:start_search"),
            data="{not json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(payload(response)["code"], "parse_error")

    def test_bad_direct_download_url_is_400(self) -> None:
        response = self.client.post(
            reverse("api:start_direct_download"),
            {"novel_url": "not a url"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        body = payload(response)
        self.assertEqual(body["detail"], "Valid URL is required (must start with http)")
        self.assertEqual(
            body["errors"],
            {"novel_url": ["Valid URL is required (must start with http)"]},
        )

    def test_start_search_returns_the_job(self) -> None:
        response = self.client.post(
            reverse("api:start_search"),
            {"query": "some query"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(body["status"], Job.STATUS_CREATED)
        self.assertEqual(body["job_type"], Job.JOB_TYPE_SEARCH)
        self.assertNotIn("job_id", body)
        self.assertTrue(Job.objects.filter(id=body["id"]).exists())


class ChapterErrorContractTests(TestCase):
    def setUp(self) -> None:
        self.client = Client()
        self.novel = make_novel("Contract", "contract")
        self.source = make_source(self.novel)
        self.source.source_slug = "site"
        self.source.save(update_fields=["source_slug"])
        self.chapter = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://contract/1",
            title="Chapter 1",
            has_content=False,
        )

    def _chapter_url(self) -> str:
        return reverse(
            "api:chapter_content_by_number",
            kwargs={
                "novel_slug": "contract",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )

    def test_unavailable_chapter_is_404_with_context(self) -> None:
        response = self.client.get(self._chapter_url())
        self.assertEqual(response.status_code, 404)
        body = payload(response)
        self.assertEqual(body["detail"], "Chapter unavailable.")
        self.assertEqual(body["code"], "chapter_unavailable")
        self.assertEqual(body["context"]["chapter_id"], 1)
        self.assertIn("prev_chapter", body["context"])

    def test_dmca_chapter_is_451(self) -> None:
        self.novel.is_dmca = True
        self.novel.save(update_fields=["is_dmca"])
        response = self.client.get(self._chapter_url())
        self.assertEqual(response.status_code, 451)
        self.assertEqual(
            payload(response),
            {
                "detail": "This work is unavailable due to a DMCA takedown request.",
                "code": "unavailable_for_legal_reasons",
            },
        )


class AuthErrorContractTests(TestCase):
    def setUp(self) -> None:
        self.client = Client()
        self.user = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="contract", email="contract@example.com", password="x"
        )

    def test_register_field_errors_carry_errors_key(self) -> None:
        response = self.client.post(
            reverse("api:register"), {}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        body = payload(response)
        self.assertEqual(body["code"], "invalid")
        self.assertIn("username", body["errors"])
        self.assertIn("password", body["errors"])

    def test_invalid_login_is_401(self) -> None:
        response = self.client.post(
            reverse("api:login"),
            {"username": "contract", "password": "wrong"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            payload(response),
            {"detail": "Invalid Credentials", "code": "authentication_failed"},
        )

    def test_user_exists_reports_taken_username(self) -> None:
        response = self.client.get(reverse("api:user_exists"), {"username": "contract"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            payload(response), {"username_exists": True, "email_exists": False}
        )

    def test_user_exists_invalid_email_is_400(self) -> None:
        response = self.client.get(
            reverse("api:user_exists"), {"email": "not-an-email"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", payload(response)["errors"])

    def test_revision_conflict_carries_current_slot_in_context(self) -> None:
        self.client.force_login(self.user)
        response = self.client.put(
            reverse("api:reader_settings_slot", kwargs={"slot": "desktop"}),
            data=json.dumps(
                {"data": {"fontSize": 20}, "base_revision": 3, "schema_version": 1}
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 409)
        body = payload(response)
        self.assertEqual(body["code"], "revision_conflict")
        self.assertEqual(body["context"], {"revision": None})
