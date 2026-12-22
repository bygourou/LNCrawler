"""``GET /`` (the API root) answers exactly as the published root did.

Every expected body and header below was recorded from dev's published root (the
oracle run of step E2). ``Vary`` shows whether the session was read: anonymous
and session requests carry ``Cookie``; a Token header, a 406 and a 404 do not,
because the published root negotiated and authenticated before the session was touched.
"""

from typing import Any

from django.test import Client, TestCase
from django.urls import reverse

from auth_app.models import ApiToken, CustomUser

SESSION_VARY = "Accept, Cookie, origin"
NO_SESSION_VARY = "Accept, origin"

OK = b"{}"
OPTIONS_BODY = (
    b'{"name":"Api Root","description":"The default basic root view for DefaultRouter",'
    b'"renders":["application/json","text/html"],'
    b'"parses":["application/json","application/x-www-form-urlencoded","multipart/form-data"]}'
)
OPTIONS_INDENT_BODY = (
    b'{\n    "name": "Api Root",\n    "description": "The default basic root view for DefaultRouter",\n'
    b'    "renders": [\n        "application/json",\n        "text/html"\n    ],\n'
    b'    "parses": [\n        "application/json",\n        "application/x-www-form-urlencoded",\n'
    b'        "multipart/form-data"\n    ]\n}'
)
METHOD_NOT_ALLOWED = {
    "POST": b'{"detail":"Method \\"POST\\" not allowed.","code":"method_not_allowed"}',
    "PUT": b'{"detail":"Method \\"PUT\\" not allowed.","code":"method_not_allowed"}',
    "PATCH": b'{"detail":"Method \\"PATCH\\" not allowed.","code":"method_not_allowed"}',
    "DELETE": b'{"detail":"Method \\"DELETE\\" not allowed.","code":"method_not_allowed"}',
}
NOT_ACCEPTABLE = (
    b'{"detail":"Could not satisfy the request Accept header.","code":"not_acceptable"}'
)
NOT_FOUND = b'{"detail":"Not found.","code":"not_found"}'
INVALID_TOKEN = b'{"detail":"Invalid token.","code":"authentication_failed"}'
INACTIVE = b'{"detail":"User inactive or deleted.","code":"authentication_failed"}'
NO_CREDENTIALS = b'{"detail":"Invalid token header. No credentials provided.","code":"authentication_failed"}'
TOO_MANY_PARTS = (
    b'{"detail":"Invalid token header. Token string should not contain spaces.",'
    b'"code":"authentication_failed"}'
)
CSRF_NO_COOKIE = (
    b'{"detail":"CSRF Failed: CSRF cookie not set.","code":"permission_denied"}'
)
CSRF_NO_TOKEN = (
    b'{"detail":"CSRF Failed: CSRF token missing.","code":"permission_denied"}'
)


