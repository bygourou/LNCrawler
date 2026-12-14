"""Contract tests for the Django Ninja foundation and the library-folders port.

Every assertion here was true of the DRF implementation first (same status
codes, same parsed bodies, same headers) and must stay true of the Ninja
one: the frontend renders ``detail``/``errors`` from ``api_project``'s
exception-handler contract, so the migration is invisible to it.
"""

import json
import uuid
from typing import Any, cast

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.db import transaction
from django.http import Http404, HttpRequest, JsonResponse
from django.middleware.csrf import get_token
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import include, path
from ninja import NinjaAPI, Schema
from ninja.errors import ValidationError as NinjaValidationError
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed, Throttled
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import (
    DrfSessionAuth,
    DrfTokenAuth,
    OptionalAuth,
    ninja_api,
    request_user,
)
from lncrawler_api.errors import ConflictError, NotFoundError
from lncrawler_api.models.users_models import LibraryFolder as LibraryFolderModel

FOLDERS = "/users/library/folders/"
REQUIRED = {
    "detail": "Folder name is required.",
    "code": "invalid",
    "errors": {"name": ["Folder name is required."]},
}
NOT_AUTHENTICATED = {
    "detail": "Authentication credentials were not provided.",
    "code": "not_authenticated",
}
DUPLICATE = {
    "detail": "A folder with this name already exists.",
    "code": "invalid",
    "errors": {"name": ["A folder with this name already exists."]},
}
WWW_AUTHENTICATE = 'Token realm="api"'


def body(response: Any) -> Any:
    return json.loads(response.content.decode())


def post_json(client: Any, data: Any, **extra: Any) -> Any:
    return client.post(
        FOLDERS, data=json.dumps(data), content_type="application/json", **extra
    )


def put_json(client: Any, folder_id: Any, data: Any, **extra: Any) -> Any:
    return client.put(
        f"{FOLDERS}{folder_id}/",
        data=json.dumps(data),
        content_type="application/json",
        **extra,
    )


class LibraryFoldersContractTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(
            username="ninjaowner", email="ninja@example.com", password="pw12345!"
        )
        self.client.force_login(self.user)

    def _create(self, name: str) -> dict[str, Any]:
        created = post_json(self.client, {"name": name})
        self.assertEqual(created.status_code, 201, body(created))
        return cast(dict[str, Any], body(created))

    def test_list_empty_then_created(self) -> None:
        listed = self.client.get(FOLDERS)
        self.assertEqual(listed.status_code, 200, body(listed))
        self.assertEqual(body(listed), [])

        made = self._create("Favorites")
        self.assertEqual(set(made), {"id", "name", "count"})
        self.assertEqual(made["name"], "Favorites")
        self.assertEqual(made["count"], 0)
        uuid.UUID(made["id"])  # parses as a UUID

        listed = self.client.get(FOLDERS)
        self.assertEqual(body(listed), [made])

    def test_unauthenticated_is_401_contract_body_and_header(self) -> None:
        folder_id = self._create("Favorites")["id"]
        self.client.logout()
        for response in (
            self.client.get(FOLDERS),
            post_json(self.client, {"name": "X"}),
            put_json(self.client, folder_id, {"name": "X"}),
            self.client.delete(f"{FOLDERS}{folder_id}/"),
        ):
            self.assertEqual(response.status_code, 401, body(response))
            self.assertEqual(body(response), NOT_AUTHENTICATED)
            self.assertEqual(response.headers["WWW-Authenticate"], WWW_AUTHENTICATE)

    def test_validation_bodies_missing_null_blank_long_wrong_type(self) -> None:
        cases = [
            ({}, REQUIRED),
            ({"name": None}, REQUIRED),
            ({"name": "   "}, REQUIRED),
            (
                {"name": "x" * 256},
                {
                    "detail": "Ensure this field has no more than 255 characters.",
                    "code": "invalid",
                    "errors": {
                        "name": ["Ensure this field has no more than 255 characters."]
                    },
                },
            ),
            (
                {"name": ["a"]},
                {
                    "detail": "Not a valid string.",
                    "code": "invalid",
                    "errors": {"name": ["Not a valid string."]},
                },
            ),
        ]
        for payload_data, expected in cases:
            with self.subTest(payload=payload_data):
                response = post_json(self.client, payload_data)
                self.assertEqual(response.status_code, 400, body(response))
                self.assertEqual(body(response), expected)

    def test_duplicate_name_is_400_contract_body(self) -> None:
        self._create("Favorites")
        duplicate = post_json(self.client, {"name": "Favorites"})
        self.assertEqual(duplicate.status_code, 400, body(duplicate))
        self.assertEqual(body(duplicate), DUPLICATE)

    def test_numeric_name_is_coerced_like_drf_charfield(self) -> None:
        # DRF CharField converts int/float to str; documented parity quirk.
        created = post_json(self.client, {"name": 123})
        self.assertEqual(created.status_code, 201, body(created))
        self.assertEqual(body(created)["name"], "123")

    def test_rename_folder(self) -> None:
        folder_id = self._create("Favorites")["id"]
        self._create("Watch later")

        renamed = put_json(self.client, folder_id, {"name": "Best"})
        self.assertEqual(renamed.status_code, 200, body(renamed))
        renamed_body = body(renamed)
        self.assertEqual(renamed_body["id"], folder_id)
        self.assertEqual(renamed_body["name"], "Best")
        self.assertEqual(renamed_body["count"], 0)

        # Renaming to the current name is not a duplicate (self excluded).
        same = put_json(self.client, folder_id, {"name": "Best"})
        self.assertEqual(same.status_code, 200, body(same))

        duplicate = put_json(self.client, folder_id, {"name": "Watch later"})
        self.assertEqual(duplicate.status_code, 400, body(duplicate))
        self.assertEqual(body(duplicate), DUPLICATE)

        blank = put_json(self.client, folder_id, {"name": "   "})
        self.assertEqual(blank.status_code, 400, body(blank))
        self.assertEqual(body(blank), REQUIRED)

    def test_rename_unknown_folder_is_404_contract_body(self) -> None:
        response = put_json(self.client, uuid.uuid4(), {"name": "X"})
        self.assertEqual(response.status_code, 404, body(response))
        self.assertEqual(
            body(response),
            {
                "detail": "No LibraryFolder matches the given query.",
                "code": "not_found",
            },
        )

    def test_delete_folder(self) -> None:
        folder_id = self._create("Favorites")["id"]
        deleted = self.client.delete(f"{FOLDERS}{folder_id}/")
        self.assertEqual(
            deleted.status_code, 204, body(deleted) if deleted.content else ""
        )
        self.assertEqual(deleted.content, b"")
        self.assertEqual(body(self.client.get(FOLDERS)), [])

        again = self.client.delete(f"{FOLDERS}{folder_id}/")
        self.assertEqual(again.status_code, 404, body(again))
        self.assertEqual(body(again)["code"], "not_found")

    def test_empty_body_is_the_drf_required_shape(self) -> None:
        # DRF parsed an empty body as {} and reported every required
        # field; Ninja reports the whole payload missing, and the
        # handler expands it back to the per-field errors.
        folder_id = self._create("Favorites")["id"]
        for response in (
            self.client.post(FOLDERS, data=b"", content_type="application/json"),
            self.client.put(
                f"{FOLDERS}{folder_id}/", data=b"", content_type="application/json"
            ),
        ):
            self.assertEqual(response.status_code, 400, body(response))
            self.assertEqual(body(response), REQUIRED)

    def test_malformed_uuid_is_a_json_404(self) -> None:
        # The {uuid:folder_id} converter keeps malformed ids out of the
        # route entirely, so they 404 like they did under DRF's <uuid:>.
        for response in (
            self.client.put(
                f"{FOLDERS}not-a-uuid/",
                data=json.dumps({"name": "X"}),
                content_type="application/json",
            ),
            self.client.delete(f"{FOLDERS}not-a-uuid/"),
        ):
            self.assertEqual(response.status_code, 404, body(response))
            self.assertEqual(
                body(response), {"detail": "Not found.", "code": "not_found"}
            )

    def test_wrong_method_is_the_json_405_with_allow(self) -> None:
        for method in ("patch", "delete", "put", "options"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    FOLDERS, data="{}", content_type="application/json"
                )
                self.assertEqual(response.status_code, 405, body(response))
                self.assertEqual(
                    body(response),
                    {
                        "detail": f'Method "{method.upper()}" not allowed.',
                        "code": "method_not_allowed",
                    },
                )
                self.assertIn("GET", response.headers["Allow"])
                self.assertIn("POST", response.headers["Allow"])
        head = self.client.head(FOLDERS)
        self.assertEqual(head.status_code, 405)
        self.assertIn("GET", head.headers["Allow"])

    def test_other_users_folder_is_404_and_invalid_body_leaks_nothing(self) -> None:
        other = get_user_model().objects.create_user(
            username="ninjaother", email="other@example.com", password="pw12345!"
        )
        other_client = Client()
        other_client.force_login(other)
        theirs = body(
            other_client.post(
                FOLDERS,
                data=json.dumps({"name": "Theirs"}),
                content_type="application/json",
            )
        )
        folder_id = theirs["id"]

        renamed = put_json(self.client, folder_id, {"name": "Mine now"})
        self.assertEqual(renamed.status_code, 404, body(renamed))
        self.assertEqual(
            body(renamed),
            {
                "detail": "No LibraryFolder matches the given query.",
                "code": "not_found",
            },
        )
        deleted = self.client.delete(f"{FOLDERS}{folder_id}/")
        self.assertEqual(deleted.status_code, 404, body(deleted))

        # Characterization (accepted, pinned): validation runs before the
        # ownership lookup, so an invalid body on someone else's folder is
        # a 400 -- byte-identical to the same request against a folder
        # that does not exist at all. Nothing about existence leaks.
        invalid_theirs = put_json(self.client, folder_id, {})
        invalid_ghost = put_json(self.client, uuid.uuid4(), {})
        self.assertEqual(invalid_theirs.status_code, 400, body(invalid_theirs))
        self.assertEqual(body(invalid_theirs), REQUIRED)
        self.assertEqual(body(invalid_theirs), body(invalid_ghost))

    def test_token_header_edge_forms(self) -> None:
        token = Token.objects.create(user=self.user)
        anon = Client(enforce_csrf_checks=True)
        cases = [
            ("Token", 401, "Invalid token header. No credentials provided."),
            (
                "Token a b",
                401,
                "Invalid token header. Token string should not contain spaces.",
            ),
        ]
        for header, status, detail in cases:
            with self.subTest(header=header):
                response = post_json(anon, {"name": "Edge"}, HTTP_AUTHORIZATION=header)
                self.assertEqual(response.status_code, status, body(response))
                self.assertEqual(body(response)["detail"], detail)
                self.assertEqual(body(response)["code"], "authentication_failed")
                self.assertEqual(response.headers["WWW-Authenticate"], WWW_AUTHENTICATE)

        lowercase = post_json(
            anon, {"name": "Lower"}, HTTP_AUTHORIZATION=f"token {token.key}"
        )
        self.assertEqual(lowercase.status_code, 201, body(lowercase))

        # A non-Token scheme falls through to session auth (anonymous here).
        bearer = post_json(
            anon, {"name": "Bearer"}, HTTP_AUTHORIZATION=f"Bearer {token.key}"
        )
        self.assertEqual(bearer.status_code, 401, body(bearer))
        self.assertEqual(body(bearer), NOT_AUTHENTICATED)

    def test_csrf_cookie_not_set_reason(self) -> None:
        # No csrftoken cookie fetched first: DRF's reason is the cookie one.
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        response = post_json(csrf_client, {"name": "A"})
        self.assertEqual(response.status_code, 403, body(response))
        self.assertEqual(
            body(response),
            {
                "detail": "CSRF Failed: CSRF cookie not set.",
                "code": "permission_denied",
            },
        )

    def test_session_csrf_enforced_with_contract_body(self) -> None:
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        # Like the frontend (api.ts), fetch the csrftoken cookie first: without
        # it DRF's CSRF reason is "CSRF cookie not set.", with it, "missing".
        csrf_client.get("/csrf-token/")
        cookie = csrf_client.cookies["csrftoken"].value

        missing = post_json(csrf_client, {"name": "A"})
        self.assertEqual(missing.status_code, 403, body(missing))
        self.assertEqual(
            body(missing),
            {"detail": "CSRF Failed: CSRF token missing.", "code": "permission_denied"},
        )

        # Same length as the real token, otherwise Django reports the length.
        wrong_token = cookie[:-1] + ("A" if cookie[-1] != "A" else "B")
        wrong = post_json(csrf_client, {"name": "A"}, HTTP_X_CSRFTOKEN=wrong_token)
        self.assertEqual(wrong.status_code, 403, body(wrong))
        self.assertEqual(
            body(wrong),
            {
                "detail": "CSRF Failed: CSRF token from the 'X-Csrftoken' HTTP header incorrect.",
                "code": "permission_denied",
            },
        )

        ok = post_json(csrf_client, {"name": "A"}, HTTP_X_CSRFTOKEN=cookie)
        self.assertEqual(ok.status_code, 201, body(ok))

    def test_token_auth_without_csrf_and_invalid_token(self) -> None:
        token = Token.objects.create(user=self.user)
        anon = Client(enforce_csrf_checks=True)

        created = post_json(
            anon, {"name": "ByToken"}, HTTP_AUTHORIZATION=f"Token {token.key}"
        )
        self.assertEqual(created.status_code, 201, body(created))

        bad = post_json(anon, {"name": "ByToken"}, HTTP_AUTHORIZATION="Token deadbeef")
        self.assertEqual(bad.status_code, 401, body(bad))
        self.assertEqual(
            body(bad), {"detail": "Invalid token.", "code": "authentication_failed"}
        )
        self.assertEqual(bad.headers["WWW-Authenticate"], WWW_AUTHENTICATE)

    def test_malformed_and_nonobject_json(self) -> None:
        folder_id = self._create("Ref")["id"]
        put_url = f"{FOLDERS}{folder_id}/"

        malformed_post = self.client.post(
            FOLDERS, data="{not json", content_type="application/json"
        )
        malformed_put = self.client.put(
            put_url, data="{not json", content_type="application/json"
        )
        self.assertEqual(malformed_post.status_code, 400, body(malformed_post))
        self.assertEqual(body(malformed_post), body(malformed_put))
        self.assertEqual(body(malformed_post)["code"], "parse_error")

        # Characterization (accepted, pinned): a non-object body is
        # 400/invalid in both frameworks, but DRF details "Invalid data.
        # Expected a dictionary, but got list." while Ninja reports the
        # missing inner field. Ninja strips the offending input from its
        # errors, so the received type cannot be reconstructed here.
        nonobject = self.client.post(
            FOLDERS, data=json.dumps([1, 2]), content_type="application/json"
        )
        self.assertEqual(nonobject.status_code, 400, body(nonobject))
        self.assertEqual(body(nonobject), REQUIRED)

    def test_text_plain_json_is_accepted_characterization(self) -> None:
        # Characterization (accepted, pinned): Ninja parses the body as
        # JSON regardless of content type; DRF rejected this with 415.
        created = self.client.post(
            FOLDERS, data=json.dumps({"name": "Plain"}), content_type="text/plain"
        )
        self.assertEqual(created.status_code, 201, body(created))
        self.assertEqual(body(created)["name"], "Plain")


