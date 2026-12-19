"""The ``Query[...]`` building blocks (``schemas/query.py``) through real Ninja dispatch.

The throwaway operations below run on the production exception handlers and on
the production validation mapping (``_MultipartSchemaNinjaAPI``), mounted through
this module's URLconf the way ``test_pagination`` does it. Error bodies are
compared whole, byte for byte, as the DRF contract renders them.
"""

from typing import Annotated, Any, Literal

from django.http import HttpRequest
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import include, path
from ninja import Query, Schema
from pydantic import Field

from api_project.ninja_api import (
    build_test_api,
    json_object_body,
    reject_non_object_body,
)
from lncrawler_api import api_errors
from lncrawler_api.pagination import PageQuery
from lncrawler_api.schemas.query import (
    BLANK_IS_DEFAULT,
    DRF_FLOAT,
    DRF_INTEGER,
    CheckedText,
    Languages,
    TrimmedText,
)


class _Probe(Schema):
    name: TrimmedText = ""
    tag: list[CheckedText] = Field(default_factory=list)
    languages: Languages = Field(default_factory=list)
    kind: Annotated[Literal["tag", "genre"] | None, BLANK_IS_DEFAULT] = None
    mode: Literal["asc", "desc"] = "asc"
    limit: Annotated[Annotated[int, Field(ge=1, le=50)], DRF_INTEGER] = 10
    min_rating: Annotated[Annotated[float, Field(ge=0, le=5)] | None, DRF_FLOAT] = None


# Production class and handlers, so the loc remap and literal_error text are the real ones.
_probe_api = build_test_api(urls_namespace="query_schemas_test", title="query schemas")


@_probe_api.get("/probe/")
def _probe(
    request: HttpRequest, params: Query[_Probe], paging: Query[PageQuery]
) -> dict[str, Any]:
    return {"params": params.model_dump(), "paging": paging.model_dump()}


@_probe_api.post("/body/")
def _body(request: HttpRequest) -> dict[str, Any]:
    return {"parsed": json_object_body(request)}


@_probe_api.post("/body-null-kept/")
def _body_null_kept(request: HttpRequest) -> dict[str, Any]:
    return {"parsed": json_object_body(request, null_is_no_data=False)}


@_probe_api.post("/body-reject/")
def _body_reject(request: HttpRequest) -> dict[str, Any]:
    reject_non_object_body(request)
    return {"ok": True}


@_probe_api.post("/body-reject-null-kept/")
def _body_reject_null_kept(request: HttpRequest) -> dict[str, Any]:
    reject_non_object_body(request, null_is_no_data=False)
    return {"ok": True}


_probe_patterns, _probe_app_name, _probe_namespace = _probe_api.urls
urlpatterns: list[Any] = [
    path(
        "",
        include((_probe_patterns, _probe_app_name), namespace=_probe_namespace),
    ),
]

_TEST_URLCONF = "lncrawler_api.tests.test_query_schemas"


def _error_body(detail: str, errors: dict[str, list[str]]) -> dict[str, Any]:
    return {"detail": detail, "code": "invalid", "errors": errors}


def _non_field_body(message: str) -> dict[str, Any]:
    """A ``non_field_errors`` guard: ``validation_error_body`` has no ``errors`` key."""
    return {"detail": message, "code": "invalid"}


