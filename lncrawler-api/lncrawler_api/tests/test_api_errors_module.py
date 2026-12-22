"""In-house API exceptions (``lncrawler_api.api_errors``) render the pinned responses.

Each case builds our exception and renders it through ``ninja_api.on_exception``, the handler
callers hit. The status, the exact body bytes and the headers are pinned literally: they were
captured from the published exceptions these classes replaced, rendered the same way.

The byte layout (key order, ``, `` and ``: `` separators, ``\\u`` escapes) is
Ninja's JSON layout, unchanged for clients vs dev. ``CASES`` pins those exact
bytes and headers, so a renderer change fails here.

Throttled text is translated before it is formatted (Django idiom); the published
renderer formatted it first. There is no runtime difference with LANGUAGE_CODE en-us and no
LocaleMiddleware.
"""

import json
from collections.abc import Callable
from typing import Any

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase
from django.utils.translation import gettext_lazy

from api_project.ninja_api import ninja_api
from lncrawler_api import api_errors as ours

# (name, builds our exception, expected status, exact content bytes, extra headers)
Case = tuple[str, Callable[[], Exception], int, bytes, dict[str, str]]

# Nested detail: a mix of messages, per-item dicts and non-str leaves.
NESTED: Any = {
    "non_field_errors": ["Global."],
    "items": [{"name": ["x"]}, {}, {"tags": [["a", "b"]]}],
    "count": [1, None],
}

