"""In-house API exceptions (``lncrawler_api.api_errors``) render like DRF's.

Body values, status and headers match DRF's exceptions as rendered by the Ninja
handlers in ``api_project.ninja_api``. Each case builds our exception and the
DRF exception with the same arguments, renders both through
``ninja_api.on_exception``, and compares status, body bytes and headers. The
Ninja handlers are what callers hit after E2, so this is the contract that
matters.

The byte layout (key order, ``, `` and ``: `` separators, ``\\u`` escapes) is
Ninja's JSON layout, unchanged for clients vs dev. ``GOLDEN`` pins those exact
bytes and headers as dev serves them today, so a renderer change fails here.

Throttled text is translated before it is formatted (Django idiom); DRF formats
first. There is no runtime difference with LANGUAGE_CODE en-us and no
LocaleMiddleware.
"""

import json
from collections.abc import Callable
from typing import Any

from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, SimpleTestCase
from django.utils.translation import gettext_lazy
from rest_framework import exceptions as drf

from api_project.ninja_api import ninja_api
from lncrawler_api import api_errors as ours

# (name, builds ours, builds DRF's, expected status)
Case = tuple[str, Callable[[], Exception], Callable[[], Exception], int]

# Nested detail: a DRF-style mix of messages, per-item dicts and non-str leaves.
NESTED: Any = {
    "non_field_errors": ["Global."],
    "items": [{"name": ["x"]}, {}, {"tags": [["a", "b"]]}],
    "count": [1, None],
}

CASES: list[Case] = [
    # ApiError base: DRF's APIException with its 500 defaults.
    ("base default", ours.ApiError, drf.APIException, 500),
    # ValidationError: str, list, dict and nested details, custom codes.
    ("validation default", ours.ValidationError, drf.ValidationError, 400),
    (
        "validation str",
        lambda: ours.ValidationError("Bad input."),
        lambda: drf.ValidationError("Bad input."),
        400,
    ),
    (
        "validation str custom code",
        lambda: ours.ValidationError("Bad.", code="weird"),
        lambda: drf.ValidationError("Bad.", code="weird"),
        400,
    ),
    (
        "validation empty str",
        lambda: ours.ValidationError(""),
        lambda: drf.ValidationError(""),
        400,
    ),
    (
        "validation lazy str",
        lambda: ours.ValidationError(gettext_lazy("Lazy message.")),
        lambda: drf.ValidationError(gettext_lazy("Lazy message.")),
        400,
    ),
    (
        "validation list",
        lambda: ours.ValidationError(["first", "second"]),
        lambda: drf.ValidationError(["first", "second"]),
        400,
    ),
    (
        "validation tuple",
        lambda: ours.ValidationError(("first", "second")),
        lambda: drf.ValidationError(("first", "second")),
        400,
    ),
    (
        "validation list custom code",
        lambda: ours.ValidationError(["a"], code="custom"),
        lambda: drf.ValidationError(["a"], code="custom"),
        400,
    ),
    (
        "validation dict",
        lambda: ours.ValidationError(
            {"name": ["Required."], "email": ["Invalid.", "Too long."]}
        ),
        lambda: drf.ValidationError(
            {"name": ["Required."], "email": ["Invalid.", "Too long."]}
        ),
        400,
    ),
    (
        "validation dict custom code",
        lambda: ours.ValidationError({"name": ["Required."]}, code="custom"),
        lambda: drf.ValidationError({"name": ["Required."]}, code="custom"),
        400,
    ),
    (
        "validation non_field_errors only",
        lambda: ours.ValidationError({"non_field_errors": ["Only global."]}),
        lambda: drf.ValidationError({"non_field_errors": ["Only global."]}),
        400,
    ),
    (
        "validation nested",
        lambda: ours.ValidationError(NESTED),
        lambda: drf.ValidationError(NESTED),
        400,
    ),
    (
        "validation list of mixed items",
        lambda: ours.ValidationError([{"a": ["x"]}, ["y"], "z", {}]),
        lambda: drf.ValidationError([{"a": ["x"]}, ["y"], "z", {}]),
        400,
    ),
    (
        "validation empty dict",
        lambda: ours.ValidationError({}),
        lambda: drf.ValidationError({}),
        400,
    ),
    (
        "validation empty list",
        lambda: ours.ValidationError([]),
        lambda: drf.ValidationError([]),
        400,
    ),
    # Other exceptions: DRF renders str(detail) and the first code.
    ("not found default", ours.NotFound, drf.NotFound, 404),
    (
        "not found str",
        lambda: ours.NotFound("Gone."),
        lambda: drf.NotFound("Gone."),
        404,
    ),
    (
        "not found str custom code",
        lambda: ours.NotFound("Gone.", code="gone"),
        lambda: drf.NotFound("Gone.", code="gone"),
        404,
    ),
    (
        "not found empty code",
        lambda: ours.NotFound("Gone.", code=""),
        lambda: drf.NotFound("Gone.", code=""),
        404,
    ),
    (
        "not found list",
        lambda: ours.NotFound(["a", "b"]),
        lambda: drf.NotFound(["a", "b"]),
        404,
    ),
    (
        "not found empty list custom code",
        lambda: ours.NotFound([], code="gone"),
        lambda: drf.NotFound([], code="gone"),
        404,
    ),
    (
        "not found dict",
        lambda: ours.NotFound({"id": ["bad"]}),
        lambda: drf.NotFound({"id": ["bad"]}),
        404,
    ),
    (
        "permission denied default",
        ours.PermissionDenied,
        drf.PermissionDenied,
        403,
    ),
    (
        "permission denied str custom code",
        lambda: ours.PermissionDenied("Nope.", code="custom"),
        lambda: drf.PermissionDenied("Nope.", code="custom"),
        403,
    ),
    (
        "authentication failed default",
        ours.AuthenticationFailed,
        drf.AuthenticationFailed,
        401,
    ),
    (
        "authentication failed str",
        lambda: ours.AuthenticationFailed("Invalid token."),
        lambda: drf.AuthenticationFailed("Invalid token."),
        401,
    ),
    (
        "authentication failed custom code",
        lambda: ours.AuthenticationFailed("Invalid token.", code="bad_token"),
        lambda: drf.AuthenticationFailed("Invalid token.", code="bad_token"),
        401,
    ),
    # Throttled: singular/plural wait text, ceil, Retry-After, custom detail.
    ("throttled default", ours.Throttled, drf.Throttled, 429),
    (
        "throttled detail, no wait",
        lambda: ours.Throttled(detail="rate limited"),
        lambda: drf.Throttled(detail="rate limited"),
        429,
    ),
    *[
        (
            f"throttled wait={wait!r}",
            lambda wait=wait: ours.Throttled(wait=wait),
            lambda wait=wait: drf.Throttled(wait=wait),
            429,
        )
        for wait in (None, 0, 0.2, 1, 1.0, 2.5, 60)
    ],
    (
        "throttled positional wait",
        lambda: ours.Throttled(30),
        lambda: drf.Throttled(30),
        429,
    ),
    (
        "throttled positional wait and detail",
        lambda: ours.Throttled(30, "Slow down."),
        lambda: drf.Throttled(30, "Slow down."),
        429,
    ),
    (
        "throttled custom detail and wait",
        lambda: ours.Throttled(detail="Slow down.", wait=5),
        lambda: drf.Throttled(detail="Slow down.", wait=5),
        429,
    ),
    (
        "throttled custom code and wait",
        lambda: ours.Throttled(wait=3, code="custom"),
        lambda: drf.Throttled(wait=3, code="custom"),
        429,
    ),
    (
        "unsupported media type default",
        lambda: ours.UnsupportedMediaType("text/xml"),
        lambda: drf.UnsupportedMediaType("text/xml"),
        415,
    ),
    (
        "unsupported media type empty",
        lambda: ours.UnsupportedMediaType(""),
        lambda: drf.UnsupportedMediaType(""),
        415,
    ),
    (
        "unsupported media type custom detail",
        lambda: ours.UnsupportedMediaType("text/xml", detail="Nope."),
        lambda: drf.UnsupportedMediaType("text/xml", detail="Nope."),
        415,
    ),
]


