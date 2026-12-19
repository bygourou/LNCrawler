"""The API error contract: every error body is detail + code (+ context/errors).

The throwaway Ninja operations below are mounted through a test-local URLconf
(this module) and share the production exception handlers, so each exception
type is driven through the real Ninja dispatch, headers included.
"""

import json
from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, HttpRequest, HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import path
from ninja import NinjaAPI
from ninja.errors import AuthenticationError

from api_project.error_views import handler404, handler500  # noqa: F401 -- this module is a URLconf in these tests, Django looks both up on it
from api_project.ninja_api import ninja_api
from lncrawler_api import api_errors
from lncrawler_api.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UnavailableForLegalReasons,
)


class LockedError(DomainError):
    code = "chapter_locked"
    status_code = 423


api = NinjaAPI(
    title="api errors",
    version="1.0.0",
    docs_url=None,
    openapi_url=None,
    urls_namespace="api_errors_test",
)
# Same handlers as production (test-only sharing of the registry dict).
api._exception_handlers = ninja_api._exception_handlers


@api.get("/domain-error/")
def _domain_error(request: HttpRequest) -> None:
    raise DomainError("Something is wrong.")


@api.get("/domain-error-context/")
def _domain_error_context(request: HttpRequest) -> None:
    raise DomainError("Chapter locked.", context={"unlock_at": "2099-01-01"})


@api.get("/custom-domain-error/")
def _custom_domain_error(request: HttpRequest) -> None:
    raise LockedError("Chapter locked.", context={"chapter": 12})


@api.get("/validation-fields/")
def _validation_fields(request: HttpRequest) -> None:
    raise api_errors.ValidationError(
        {
            "title": ["Title is bad."],
            "items": [{"name": ["Bad name."]}, {"name": ["Also bad."]}],
            "non_field_errors": ["Form is invalid."],
        }
    )


@api.get("/validation-list/")
def _validation_list(request: HttpRequest) -> None:
    raise api_errors.ValidationError(["First problem.", "Second problem."])


@api.get("/django-validation-message/")
def _django_validation_message(request: HttpRequest) -> None:
    raise DjangoValidationError("Plain bad.")


@api.get("/not-found-default/")
def _not_found_default(request: HttpRequest) -> None:
    raise api_errors.NotFound()


@api.get("/http404-default/")
def _http404_default(request: HttpRequest) -> None:
    raise Http404()


@api.get("/http404-custom/")
def _http404_custom(request: HttpRequest) -> None:
    raise Http404("No such novel.")


@api.get("/permission-denied/")
def _permission_denied(request: HttpRequest) -> None:
    raise api_errors.PermissionDenied()


@api.get("/django-permission-denied/")
def _django_permission_denied(request: HttpRequest) -> None:
    raise DjangoPermissionDenied("Django says no.")


@api.get("/not-authenticated/")
def _not_authenticated(request: HttpRequest) -> None:
    raise AuthenticationError()


@api.get("/throttled/")
def _throttled(request: HttpRequest) -> None:
    raise api_errors.Throttled(wait=5)


@api.get("/unknown/")
def _unknown(request: HttpRequest) -> None:
    raise RuntimeError("boom")


def _boom(request: HttpRequest) -> HttpResponse:
    raise RuntimeError("boom")


urlpatterns: list[Any] = [
    path("", api.urls),
    path("boom/", _boom),
    path("admin/boom/", _boom),
    path("seo/boom/", _boom),
]

_TEST_URLCONF = "lncrawler_api.tests.test_api_errors"