@override_settings(ROOT_URLCONF=_TEST_URLCONF)
class QueryBuildingBlockTests(SimpleTestCase):
    """Each validator's text, blank handling and key naming, end to end."""

    def test_blank_values_take_the_field_defaults(self) -> None:
        response = self.client.get("/probe/?name=&kind=&limit=&min_rating=")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["params"]["name"], "")
        self.assertIsNone(body["params"]["kind"])
        self.assertEqual(body["params"]["limit"], 10)
        self.assertIsNone(body["params"]["min_rating"])
        self.assertEqual(body["paging"], {"page": None, "page_size": None})

    def test_absent_values_take_the_field_defaults(self) -> None:
        response = self.client.get("/probe/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["params"]["tag"], [])
        self.assertEqual(response.json()["params"]["languages"], [])
        self.assertEqual(response.json()["params"]["mode"], "asc")

    def test_last_value_wins_for_scalars(self) -> None:
        response = self.client.get(
            "/probe/?name=a&name=b&kind=tag&kind=genre&limit=3&limit=4"
        )
        self.assertEqual(response.status_code, 200)
        params = response.json()["params"]
        self.assertEqual(params["name"], "b")
        self.assertEqual(params["kind"], "genre")
        self.assertEqual(params["limit"], 4)

    def test_text_is_trimmed_only_where_declared(self) -> None:
        response = self.client.get("/probe/?name=%20%20x%20&tag=%20y%20")
        self.assertEqual(response.status_code, 200)
        params = response.json()["params"]
        self.assertEqual(params["name"], "x")
        self.assertEqual(params["tag"], [" y "])

    def test_list_item_error_is_keyed_by_the_item_index(self) -> None:
        response = self.client.get("/probe/?tag=ok&tag=%00")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "Null characters are not allowed.",
                {"tag.1": ["Null characters are not allowed."]},
            ),
        )

    def test_languages_item_error_is_keyed_by_the_item_index(self) -> None:
        response = self.client.get("/probe/?languages=%00")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "Null characters are not allowed.",
                {"languages.0": ["Null characters are not allowed."]},
            ),
        )

    def test_unsupported_language_is_a_field_error(self) -> None:
        response = self.client.get("/probe/?languages=xx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "Unsupported language: xx.",
                {"languages": ["Unsupported language: xx."]},
            ),
        )

    def test_literal_error_quotes_the_rejected_value(self) -> None:
        response = self.client.get("/probe/?kind=bogus")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                '"bogus" is not a valid choice.',
                {"kind": ['"bogus" is not a valid choice.']},
            ),
        )

    def test_literal_error_on_a_blank_value_quotes_the_empty_string(self) -> None:
        response = self.client.get("/probe/?mode=")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                '"" is not a valid choice.', {"mode": ['"" is not a valid choice.']}
            ),
        )

    def test_float_bound_prints_as_an_integer(self) -> None:
        response = self.client.get("/probe/?min_rating=1_0")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "Ensure this value is less than or equal to 5.",
                {"min_rating": ["Ensure this value is less than or equal to 5."]},
            ),
        )

    def test_drf_integer_text_limits(self) -> None:
        too_long = "1" * 1001
        response = self.client.get(f"/probe/?limit={too_long}")
        self.assertEqual(
            response.json(),
            _error_body(
                "String value too large.", {"limit": ["String value too large."]}
            ),
        )
        response = self.client.get("/probe/?limit=1.5")
        self.assertEqual(
            response.json(),
            _error_body(
                "A valid integer is required.",
                {"limit": ["A valid integer is required."]},
            ),
        )
        response = self.client.get("/probe/?limit=3.0")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["params"]["limit"], 3)

    def test_float_text_that_is_not_a_finite_number_is_refused(self) -> None:
        for text in ("abc", "nan", "inf"):
            with self.subTest(text=text):
                response = self.client.get(f"/probe/?min_rating={text}")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    _error_body(
                        "A valid number is required.",
                        {"min_rating": ["A valid number is required."]},
                    ),
                )

    def test_negative_float_reports_the_lower_bound(self) -> None:
        response = self.client.get("/probe/?min_rating=-1.5")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "Ensure this value is greater than or equal to 0.",
                {"min_rating": ["Ensure this value is greater than or equal to 0."]},
            ),
        )

    def test_float_text_limit_is_checked_before_parsing(self) -> None:
        # "0." + 999 zeros parses to 0.0, so only the length check can refuse it.
        response = self.client.get(f"/probe/?min_rating=0.{'0' * 999}")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "String value too large.", {"min_rating": ["String value too large."]}
            ),
        )
        response = self.client.get(f"/probe/?min_rating=0.{'0' * 998}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["params"]["min_rating"], 0.0)

    def test_blank_positive_int_is_refused(self) -> None:
        response = self.client.get("/probe/?page=")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "Must be a positive integer.", {"page": ["Must be a positive integer."]}
            ),
        )

    def test_positive_int_pair_reports_both_keys(self) -> None:
        response = self.client.get("/probe/?page=abc&page_size=0")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _error_body(
                "Must be a positive integer.",
                {
                    "page": ["Must be a positive integer."],
                    "page_size": ["Must be a positive integer."],
                },
            ),
        )

    def test_underscore_in_a_positive_int_is_refused(self) -> None:
        response = self.client.get("/probe/?page=1_0")
        self.assertEqual(
            response.json(),
            _error_body(
                "Must be a positive integer.", {"page": ["Must be a positive integer."]}
            ),
        )

    def test_optional_query_parameters_publish_plain_types(self) -> None:
        schema = _probe_api.get_openapi_schema()
        (probe_path,) = [key for key in schema["paths"] if key.endswith("/probe/")]
        parameters = {
            parameter["name"]: parameter
            for parameter in schema["paths"][probe_path]["get"]["parameters"]
        }
        self.assertEqual(
            parameters["page"]["schema"], {"type": "integer", "minimum": 1}
        )
        self.assertEqual(
            parameters["min_rating"]["schema"],
            {"type": "number", "minimum": 0, "maximum": 5},
        )
        self.assertNotIn("title", parameters["page"]["schema"])
        self.assertNotIn("anyOf", parameters["min_rating"]["schema"])