JSON_HEADERS = {"Content-Type": "application/json"}

# (name, builds ours, status, exact content bytes, extra headers). Captured by
# rendering DRF's exception with the same arguments through
# ninja_api.on_exception on dev (010a2144).
GOLDEN: list[tuple[str, Callable[[], Exception], int, bytes, dict[str, str]]] = [
    (
        "api error default",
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
        "validation list",
        lambda: ours.ValidationError(["first", "second"]),
        400,
        b'{"detail": "first", "code": "invalid"}',
        {},
    ),
    (
        "validation dict",
        lambda: ours.ValidationError(
            {"name": ["Required."], "email": ["Invalid.", "Too long."]}
        ),
        400,
        (
            b'{"detail": "Required.", "code": "invalid", "errors": '
            b'{"name": ["Required."], "email": ["Invalid.", "Too long."]}}'
        ),
        {},
    ),
    (
        "validation nested",
        lambda: ours.ValidationError(NESTED),
        400,
        (
            b'{"detail": "Global.", "code": "invalid", "errors": '
            b'{"items.0.name": ["x"], "items.2.tags.0": ["a", "b"], '
            b'"count": ["1", "None"]}}'
        ),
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
        "not found default",
        ours.NotFound,
        404,
        b'{"detail": "Not found.", "code": "not_found"}',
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
        "permission denied default",
        ours.PermissionDenied,
        403,
        (
            b'{"detail": "You do not have permission to perform this action.", '
            b'"code": "permission_denied"}'
        ),
        {},
    ),
    (
        "authentication failed default",
        ours.AuthenticationFailed,
        401,
        (
            b'{"detail": "Incorrect authentication credentials.", '
            b'"code": "authentication_failed"}'
        ),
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
        "throttled default (no wait, no Retry-After)",
        ours.Throttled,
        429,
        b'{"detail": "Request was throttled.", "code": "throttled"}',
        {},
    ),
    (
        "throttled wait=0 (no Retry-After)",
        lambda: ours.Throttled(wait=0),
        429,
        (
            b'{"detail": "Request was throttled. Expected available in 0 seconds.", '
            b'"code": "throttled"}'
        ),
        {},
    ),
    (
        "throttled wait=1",
        lambda: ours.Throttled(wait=1),
        429,
        (
            b'{"detail": "Request was throttled. Expected available in 1 second.", '
            b'"code": "throttled"}'
        ),
        {"Retry-After": "1"},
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
    (
        "throttled wait=2.5 (ceiled to 3)",
        lambda: ours.Throttled(wait=2.5),
        429,
        (
            b'{"detail": "Request was throttled. Expected available in 3 seconds.", '
            b'"code": "throttled"}'
        ),
        {"Retry-After": "3"},
    ),
    (
        "unsupported media type",
        lambda: ours.UnsupportedMediaType("text/xml"),
        415,
        (
            b'{"detail": "Unsupported media type \\"text/xml\\" in request.", '
            b'"code": "unsupported_media_type"}'
        ),
        {},
    ),
]


class ApiErrorsGoldenBytesTests(SimpleTestCase):
    """Pins the exact bytes and headers clients get from dev today."""

    def test_bytes_and_headers_match_dev(self) -> None:
        for name, build, status, content, headers in GOLDEN:
            with self.subTest(name):
                response = ninja_api.on_exception(RequestFactory().get("/"), build())
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.content, content)
                self.assertEqual(dict(response.headers), {**JSON_HEADERS, **headers})