# Bytes captured by rendering the published exception with the same arguments through
# ninja_api.on_exception; the rows the former GOLDEN table pinned were captured on dev (010a2144).
CASES: list[Case] = [
    (
        "base default",
        ours.ApiError,
        500,
        b'{"detail": "A server error occurred.", "code": "error"}',
        {},
    ),
    (
        "validation default",
        ours.ValidationError,
        400,
        b'{"detail": "Invalid input.", "code": "invalid"}',
        {},
    ),
    (
        "validation str",
        lambda: ours.ValidationError("Bad input."),
        400,
        b'{"detail": "Bad input.", "code": "invalid"}',
        {},
    ),
    (
        "validation str custom code",
        lambda: ours.ValidationError("Bad.", code="weird"),
        400,
        b'{"detail": "Bad.", "code": "invalid"}',
        {},
    ),
    (
        "validation empty str",
        lambda: ours.ValidationError(""),
        400,
        b'{"detail": "", "code": "invalid"}',
        {},
    ),
    (
        "validation lazy str",
        lambda: ours.ValidationError(gettext_lazy("Lazy message.")),
        400,
        b'{"detail": "Lazy message.", "code": "invalid"}',
        {},
    ),
    (
        "validation list",
        lambda: ours.ValidationError(["first", "second"]),
        400,
        b'{"detail": "first", "code": "invalid"}',
        {},
    ),
    (
        "validation tuple",
        lambda: ours.ValidationError(("first", "second")),
        400,
        b'{"detail": "first", "code": "invalid"}',
        {},
    ),
    (
        "validation list custom code",
        lambda: ours.ValidationError(["a"], code="custom"),
        400,
        b'{"detail": "a", "code": "invalid"}',
        {},
    ),
    (
        "validation dict",
        lambda: ours.ValidationError(
            {"name": ["Required."], "email": ["Invalid.", "Too long."]}
        ),
        400,
        b'{"detail": "Required.", "code": "invalid", "errors": {"name": ["Required."], "email": ["Invalid.", "Too long."]}}',
        {},
    ),
    (
        "validation dict custom code",
        lambda: ours.ValidationError({"name": ["Required."]}, code="custom"),
        400,
        b'{"detail": "Required.", "code": "invalid", "errors": {"name": ["Required."]}}',
        {},
    ),
    (
        "validation non_field_errors only",
        lambda: ours.ValidationError({"non_field_errors": ["Only global."]}),
        400,
        b'{"detail": "Only global.", "code": "invalid"}',
        {},
    ),
    (
        "validation nested",
        lambda: ours.ValidationError(NESTED),
        400,
        b'{"detail": "Global.", "code": "invalid", "errors": {"items.0.name": ["x"], "items.2.tags.0": ["a", "b"], "count": ["1", "None"]}}',
        {},
    ),
    (
        "validation list of mixed items",
        lambda: ours.ValidationError([{"a": ["x"]}, ["y"], "z", {}]),
        400,
        b'{"detail": "z", "code": "invalid", "errors": {"0.a": ["x"], "1": ["y"]}}',
        {},
    ),
    (
        "validation empty dict",
        lambda: ours.ValidationError({}),
        400,
        b'{"detail": "Invalid input.", "code": "invalid"}',
        {},
    ),
    (
        "validation empty list",
        lambda: ours.ValidationError([]),
        400,
        b'{"detail": "Invalid input.", "code": "invalid"}',
        {},
    ),
    (
        "not found default",
        ours.NotFound,
        404,
        b'{"detail": "Not found.", "code": "not_found"}',
        {},
    ),
    (
        "not found str",
        lambda: ours.NotFound("Gone."),
        404,
        b'{"detail": "Gone.", "code": "not_found"}',
        {},
    ),
    (
        "not found str custom code",
        lambda: ours.NotFound("Gone.", code="gone"),
        404,
        b'{"detail": "Gone.", "code": "gone"}',
        {},
    ),
    (
        "not found empty code",
        lambda: ours.NotFound("Gone.", code=""),
        404,
        b'{"detail": "Gone.", "code": "not_found"}',
        {},
    ),
    (
        "not found list",
        lambda: ours.NotFound(["a", "b"]),
        404,
        b"{\"detail\": \"[ErrorDetail(string='a', code='not_found'), ErrorDetail(string='b', code='not_found')]\", \"code\": \"not_found\"}",
        {},
    ),
    (
        "not found empty list custom code",
        lambda: ours.NotFound([], code="gone"),
        404,
        b'{"detail": "[]", "code": "not_found"}',
        {},
    ),
    (
        "not found dict",
        lambda: ours.NotFound({"id": ["bad"]}),
        404,
        b'{"detail": "{\'id\': [ErrorDetail(string=\'bad\', code=\'not_found\')]}", "code": "not_found"}',
        {},
    ),
    (
        "permission denied default",
        ours.PermissionDenied,
        403,
        b'{"detail": "You do not have permission to perform this action.", "code": "permission_denied"}',
        {},
    ),
    (
        "permission denied str custom code",
        lambda: ours.PermissionDenied("Nope.", code="custom"),
        403,
        b'{"detail": "Nope.", "code": "custom"}',
        {},
    ),
    (
        "authentication failed default",
        ours.AuthenticationFailed,
        401,
        b'{"detail": "Incorrect authentication credentials.", "code": "authentication_failed"}',
        {"WWW-Authenticate": "Token"},
    ),
    (
        "authentication failed str",
        lambda: ours.AuthenticationFailed("Invalid token."),
        401,
        b'{"detail": "Invalid token.", "code": "authentication_failed"}',
        {"WWW-Authenticate": "Token"},
    ),
    (
        "authentication failed custom code",
        lambda: ours.AuthenticationFailed("Invalid token.", code="bad_token"),
        401,
        b'{"detail": "Invalid token.", "code": "bad_token"}',
        {"WWW-Authenticate": "Token"},
    ),
    (
        "throttled default",
        ours.Throttled,
        429,
        b'{"detail": "Request was throttled.", "code": "throttled"}',
        {},
    ),
    (
        "throttled detail, no wait",
        lambda: ours.Throttled(detail="rate limited"),
        429,
        b'{"detail": "rate limited", "code": "throttled"}',
        {},
    ),
    (
        "throttled wait=None",
        lambda: ours.Throttled(wait=None),
        429,
        b'{"detail": "Request was throttled.", "code": "throttled"}',
        {},
    ),
    (
        "throttled wait=0",
        lambda: ours.Throttled(wait=0),
        429,
        b'{"detail": "Request was throttled. Expected available in 0 seconds.", "code": "throttled"}',
        {},
    ),
    (
        "throttled wait=0.2",
        lambda: ours.Throttled(wait=0.2),
        429,
        b'{"detail": "Request was throttled. Expected available in 1 second.", "code": "throttled"}',
        {"Retry-After": "1"},
    ),
    (
        "throttled wait=1",
        lambda: ours.Throttled(wait=1),
        429,
        b'{"detail": "Request was throttled. Expected available in 1 second.", "code": "throttled"}',
        {"Retry-After": "1"},
    ),
    (
        "throttled wait=1.0",
        lambda: ours.Throttled(wait=1.0),
        429,
        b'{"detail": "Request was throttled. Expected available in 1 second.", "code": "throttled"}',
        {"Retry-After": "1"},
    ),
    (
        "throttled wait=2.5",
        lambda: ours.Throttled(wait=2.5),
        429,
        b'{"detail": "Request was throttled. Expected available in 3 seconds.", "code": "throttled"}',
        {"Retry-After": "3"},
    ),
    (
        "throttled wait=60",
        lambda: ours.Throttled(wait=60),
        429,
        b'{"detail": "Request was throttled. Expected available in 60 seconds.", "code": "throttled"}',
        {"Retry-After": "60"},
    ),
    (
        "throttled positional wait",
        lambda: ours.Throttled(30),
        429,
        b'{"detail": "Request was throttled. Expected available in 30 seconds.", "code": "throttled"}',
        {"Retry-After": "30"},
    ),
    (
        "throttled positional wait and detail",
        lambda: ours.Throttled(30, "Slow down."),
        429,
        b'{"detail": "Slow down. Expected available in 30 seconds.", "code": "throttled"}',
        {"Retry-After": "30"},
    ),
    (
        "throttled custom detail and wait",
        lambda: ours.Throttled(detail="Slow down.", wait=5),
        429,
        b'{"detail": "Slow down. Expected available in 5 seconds.", "code": "throttled"}',
        {"Retry-After": "5"},
    ),
    (
        "throttled custom code and wait",
        lambda: ours.Throttled(wait=3, code="custom"),
        429,
        b'{"detail": "Request was throttled. Expected available in 3 seconds.", "code": "custom"}',
        {"Retry-After": "3"},
    ),
    (
        "unsupported media type default",
        lambda: ours.UnsupportedMediaType("text/xml"),
        415,
        b'{"detail": "Unsupported media type \\"text/xml\\" in request.", "code": "unsupported_media_type"}',
        {},
    ),
    (
        "unsupported media type empty",
        lambda: ours.UnsupportedMediaType(""),
        415,
        b'{"detail": "Unsupported media type \\"\\" in request.", "code": "unsupported_media_type"}',
        {},
    ),
    (
        "unsupported media type custom detail",
        lambda: ours.UnsupportedMediaType("text/xml", detail="Nope."),
        415,
        b'{"detail": "Nope.", "code": "unsupported_media_type"}',
        {},
    ),
    (
        "validation non-ASCII str",
        lambda: ours.ValidationError("café"),
        400,
        b'{"detail": "caf\\u00e9", "code": "invalid"}',
        {},
    ),
    (
        "validation non-ASCII dict",
        lambda: ours.ValidationError({"nom": ["é"]}),
        400,
        b'{"detail": "\\u00e9", "code": "invalid", "errors": {"nom": ["\\u00e9"]}}',
        {},
    ),
    (
        "not found non-ASCII",
        lambda: ours.NotFound("Introuvable: é"),
        404,
        b'{"detail": "Introuvable: \\u00e9", "code": "not_found"}',
        {},
    ),
    (
        "throttled wait=5",
        lambda: ours.Throttled(wait=5),
        429,
        (
            b'{"detail": "Request was throttled. Expected available in 5 seconds.", '
            b'"code": "throttled"}'
        ),
        {"Retry-After": "5"},
    ),
]