@override_settings(ROOT_URLCONF=_TEST_URLCONF)
class JsonObjectBodyTests(SimpleTestCase):
    """The shared guards for optional JSON bodies, with both null variants."""

    def _post(self, route: str, body: bytes) -> Any:
        return self.client.post(route, data=body, content_type="application/json")

    def test_blank_body_is_no_data(self) -> None:
        response = self._post("/body/", b"  ")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"parsed": None})

    def test_object_body_is_returned(self) -> None:
        response = self._post("/body/", b'{"a": 1}')
        self.assertEqual(response.json(), {"parsed": {"a": 1}})

    def test_null_is_no_data_by_default(self) -> None:
        response = self._post("/body/", b"null")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), _non_field_body("No data provided"))

    def test_null_can_be_refused_as_the_wrong_type(self) -> None:
        response = self._post("/body-null-kept/", b"null")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _non_field_body("Invalid data. Expected a dictionary, but got NoneType."),
        )

    def test_non_object_json_is_refused(self) -> None:
        response = self._post("/body/", b"[]")
        self.assertEqual(
            response.json(),
            _non_field_body("Invalid data. Expected a dictionary, but got list."),
        )

    def test_malformed_json_raises_the_parse_error(self) -> None:
        response = self._post("/body/", b"{not json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "parse_error")

    def test_reject_guard_refuses_null_and_passes_malformed(self) -> None:
        response = self._post("/body-reject/", b"null")
        self.assertEqual(response.json(), _non_field_body("No data provided"))
        response = self._post("/body-reject/", b"{not json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})

    def test_reject_guard_null_variants(self) -> None:
        response = self._post("/body-reject/", b"null")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), _non_field_body("No data provided"))
        response = self._post("/body-reject-null-kept/", b"null")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _non_field_body("Invalid data. Expected a dictionary, but got NoneType."),
        )

    def test_reject_guard_passes_blank_and_objects(self) -> None:
        self.assertEqual(self._post("/body-reject/", b"").json(), {"ok": True})
        self.assertEqual(self._post("/body-reject/", b"{}").json(), {"ok": True})

    def test_direct_call_raises_the_api_validation_error(self) -> None:
        request = RequestFactory().post(
            "/x/", data=b"null", content_type="application/json"
        )
        with self.assertRaises(api_errors.ValidationError):
            json_object_body(request, null_is_no_data=True)

    def test_direct_call_returns_none_for_a_blank_body(self) -> None:
        request = RequestFactory().post(
            "/x/", data=b"", content_type="application/json"
        )
        self.assertIsNone(json_object_body(request))