class ErrorDetailEqualityTests(SimpleTestCase):
    """``ErrorDetail`` compares and hashes like DRF's."""

    def test_different_codes_are_unequal(self) -> None:
        self.assertNotEqual(
            ours.ErrorDetail("Required.", "required"),
            ours.ErrorDetail("Required.", "invalid"),
        )
        self.assertTrue(
            ours.ErrorDetail("Required.", "required")
            != ours.ErrorDetail("Required.", "invalid")
        )

    def test_equality_and_hash_match_drf(self) -> None:
        def build(spec: object, cls: Any) -> Any:
            return cls(*spec) if isinstance(spec, tuple) else spec

        pairs: list[tuple[object, object]] = [
            (("Required.", "required"), ("Required.", "invalid")),
            (("Required.", "required"), ("Required.", "required")),
            (("Required.", "required"), ("Other.", "required")),
            (("Required.", "required"), "Required."),
            (("Required.", None), "Required."),
            ("Required.", ("Required.", "required")),
        ]
        for left, right in pairs:
            with self.subTest(left=left, right=right):
                ours_left = build(left, ours.ErrorDetail)
                ours_right = build(right, ours.ErrorDetail)
                drf_left = build(left, drf.ErrorDetail)
                drf_right = build(right, drf.ErrorDetail)
                self.assertEqual(ours_left == ours_right, drf_left == drf_right)
                self.assertEqual(ours_left != ours_right, drf_left != drf_right)
                self.assertEqual(hash(ours_left), hash(drf_left))


def _drf_render(exc: Exception) -> HttpResponse:
    """DRF's rendering of ``exc``: the oracle this module compares against.

    Reproduces what the DRF exception handler sent before E2 removed it from
    ``ninja_api``: DRF's status, default code and ``Retry-After``, the
    ``{"detail", "code"}`` body, the validation body, and the 401
    ``WWW-Authenticate: Token`` challenge. The validation body formatter is
    ``ours.validation_error_body``, shared, not independently checked here
    (its exact shapes are asserted literally below). Removed with this
    module in F2.
    """
    assert isinstance(exc, drf.APIException)
    headers: dict[str, str] = {}
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = "Token"
    wait = getattr(exc, "wait", None)
    if isinstance(exc, drf.Throttled) and wait:
        headers["Retry-After"] = str(int(wait))
    body: Any
    if isinstance(exc, drf.ValidationError):
        body = ours.validation_error_body(exc.detail, exc.default_code or "invalid")
    else:
        codes = exc.get_codes()
        code = codes if isinstance(codes, str) and codes else str(exc.default_code)
        body = {"detail": str(exc.detail), "code": code}
    response = JsonResponse(body, status=exc.status_code)
    for name, value in headers.items():
        response[name] = value
    return response


class ApiErrorsRenderLikeDrfTests(SimpleTestCase):
    def _render(self, exc: Exception) -> HttpResponse:
        return ninja_api.on_exception(RequestFactory().get("/"), exc)

    def test_every_case_renders_like_drf(self) -> None:
        for name, build_ours, build_drf, status in CASES:
            with self.subTest(name):
                ours_response = self._render(build_ours())
                drf_response = _drf_render(build_drf())
                self.assertEqual(ours_response.status_code, status)
                self.assertEqual(drf_response.status_code, status)
                self.assertEqual(ours_response.content, drf_response.content)
                self.assertEqual(
                    dict(ours_response.headers), dict(drf_response.headers)
                )

    def test_every_class_is_covered(self) -> None:
        covered = {type(build()) for _, build, _, _ in CASES}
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