JSON_HEADERS = {"Content-Type": "application/json"}


class ErrorDetailEqualityTests(SimpleTestCase):
    """``ErrorDetail`` compares and hashes like the published one, pinned literally.

    Two details are equal only when their codes match too; a plain str compares on its text alone.
    Hashing follows the text, so equal details hash alike.
    """

    def test_different_codes_are_unequal(self) -> None:
        self.assertNotEqual(
            ours.ErrorDetail("Required.", "required"),
            ours.ErrorDetail("Required.", "invalid"),
        )
        self.assertTrue(
            ours.ErrorDetail("Required.", "required")
            != ours.ErrorDetail("Required.", "invalid")
        )

    def test_equality_and_hash_are_pinned(self) -> None:
        def build(spec: object) -> Any:
            return ours.ErrorDetail(*spec) if isinstance(spec, tuple) else spec

        # (left, right, left == right, left != right)
        pairs: list[tuple[object, object, bool, bool]] = [
            (("Required.", "required"), ("Required.", "invalid"), False, True),
            (("Required.", "required"), ("Required.", "required"), True, False),
            (("Required.", "required"), ("Other.", "required"), False, True),
            (("Required.", "required"), "Required.", True, False),
            (("Required.", None), "Required.", True, False),
            ("Required.", ("Required.", "required"), True, False),
        ]
        for left, right, equal, unequal in pairs:
            with self.subTest(left=left, right=right):
                ours_left = build(left)
                ours_right = build(right)
                self.assertEqual(ours_left == ours_right, equal)
                self.assertEqual(ours_left != ours_right, unequal)
                self.assertEqual(hash(ours_left), hash(str(ours_left)))