@override_settings(ROOT_URLCONF=_TEST_URLCONF)
class ExceptionHandlerTests(SimpleTestCase):
    def test_domain_error(self) -> None:
        response = self.client.get("/domain-error/")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"detail": "Something is wrong.", "code": "domain_error"}
        )

    def test_domain_error_context(self) -> None:
        response = self.client.get("/domain-error-context/")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {
                "detail": "Chapter locked.",
                "code": "domain_error",
                "context": {"unlock_at": "2099-01-01"},
            },
        )

    def test_custom_domain_error_subclass(self) -> None:
        response = self.client.get("/custom-domain-error/")
        self.assertEqual(response.status_code, 423)
        self.assertEqual(
            response.json(),
            {
                "detail": "Chapter locked.",
                "code": "chapter_locked",
                "context": {"chapter": 12},
            },
        )

    def test_validation_error_with_fields_and_non_field(self) -> None:
        response = self.client.get("/validation-fields/")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {
                "detail": "Form is invalid.",
                "code": "invalid",
                "errors": {
                    "title": ["Title is bad."],
                    "items.0.name": ["Bad name."],
                    "items.1.name": ["Also bad."],
                },
            },
        )

    def test_validation_error_list(self) -> None:
        response = self.client.get("/validation-list/")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(), {"detail": "First problem.", "code": "invalid"}
        )

    def test_django_validation_error_is_reraised(self) -> None:
        with self.assertRaises(DjangoValidationError):
            self.client.get("/django-validation-message/")

    def test_not_found_default(self) -> None:
        response = self.client.get("/not-found-default/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Not found.", "code": "not_found"})

    def test_http404_default(self) -> None:
        response = self.client.get("/http404-default/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Not found.", "code": "not_found"})

    def test_http404_custom_message_kept(self) -> None:
        response = self.client.get("/http404-custom/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(), {"detail": "No such novel.", "code": "not_found"}
        )

    def test_permission_denied_default(self) -> None:
        response = self.client.get("/permission-denied/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json(),
            {
                "detail": "You do not have permission to perform this action.",
                "code": "permission_denied",
            },
        )

    def test_django_permission_denied(self) -> None:
        response = self.client.get("/django-permission-denied/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json(),
            {"detail": "Django says no.", "code": "permission_denied"},
        )

    def test_not_authenticated_keeps_header(self) -> None:
        response = self.client.get("/not-authenticated/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["WWW-Authenticate"], "Token")
        self.assertEqual(
            response.json(),
            {
                "detail": "Authentication credentials were not provided.",
                "code": "not_authenticated",
            },
        )

    def test_throttled_keeps_retry_after(self) -> None:
        response = self.client.get("/throttled/")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "5")
        self.assertEqual(response.json()["code"], "throttled")

    def test_unknown_exception_is_reraised(self) -> None:
        with self.assertRaises(RuntimeError):
            self.client.get("/unknown/")


@override_settings(ROOT_URLCONF=_TEST_URLCONF, DEBUG=False)
class Handler404500Tests(SimpleTestCase):
    def test_handler404_json_for_api_path(self) -> None:
        response = self.client.get("/no-such-api-route/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Not found.", "code": "not_found"})

    def test_handler404_json_for_similar_prefixes(self) -> None:
        for url in ("/admin-notes/", "/seo-notes/", "/sitemap.xmlfoo/"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(), {"detail": "Not found.", "code": "not_found"}
                )

    def test_handler404_html_for_admin_and_seo_paths(self) -> None:
        # (The real admin site catch-all redirects instead of 404ing, so the
        # admin case is exercised here, against the test URLconf.)
        for url in ("/admin/no-such-page/", "/seo/no-such-page/"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.headers["Content-Type"], "text/html; charset=utf-8"
                )

    def test_handler500_json_for_api_path(self) -> None:
        self.client.raise_request_exception = False
        with self.assertLogs("django.request", level="ERROR"):
            response = self.client.get("/boom/")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json(), {"detail": "Server error.", "code": "server_error"}
        )

    def test_handler500_html_for_admin_and_seo(self) -> None:
        self.client.raise_request_exception = False
        for url in ("/admin/boom/", "/seo/boom/"):
            with (
                self.subTest(url=url),
                self.assertLogs("django.request", level="ERROR"),
            ):
                response = self.client.get(url)
            self.assertEqual(response.status_code, 500)
            self.assertEqual(
                response.headers["Content-Type"], "text/html; charset=utf-8"
            )


@override_settings(DEBUG=False)
class RootUrlconfHandlerTests(SimpleTestCase):
    """handler404 registered in api_project.urls, against the real URLconf."""

    def test_404_json_for_unknown_api_path(self) -> None:
        response = self.client.get("/definitely-not-an-api-route/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Not found.", "code": "not_found"})

    def test_404_html_for_seo_and_sitemap_paths(self) -> None:
        for url in (
            "/seo/definitely-not-here/",
            "/sitemap.xml/extra/",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.headers["Content-Type"], "text/html; charset=utf-8"
                )


class DomainErrorTests(SimpleTestCase):
    def test_str_is_detail_and_context_defaults_to_none(self) -> None:
        exc = DomainError("Nope.")
        self.assertEqual(str(exc), "Nope.")
        self.assertEqual(exc.detail, "Nope.")
        self.assertIsNone(exc.context)
        self.assertEqual(exc.code, "domain_error")
        self.assertEqual(exc.status_code, 400)

    def test_generic_subclasses(self) -> None:
        for exc, code, status in (
            (NotFoundError("gone"), "not_found", 404),
            (ConflictError("clash"), "conflict", 409),
            (
                UnavailableForLegalReasons("blocked"),
                "unavailable_for_legal_reasons",
                451,
            ),
        ):
            with self.subTest(code=code):
                self.assertEqual(exc.code, code)
                self.assertEqual(exc.status_code, status)
                response = ninja_api.on_exception(RequestFactory().get("/"), exc)
                self.assertEqual(response.status_code, status)
                self.assertEqual(
                    json.loads(response.content),
                    {"detail": exc.detail, "code": code},
                )

    def test_unknown_exception_is_reraised_by_handler(self) -> None:
        with self.assertRaises(RuntimeError):
            ninja_api.on_exception(RequestFactory().get("/"), RuntimeError("boom"))