class NinjaHandlerTests(TestCase):
    """Handlers with no public Ninja route yet (domain errors, 404, nesting)."""

    def _render(self, exc: Exception) -> tuple[int, Any]:
        request = RequestFactory().get("/")
        response = ninja_api.on_exception(request, exc)
        return response.status_code, json.loads(response.content.decode())

    def test_domain_errors(self) -> None:
        self.assertEqual(
            self._render(NotFoundError("gone")),
            (404, {"detail": "gone", "code": "not_found"}),
        )
        status, rendered = self._render(ConflictError("clash", context={"x": 1}))
        self.assertEqual(status, 409)
        self.assertEqual(
            rendered, {"detail": "clash", "code": "conflict", "context": {"x": 1}}
        )

    def test_http404_and_django_permission_denied(self) -> None:
        self.assertEqual(
            self._render(Http404()),
            (404, {"detail": "Not found.", "code": "not_found"}),
        )
        self.assertEqual(
            self._render(Http404("no such folder")),
            (404, {"detail": "no such folder", "code": "not_found"}),
        )
        self.assertEqual(
            self._render(DjangoPermissionDenied()),
            (
                403,
                {
                    "detail": "You do not have permission to perform this action.",
                    "code": "permission_denied",
                },
            ),
        )

    def test_throttled_carries_retry_after(self) -> None:
        request = RequestFactory().get("/")
        response = ninja_api.on_exception(request, Throttled(wait=42))
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "42")
        self.assertEqual(
            json.loads(response.content.decode()),
            {
                "detail": "Request was throttled. Expected available in 42 seconds.",
                "code": "throttled",
            },
        )

    def test_auth_header_attribute_is_copied_to_www_authenticate(self) -> None:
        request = RequestFactory().get("/")
        exc = AuthenticationFailed("nope")
        cast(Any, exc).auth_header = 'Bearer realm="custom"'
        response = ninja_api.on_exception(request, exc)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["WWW-Authenticate"], 'Bearer realm="custom"')

    def test_authentication_failed_carries_www_authenticate(self) -> None:
        request = RequestFactory().get("/")
        response = ninja_api.on_exception(
            request, AuthenticationFailed("Invalid token.")
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["WWW-Authenticate"], WWW_AUTHENTICATE)
        self.assertEqual(
            json.loads(response.content.decode()),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )

    def test_drf_validation_error_renders_through_drf_formatter(self) -> None:
        status, rendered = self._render(
            DrfValidationError({"name": ["A folder with this name already exists."]})
        )
        self.assertEqual(status, 400)
        self.assertEqual(rendered, DUPLICATE)

    def test_nested_loc_flattens_to_dotted_path(self) -> None:
        exc = NinjaValidationError(
            [
                {
                    "loc": ("body", "payload", "items", 0, "name"),
                    "msg": "Field required",
                    "type": "missing",
                }
            ]
        )
        status, rendered = self._render(exc)
        self.assertEqual(status, 400)
        # The catalogue is keyed by the trailing field name, so a nested
        # "name" gets the folder catalogue text too.
        self.assertEqual(
            rendered["errors"], {"items.0.name": ["Folder name is required."]}
        )

    def test_request_type(self) -> None:
        # Keeps the RequestFactory import honest about the handler signature.
        self.assertIsInstance(RequestFactory().get("/"), HttpRequest)

    def test_unknown_exceptions_propagate(self) -> None:
        # Not swallowed into the error contract: programming errors stay 500s
        # (Django logs them), they never become a rendered body.
        request = RequestFactory().get("/")
        with self.assertRaisesRegex(RuntimeError, "kaboom"):
            ninja_api.on_exception(request, RuntimeError("kaboom"))
        # A non-JSON ValueError re-raises itself out of the parse handler.
        with self.assertRaisesRegex(ValueError, "boom"):
            ninja_api.on_exception(request, ValueError("boom"))