class ApiErrorsRenderTests(SimpleTestCase):
    def _render(self, exc: Exception) -> HttpResponse:
        return ninja_api.on_exception(RequestFactory().get("/"), exc)

    def test_every_case_renders_its_pinned_response(self) -> None:
        for name, build, status, content, headers in CASES:
            with self.subTest(name):
                response = self._render(build())
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.content, content)
                self.assertEqual(dict(response.headers), {**JSON_HEADERS, **headers})

    def test_every_class_is_covered(self) -> None:
        covered = {type(build()) for _, build, _, _, _ in CASES}
        expected = {
            ours.ApiError,
            ours.ValidationError,
            ours.NotFound,
            ours.PermissionDenied,
            ours.AuthenticationFailed,
            ours.Throttled,
            ours.UnsupportedMediaType,
        }
        self.assertLessEqual(expected, covered)

    def test_validation_body_shape(self) -> None:
        response = self._render(
            ours.ValidationError({"name": ["Required."], "email": ["Invalid."]})
        )
        self.assertEqual(
            json.loads(response.content),
            {
                "detail": "Required.",
                "code": "invalid",
                "errors": {"name": ["Required."], "email": ["Invalid."]},
            },
        )

    def test_validation_code_is_always_invalid(self) -> None:
        response = self._render(ours.ValidationError("Bad.", code="weird"))
        self.assertEqual(json.loads(response.content)["code"], "invalid")

    def test_authentication_failed_challenges_with_token(self) -> None:
        response = self._render(ours.AuthenticationFailed("Invalid token."))
        self.assertEqual(response["WWW-Authenticate"], "Token")
        self.assertEqual(
            json.loads(response.content),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )

    def test_throttled_retry_after_is_ceiled_and_pluralised(self) -> None:
        cases: list[tuple[dict[str, Any], str | None, str]] = [
            (
                {"wait": 2.5},
                "3",
                "Request was throttled. Expected available in 3 seconds.",
            ),
            (
                {"wait": 1.0},
                "1",
                "Request was throttled. Expected available in 1 second.",
            ),
            (
                {"wait": 0},
                None,
                "Request was throttled. Expected available in 0 seconds.",
            ),
            ({}, None, "Request was throttled."),
        ]
        for kwargs, retry_after, detail in cases:
            with self.subTest(kwargs=kwargs):
                response = self._render(ours.Throttled(**kwargs))
                self.assertEqual(response.get("Retry-After"), retry_after)
                self.assertEqual(json.loads(response.content)["detail"], detail)

    def test_unsupported_media_type_default_text(self) -> None:
        response = self._render(ours.UnsupportedMediaType("text/xml"))
        self.assertEqual(
            json.loads(response.content),
            {
                "detail": 'Unsupported media type "text/xml" in request.',
                "code": "unsupported_media_type",
            },
        )
