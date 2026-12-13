"""The API error contract: every error body is detail + code (+ context/errors).

The throwaway views below are registered through a test-local URLconf (this
module) so each exception type can be driven through the real DRF dispatch,
headers included.
"""

from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, HttpRequest, HttpResponse
from django.test import SimpleTestCase, override_settings
from django.urls import path
from rest_framework.authentication import TokenAuthentication
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import (
    NotAuthenticated,
    NotFound,
    PermissionDenied,
    Throttled,
)
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.error_views import handler404, handler500  # noqa: F401 -- this module is a URLconf in these tests, Django looks both up on it
from api_project.exception_handler import api_exception_handler
from lncrawler_api.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UnavailableForLegalReasons,
)


class LockedError(DomainError):
    code = "chapter_locked"
    status_code = 423


@api_view(["GET"])
def _domain_error(request: Request) -> Response:
    raise DomainError("Something is wrong.")


@api_view(["GET"])
def _domain_error_context(request: Request) -> Response:
    raise DomainError("Chapter locked.", context={"unlock_at": "2099-01-01"})


@api_view(["GET"])
def _custom_domain_error(request: Request) -> Response:
    raise LockedError("Chapter locked.", context={"chapter": 12})


@api_view(["GET"])
def _drf_validation_fields(request: Request) -> Response:
    raise DRFValidationError(
        {
            "title": ["Title is bad."],
            "items": [{"name": ["Bad name."]}, {"name": ["Also bad."]}],
            "non_field_errors": ["Form is invalid."],
        }
    )


@api_view(["GET"])
def _drf_validation_list(request: Request) -> Response:
    raise DRFValidationError(["First problem.", "Second problem."])


@api_view(["GET"])
def _django_validation_message(request: Request) -> Response:
    raise DjangoValidationError("Plain bad.")


@api_view(["GET"])
def _not_found_default(request: Request) -> Response:
    raise NotFound()


@api_view(["GET"])
def _http404_default(request: Request) -> Response:
    raise Http404()


@api_view(["GET"])
def _http404_custom(request: Request) -> Response:
    raise Http404("No such novel.")


@api_view(["GET"])
def _drf_permission_denied(request: Request) -> Response:
    raise PermissionDenied()


@api_view(["GET"])
def _django_permission_denied(request: Request) -> Response:
    raise DjangoPermissionDenied("Django says no.")


@api_view(["GET"])
@authentication_classes([TokenAuthentication])
@permission_classes([AllowAny])
def _not_authenticated(request: Request) -> Response:
    raise NotAuthenticated()


@api_view(["GET"])
def _throttled(request: Request) -> Response:
    raise Throttled(wait=5)


@api_view(["GET"])
def _unknown(request: Request) -> Response:
    raise RuntimeError("boom")


def _boom(request: HttpRequest) -> HttpResponse:
    raise RuntimeError("boom")


urlpatterns: list[Any] = [
    path("domain-error/", _domain_error),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("domain-error-context/", _domain_error_context),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("custom-domain-error/", _custom_domain_error),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("drf-validation-fields/", _drf_validation_fields),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("drf-validation-list/", _drf_validation_list),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("django-validation-message/", _django_validation_message),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("not-found-default/", _not_found_default),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("http404-default/", _http404_default),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("http404-custom/", _http404_custom),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("drf-permission-denied/", _drf_permission_denied),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("django-permission-denied/", _django_permission_denied),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("not-authenticated/", _not_authenticated),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("throttled/", _throttled),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("unknown/", _unknown),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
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

    def test_drf_validation_error_with_fields_and_non_field(self) -> None:
        response = self.client.get("/drf-validation-fields/")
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

    def test_drf_validation_error_list(self) -> None:
        response = self.client.get("/drf-validation-list/")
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

    def test_drf_permission_denied(self) -> None:
        response = self.client.get("/drf-permission-denied/")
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
                response = api_exception_handler(exc, {})
                self.assertIsNotNone(response)
                assert response is not None
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.data, {"detail": exc.detail, "code": code})

    def test_unknown_exception_returns_none(self) -> None:
        self.assertIsNone(api_exception_handler(RuntimeError("boom"), {}))