class ApiRootTests(TestCase):
    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(
            username="rootowner", email="root@example.com", password="pw12345!"
        )
        self.token = ApiToken.objects.create(user=self.user)

    def assertRoot(
        self,
        response: Any,  # the test client's response object
        status: int,
        body: bytes,
        vary: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.content, body)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response["Allow"], "GET, HEAD, OPTIONS")
        self.assertEqual(response["Vary"], vary)
        for name, value in (headers or {}).items():
            self.assertEqual(response[name], value)

    def test_route_name_and_path(self) -> None:
        self.assertEqual(reverse("api-root"), "/")

    def test_get_is_empty_object(self) -> None:
        self.assertRoot(self.client.get("/"), 200, OK, SESSION_VARY)

    def test_head_has_no_body(self) -> None:
        self.assertRoot(self.client.head("/"), 200, b"", SESSION_VARY)

    def test_write_methods_are_405_with_allow(self) -> None:
        responses = {
            "POST": self.client.post("/"),
            "PUT": self.client.put("/"),
            "PATCH": self.client.patch("/"),
            "DELETE": self.client.delete("/"),
        }
        for method, response in responses.items():
            with self.subTest(method=method):
                self.assertRoot(response, 405, METHOD_NOT_ALLOWED[method], SESSION_VARY)

    def test_options_returns_metadata(self) -> None:
        self.assertRoot(self.client.options("/"), 200, OPTIONS_BODY, SESSION_VARY)

    def test_xml_accept_is_406(self) -> None:
        for method in ("get", "post", "options"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    "/", HTTP_ACCEPT="application/xml"
                )
                self.assertRoot(response, 406, NOT_ACCEPTABLE, NO_SESSION_VARY)

    def test_accepted_variants_are_empty_object(self) -> None:
        cases: dict[str, dict[str, Any]] = {
            "wildcard": {"HTTP_ACCEPT": "*/*"},
            "json with indent (empty object)": {
                "HTTP_ACCEPT": "application/json; indent=4"
            },
            "xml then json": {"HTTP_ACCEPT": "application/xml, application/json;q=0.5"},
            "json preferred over html": {
                "HTTP_ACCEPT": "text/html;q=0.1, application/json"
            },
            "indent 0": {"HTTP_ACCEPT": "application/json; indent=0"},
            "indent 99": {"HTTP_ACCEPT": "application/json; indent=99"},
            "indent not a number": {"HTTP_ACCEPT": "application/json; indent=x"},
        }
        for label, extra in cases.items():
            with self.subTest(case=label):
                self.assertRoot(self.client.get("/", **extra), 200, OK, SESSION_VARY)

    def test_json_suffix_and_format_query_are_empty_object(self) -> None:
        self.assertRoot(self.client.get("/.json"), 200, OK, SESSION_VARY)
        self.assertRoot(self.client.get("/.json/"), 200, OK, SESSION_VARY)
        self.assertRoot(self.client.get("/?format=json"), 200, OK, SESSION_VARY)

    def test_post_with_json_suffix_is_405(self) -> None:
        self.assertRoot(
            self.client.post("/.json"),
            405,
            METHOD_NOT_ALLOWED["POST"],
            SESSION_VARY,
        )

    def test_unknown_format_is_404(self) -> None:
        for path in ("/.xml", "/.html", "/?format=xml", "/?format=html"):
            with self.subTest(path=path):
                self.assertRoot(self.client.get(path), 404, NOT_FOUND, NO_SESSION_VARY)

    def test_format_json_still_negotiates_accept(self) -> None:
        response = self.client.get("/?format=json", HTTP_ACCEPT="application/xml")
        self.assertRoot(response, 406, NOT_ACCEPTABLE, NO_SESSION_VARY)

    def test_empty_accept_is_406(self) -> None:
        self.assertRoot(
            self.client.get("/", HTTP_ACCEPT=""), 406, NOT_ACCEPTABLE, NO_SESSION_VARY
        )

    def test_text_html_is_answered_with_json(self) -> None:
        # Known difference: dev answered this with the browsable HTML page
        # (text/html, 9875 bytes). Accepted the same way (no 406), JSON body.
        self.assertRoot(
            self.client.get("/", HTTP_ACCEPT="text/html"), 200, OK, SESSION_VARY
        )

    def test_bearer_scheme_is_ignored(self) -> None:
        response = self.client.get("/", HTTP_AUTHORIZATION="Bearer x")
        self.assertRoot(response, 200, OK, SESSION_VARY)

    def test_bad_token_is_401_with_exact_body(self) -> None:
        response = self.client.get("/", HTTP_AUTHORIZATION="Token not-a-real-token")
        self.assertRoot(
            response,
            401,
            INVALID_TOKEN,
            NO_SESSION_VARY,
            {"WWW-Authenticate": "Token"},
        )

    def test_bad_token_is_401_on_every_method(self) -> None:
        bad: dict[str, Any] = {"HTTP_AUTHORIZATION": "Token not-a-real-token"}
        for method in ("post", "put", "options"):
            with self.subTest(method=method):
                response = getattr(self.client, method)("/", **bad)
                self.assertRoot(
                    response,
                    401,
                    INVALID_TOKEN,
                    NO_SESSION_VARY,
                    {"WWW-Authenticate": "Token"},
                )
        self.assertRoot(
            self.client.head("/", **bad),
            401,
            b"",
            NO_SESSION_VARY,
            {"WWW-Authenticate": "Token"},
        )

    def test_bad_token_on_json_suffix_is_401(self) -> None:
        response = self.client.get(
            "/.json", HTTP_AUTHORIZATION="Token not-a-real-token"
        )
        self.assertRoot(
            response, 401, INVALID_TOKEN, NO_SESSION_VARY, {"WWW-Authenticate": "Token"}
        )

    def test_token_without_key_is_401(self) -> None:
        response = self.client.get("/", HTTP_AUTHORIZATION="Token")
        self.assertRoot(
            response,
            401,
            NO_CREDENTIALS,
            NO_SESSION_VARY,
            {"WWW-Authenticate": "Token"},
        )

    def test_token_with_spaces_is_401(self) -> None:
        response = self.client.get("/", HTTP_AUTHORIZATION="Token a b")
        self.assertRoot(
            response,
            401,
            TOO_MANY_PARTS,
            NO_SESSION_VARY,
            {"WWW-Authenticate": "Token"},
        )

    def test_valid_token_is_empty_object(self) -> None:
        response = self.client.get("/", HTTP_AUTHORIZATION=f"Token {self.token.key}")
        self.assertRoot(response, 200, OK, NO_SESSION_VARY)

    def test_valid_token_head_has_no_body(self) -> None:
        response = self.client.head("/", HTTP_AUTHORIZATION=f"Token {self.token.key}")
        self.assertRoot(response, 200, b"", NO_SESSION_VARY)

    def test_valid_token_is_not_csrf_checked(self) -> None:
        response = Client(enforce_csrf_checks=True).post(
            "/", HTTP_AUTHORIZATION=f"Token {self.token.key}"
        )
        self.assertRoot(response, 405, METHOD_NOT_ALLOWED["POST"], NO_SESSION_VARY)

    def test_valid_token_options_is_metadata(self) -> None:
        response = self.client.options(
            "/", HTTP_AUTHORIZATION=f"Token {self.token.key}"
        )
        self.assertRoot(response, 200, OPTIONS_BODY, NO_SESSION_VARY)

    def test_token_keyword_is_case_insensitive(self) -> None:
        response = self.client.get("/", HTTP_AUTHORIZATION=f"token {self.token.key}")
        self.assertRoot(response, 200, OK, NO_SESSION_VARY)

    def test_inactive_user_token_is_401(self) -> None:
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        bearer: dict[str, Any] = {"HTTP_AUTHORIZATION": f"Token {self.token.key}"}
        self.assertRoot(
            self.client.get("/", **bearer),
            401,
            INACTIVE,
            NO_SESSION_VARY,
            {"WWW-Authenticate": "Token"},
        )
        self.assertRoot(
            self.client.post("/", **bearer),
            401,
            INACTIVE,
            NO_SESSION_VARY,
            {"WWW-Authenticate": "Token"},
        )

    def test_indent_applies_to_error_and_options_bodies(self) -> None:
        indent: dict[str, Any] = {"HTTP_ACCEPT": "application/json; indent=4"}
        self.assertRoot(
            self.client.get("/", HTTP_AUTHORIZATION="Token nope", **indent),
            401,
            b'{\n    "detail": "Invalid token.",\n    "code": "authentication_failed"\n}',
            NO_SESSION_VARY,
            {"WWW-Authenticate": "Token"},
        )
        self.assertRoot(
            self.client.options("/", **indent), 200, OPTIONS_INDENT_BODY, SESSION_VARY
        )

    def test_406_comes_before_token_check(self) -> None:
        response = self.client.get(
            "/",
            HTTP_ACCEPT="application/xml",
            HTTP_AUTHORIZATION="Token not-a-real-token",
        )
        self.assertRoot(response, 406, NOT_ACCEPTABLE, NO_SESSION_VARY)

    def test_session_user_gets_empty_object(self) -> None:
        client = Client()
        client.force_login(self.user)
        self.assertRoot(client.get("/"), 200, OK, SESSION_VARY)

    def test_session_post_without_csrf_is_403(self) -> None:
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertRoot(client.post("/"), 403, CSRF_NO_COOKIE, SESSION_VARY)

    def test_session_delete_without_csrf_token_is_403(self) -> None:
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get("/csrf-token/")  # sets the csrftoken cookie, no header sent
        self.assertRoot(client.delete("/"), 403, CSRF_NO_TOKEN, SESSION_VARY)

    def test_session_post_with_csrf_token_is_405(self) -> None:
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get("/csrf-token/")
        token = client.cookies["csrftoken"].value
        response = client.post("/", HTTP_X_CSRFTOKEN=token)
        self.assertRoot(response, 405, METHOD_NOT_ALLOWED["POST"], SESSION_VARY)