# --- Auth matrix: protected (default) / public (auth=None) / optional ------
# A throwaway NinjaAPI (never mounted by the real URLconf, never in the
# merged schema) carrying the production exception handlers, exercising the
# three auth modes api_project.ninja_api provides.


class WhoAmI(Schema):
    username: str | None
    authenticated: bool


def _who(request: HttpRequest) -> dict[str, Any]:
    user = request_user(request)
    return {
        "username": user.username if user is not None else None,
        "authenticated": user is not None,
    }


_auth_test_api = NinjaAPI(
    title="auth matrix",
    version="1.0.0",
    docs_url=None,
    openapi_url=None,
    urls_namespace="ninja_contract_test",
    auth=[DrfTokenAuth(), DrfSessionAuth()],
)
# Same handlers as production (test-only sharing of the registry dict).
_auth_test_api._exception_handlers = ninja_api._exception_handlers


@_auth_test_api.get("/whoami/", response=WhoAmI)
def _whoami_protected(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@_auth_test_api.get("/whoami-public/", response=WhoAmI, auth=None)
def _whoami_public(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@_auth_test_api.get("/whoami-optional/", response=WhoAmI, auth=OptionalAuth())
def _whoami_optional_get(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@_auth_test_api.post("/whoami-optional/", response=WhoAmI, auth=OptionalAuth())
def _whoami_optional_post(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@_auth_test_api.post("/whoami-public/", response=WhoAmI, auth=None)
def _whoami_public_post(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@_auth_test_api.get("/boom/", auth=None)
def _boom(request: HttpRequest) -> dict[str, Any]:
    raise RuntimeError("kaboom")


@_auth_test_api.post("/atomic-boom/", auth=None)
def _atomic_boom(request: HttpRequest) -> dict[str, Any]:
    user = get_user_model().objects.get(username="contractowner")
    with transaction.atomic():
        LibraryFolderModel.objects.create(user=user, name="atomic-boom")
        raise ConflictError("clash")
    return {}  # pragma: no cover - the raise above always fires


def _csrf_token_view(request: HttpRequest) -> JsonResponse:
    get_token(request)
    return JsonResponse({})


_auth_patterns, _auth_app_name, _auth_namespace = _auth_test_api.urls
urlpatterns: list[Any] = [
    path("csrf-token/", _csrf_token_view),
    path("", include((_auth_patterns, _auth_app_name), namespace=_auth_namespace)),
]


@override_settings(ROOT_URLCONF="lncrawler_api.tests.test_ninja_contract")
class AuthMatrixTests(TestCase):
    def setUp(self) -> None:
        self.user = get_user_model().objects.create_user(
            username="contractowner", email="contract@example.com", password="pw12345!"
        )
        self.token = Token.objects.create(user=self.user)
        self.session_client = Client(enforce_csrf_checks=True)
        self.session_client.force_login(self.user)
        self.session_client.get("/csrf-token/")
        self.csrf_cookie = self.session_client.cookies["csrftoken"].value
        self.anon_client = Client(enforce_csrf_checks=True)

    def _get(self, client: Any, url: str, **extra: Any) -> Any:
        return client.get(url, **extra)

    def test_protected_matrix(self) -> None:
        anon = self._get(self.anon_client, "/whoami/")
        self.assertEqual(anon.status_code, 401, body(anon))
        self.assertEqual(body(anon), NOT_AUTHENTICATED)
        self.assertEqual(anon.headers["WWW-Authenticate"], WWW_AUTHENTICATE)

        session = self._get(self.session_client, "/whoami/")
        self.assertEqual(session.status_code, 200, body(session))
        self.assertEqual(
            body(session), {"username": "contractowner", "authenticated": True}
        )

        token = self._get(
            self.anon_client,
            "/whoami/",
            HTTP_AUTHORIZATION=f"Token {self.token.key}",
        )
        self.assertEqual(token.status_code, 200, body(token))
        self.assertEqual(body(token)["username"], "contractowner")

        # A present-but-invalid token 401s even with a valid session cookie:
        # token auth runs first and does not fall through (DRF semantics).
        invalid = self._get(
            self.session_client, "/whoami/", HTTP_AUTHORIZATION="Token deadbeef"
        )
        self.assertEqual(invalid.status_code, 401, body(invalid))
        self.assertEqual(body(invalid)["detail"], "Invalid token.")
        self.assertEqual(invalid.headers["WWW-Authenticate"], WWW_AUTHENTICATE)

    def test_public_matrix(self) -> None:
        # auth=None consults no credentials at all: always anonymous here,
        # whatever session cookie or Authorization header rides along.
        for client, extra in (
            (self.anon_client, {}),
            (self.session_client, {}),
            (self.anon_client, {"HTTP_AUTHORIZATION": f"Token {self.token.key}"}),
            (self.anon_client, {"HTTP_AUTHORIZATION": "Token deadbeef"}),
        ):
            with self.subTest(extra=extra):
                response = self._get(client, "/whoami-public/", **extra)
                self.assertEqual(response.status_code, 200, body(response))
                self.assertEqual(
                    body(response), {"username": None, "authenticated": False}
                )
        posted = self.anon_client.post("/whoami-public/")
        self.assertEqual(posted.status_code, 200, body(posted))

    def test_optional_matrix(self) -> None:
        # Anonymous proceeds (both methods, no CSRF because no session user).
        for method in ("get", "post"):
            response = getattr(self.anon_client, method)("/whoami-optional/")
            self.assertEqual(response.status_code, 200, body(response))
            self.assertEqual(body(response), {"username": None, "authenticated": False})

        # Session: safe method needs no CSRF token, unsafe does.
        safe = self._get(self.session_client, "/whoami-optional/")
        self.assertEqual(safe.status_code, 200, body(safe))
        self.assertEqual(body(safe)["username"], "contractowner")

        missing = self.session_client.post("/whoami-optional/")
        self.assertEqual(missing.status_code, 403, body(missing))
        self.assertEqual(
            body(missing),
            {"detail": "CSRF Failed: CSRF token missing.", "code": "permission_denied"},
        )

        with_csrf = self.session_client.post(
            "/whoami-optional/", HTTP_X_CSRFTOKEN=self.csrf_cookie
        )
        self.assertEqual(with_csrf.status_code, 200, body(with_csrf))
        self.assertEqual(body(with_csrf)["username"], "contractowner")

        # Token: proceeds on unsafe methods without any CSRF token.
        token_post = self.anon_client.post(
            "/whoami-optional/", HTTP_AUTHORIZATION=f"Token {self.token.key}"
        )
        self.assertEqual(token_post.status_code, 200, body(token_post))
        self.assertEqual(body(token_post)["username"], "contractowner")

        # Invalid token still 401s (no anonymous fallthrough), session
        # cookie present or not.
        for client in (self.anon_client, self.session_client):
            invalid = self._get(
                client, "/whoami-optional/", HTTP_AUTHORIZATION="Token deadbeef"
            )
            self.assertEqual(invalid.status_code, 401, body(invalid))
            self.assertEqual(body(invalid)["detail"], "Invalid token.")
            self.assertEqual(invalid.headers["WWW-Authenticate"], WWW_AUTHENTICATE)

    def test_unknown_exception_propagates_to_a_500(self) -> None:
        # The test client re-raises (raise_request_exception), proving the
        # exception escaped Ninja/Django instead of being rendered -- in
        # both DEBUG modes (Ninja's default handler would otherwise
        # render a plaintext traceback under DEBUG=True).
        for debug in (True, False):
            with (
                self.subTest(debug=debug),
                self.settings(DEBUG=debug),
                self.assertRaisesRegex(RuntimeError, "kaboom"),
            ):
                self.anon_client.get("/boom/")

    def test_domain_error_inside_transaction_rolls_back(self) -> None:
        response = self.anon_client.post("/atomic-boom/")
        self.assertEqual(response.status_code, 409, body(response))
        self.assertEqual(body(response), {"detail": "clash", "code": "conflict"})
        self.assertFalse(LibraryFolderModel.objects.filter(name="atomic-boom").exists())
