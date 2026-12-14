"""Unit tests for the OpenAPI merge/conversion rules.

Mostly synthetic dicts, plus one test merging the real Ninja schema
and pinning chat's security against the committed ``openapi.yaml``.
The collision policy is what makes the DRF -> Ninja transition safe: a
path+method, operationId or component-name clash between spectacular and
Ninja must abort generation instead of silently overwriting part of the
contract the frontend client is generated from.
"""

import copy
from pathlib import Path
from typing import Any

import yaml
from django.test import SimpleTestCase

import lncrawler_api.routers  # noqa: F401 -- importing registers the Ninja routers on ninja_api
from api_project.ninja_api import ninja_api
from api_project.openapi_merge import (
    MergeCollisionError,
    convert_31_to_30,
    merge_openapi,
)


def _spec(paths: dict[str, Any], schemas: dict[str, Any]) -> dict[str, Any]:
    return {
        "openapi": "3.0.3",
        "paths": paths,
        "components": {"schemas": schemas, "securitySchemes": {}},
    }


def _ninja(paths: dict[str, Any], schemas: dict[str, Any]) -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "paths": paths,
        "components": {"schemas": schemas, "securitySchemes": {}},
    }


def _op(operation_id: str) -> dict[str, Any]:
    return {"operationId": operation_id, "responses": {"200": {"description": ""}}}


THING = {
    "type": "object",
    "properties": {"name": {"type": "string"}},
    "required": ["name"],
}


class MergeCollisionTests(SimpleTestCase):
    def test_path_and_method_in_both_schemas_aborts(self) -> None:
        spec = _spec({"/a/": {"get": _op("a_list")}}, {})
        ninja = _ninja({"/a/": {"get": _op("a_list_ninja")}}, {})
        with self.assertRaisesRegex(MergeCollisionError, "GET /a/ exists in both"):
            merge_openapi(spec, ninja)

    def test_duplicated_operation_id_aborts(self) -> None:
        spec = _spec({"/a/": {"get": _op("shared_id")}}, {})
        ninja = _ninja({"/b/": {"get": _op("shared_id")}}, {})
        with self.assertRaisesRegex(MergeCollisionError, "shared_id"):
            merge_openapi(spec, ninja)

    def test_differing_component_shape_aborts(self) -> None:
        other = {
            "type": "object",
            "properties": {"name": {"type": "integer"}},
            "required": ["name"],
        }
        spec = _spec({}, {"Thing": THING})
        ninja = _ninja({}, {"Thing": other})
        with self.assertRaisesRegex(MergeCollisionError, "Thing"):
            merge_openapi(spec, ninja)

    def test_identical_component_is_deduped(self) -> None:
        # required order differs (spectacular sorts it): still one component.
        ninja_thing = {
            "type": "object",
            "title": "Thing",
            "properties": {"name": {"type": "string", "title": "Name"}},
            "required": ["name"],
        }
        spec = _spec({}, {"Thing": THING})
        ninja = _ninja({}, {"Thing": ninja_thing})
        _merged, report = merge_openapi(spec, ninja)
        self.assertEqual(report["components_deduped"], ["Thing"])
        self.assertEqual(report["components_added"], [])

    def test_new_component_is_added(self) -> None:
        _merged, report = merge_openapi(_spec({}, {}), _ninja({}, {"Thing": THING}))
        self.assertEqual(report["components_added"], ["Thing"])


class TitleStrippingTests(SimpleTestCase):
    def test_property_named_title_survives_and_titles_are_stripped(self) -> None:
        ninja_thing = {
            "type": "object",
            "title": "Thing",
            "properties": {
                # A field literally named "title": the key must survive,
                # its schema's own title keyword must not.
                "title": {
                    "type": "string",
                    "title": "Title",
                    "example": {"title": "an example, not a schema"},
                },
                "name": {"type": "string", "title": "Name"},
            },
            "required": ["name", "title"],
        }
        merged, _report = merge_openapi(
            _spec({}, {}), _ninja({}, {"Thing": ninja_thing})
        )
        thing = merged["components"]["schemas"]["Thing"]
        self.assertNotIn("title", thing)
        self.assertEqual(set(thing["properties"]), {"title", "name"})
        self.assertEqual(thing["properties"]["title"]["type"], "string")
        self.assertNotIn("title", thing["properties"]["title"])
        # Data-valued keys are not descended into.
        self.assertEqual(
            thing["properties"]["title"]["example"],
            {"title": "an example, not a schema"},
        )
        self.assertNotIn("title", thing["properties"]["name"])


class Convert31To30Tests(SimpleTestCase):
    def test_nullable_ref_becomes_allof_plus_nullable(self) -> None:
        converted = convert_31_to_30(
            {
                "readOnly": True,
                "anyOf": [
                    {"$ref": "#/components/schemas/Parent"},
                    {"type": "null"},
                ],
            }
        )
        self.assertEqual(
            converted,
            {
                "readOnly": True,
                "allOf": [{"$ref": "#/components/schemas/Parent"}],
                "nullable": True,
            },
        )

    def test_nullable_enum_drops_null(self) -> None:
        self.assertEqual(
            convert_31_to_30({"enum": ["a", "b", None]}),
            {"enum": ["a", "b"], "nullable": True},
        )

    def test_const_null_becomes_nullable_without_enum(self) -> None:
        converted = convert_31_to_30({"const": None})
        self.assertEqual(converted, {"nullable": True})
        self.assertNotIn("enum", converted)

    def test_const_value_becomes_single_enum(self) -> None:
        self.assertEqual(convert_31_to_30({"const": "x"}), {"enum": ["x"]})

    def test_type_union_with_null(self) -> None:
        self.assertEqual(
            convert_31_to_30({"type": ["string", "null"]}),
            {"type": "string", "nullable": True},
        )


class OptionalAuthSecurityTests(SimpleTestCase):
    """OptionalAuth expands to spectacular's AllowAny security shape."""

    def _spec_with_schemes(self) -> dict[str, Any]:
        spec = _spec({}, {})
        spec["components"]["securitySchemes"] = {
            "tokenAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "Authorization",
                "description": 'Token-based authentication with required prefix "Token"',
            },
            "cookieAuth": {"type": "apiKey", "in": "cookie", "name": "sessionid"},
        }
        return spec

    def test_optional_auth_expands_and_adds_no_scheme(self) -> None:
        op = _op("chat_retrieve")
        op["security"] = [{"OptionalAuth": []}]
        ninja = _ninja(
            {"/chat/": {"get": op}},
            {},
        )
        ninja["components"]["securitySchemes"] = {
            "OptionalAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "Authorization",
            }
        }
        merged, _report = merge_openapi(self._spec_with_schemes(), ninja)
        self.assertEqual(
            merged["paths"]["/chat/"]["get"]["security"],
            [{"tokenAuth": []}, {"cookieAuth": []}, {}],
        )
        self.assertEqual(
            set(merged["components"]["securitySchemes"]),
            {"tokenAuth", "cookieAuth"},
        )

    def test_optional_auth_without_spectacular_schemes_aborts_clearly(self) -> None:
        op = _op("chat_retrieve")
        op["security"] = [{"OptionalAuth": []}]
        ninja = _ninja({"/chat/": {"get": op}}, {})
        ninja["components"]["securitySchemes"] = {
            "OptionalAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "Authorization",
            }
        }
        with self.assertRaisesRegex(
            MergeCollisionError, "no such security scheme.*tokenAuth"
        ):
            merge_openapi(_spec({}, {}), ninja)

    def test_protected_schemes_still_rename(self) -> None:
        op = _op("chat_edit_update")
        op["security"] = [{"DrfTokenAuth": []}, {"DrfSessionAuth": []}]
        merged, _report = merge_openapi(
            self._spec_with_schemes(), _ninja({"/chat/x/": {"put": op}}, {})
        )
        self.assertEqual(
            merged["paths"]["/chat/x/"]["put"]["security"],
            [{"tokenAuth": []}, {"cookieAuth": []}],
        )

    def test_query_parameter_required_false_is_dropped_spectacular_style(self) -> None:
        op = _op("chat_retrieve")
        op["parameters"] = [
            {
                "in": "query",
                "name": "page",
                "description": "1-based page number.",
                "schema": {"type": "integer"},
                "required": False,
            },
            {
                "in": "path",
                "name": "message_id",
                "schema": {"type": "string", "format": "uuid"},
                "required": True,
            },
        ]
        merged, _report = merge_openapi(
            self._spec_with_schemes(), _ninja({"/chat/": {"get": op}}, {})
        )
        parameters = merged["paths"]["/chat/"]["get"]["parameters"]
        self.assertEqual(
            parameters[0],
            {
                "in": "query",
                "name": "page",
                "schema": {"type": "integer"},
                "description": "1-based page number.",
            },
        )
        self.assertEqual(list(parameters[0]), ["in", "name", "schema", "description"])
        self.assertEqual(parameters[1]["required"], True)


class ComponentNormalizationTests(SimpleTestCase):
    def test_required_sorted_and_allof_property_order(self) -> None:
        ninja_thing = {
            "type": "object",
            "properties": {
                "parent": {
                    "readOnly": True,
                    "anyOf": [
                        {"$ref": "#/components/schemas/Parent"},
                        {"type": "null"},
                    ],
                }
            },
            "required": ["parent", "name"],
        }
        merged, _report = merge_openapi(
            _spec({}, {}), _ninja({}, {"Child": ninja_thing})
        )
        child = merged["components"]["schemas"]["Child"]
        self.assertEqual(child["required"], ["name", "parent"])
        parent = child["properties"]["parent"]
        self.assertEqual(list(parent), ["allOf", "readOnly", "nullable"])

    def test_new_converter_path_sorts_before_literal_sibling(self) -> None:
        # Spectacular's pattern order puts <uuid:...>/edit/ before the
        # literal add/ sibling; templated alphabetical order would not.
        spec = _spec({"/comments/": {"get": _op("comments_list")}}, {})
        ninja = _ninja(
            {
                "/chat/add/": {"post": _op("chat_add_create")},
                "/chat/{message_id}/edit/": {"put": _op("chat_edit_update")},
                "/chat/": {"get": _op("chat_retrieve")},
            },
            {},
        )
        merged, _report = merge_openapi(spec, ninja)
        self.assertEqual(
            list(merged["paths"]),
            ["/chat/", "/chat/{message_id}/edit/", "/chat/add/", "/comments/"],
        )


class NullableRefMergeTests(SimpleTestCase):
    def test_nullable_ref_through_merge_matches_spectacular_shape(self) -> None:
        ninja_thing = {
            "type": "object",
            "properties": {
                "parent": {
                    "readOnly": True,
                    "anyOf": [
                        {"$ref": "#/components/schemas/Parent"},
                        {"type": "null"},
                    ],
                }
            },
        }
        merged, _report = merge_openapi(
            _spec({}, {}), _ninja({}, {"Child": ninja_thing})
        )
        parent = merged["components"]["schemas"]["Child"]["properties"]["parent"]
        self.assertEqual(parent["allOf"], [{"$ref": "#/components/schemas/Parent"}])
        self.assertTrue(parent["nullable"])
        self.assertTrue(parent["readOnly"])


class RealNinjaSchemaMergeTests(SimpleTestCase):
    """The real Ninja schema merges to the committed contract (chat)."""

    def test_real_ninja_schema_chat_security_matches_committed_yaml(self) -> None:
        committed_path = Path(__file__).resolve().parents[2] / "openapi.yaml"
        committed: dict[str, Any] = yaml.safe_load(committed_path.read_text())
        ninja_schema = ninja_api.get_openapi_schema(path_prefix="")
        # Simulate the spectacular half as it stands after the ports so far:
        # every operation Ninja serves removed, everything else (including
        # tokenAuth/cookieAuth) as committed.
        spectacular = copy.deepcopy(committed)
        for path, operations in ninja_schema["paths"].items():
            committed_ops = spectacular["paths"].get(path, {})
            for method in operations:
                committed_ops.pop(method, None)
            if path in spectacular["paths"] and not set(committed_ops) - {"parameters"}:
                del spectacular["paths"][path]
        # The live Ninja schema really does carry the composite scheme
        # on the chat operations before merging.
        self.assertEqual(
            ninja_schema["paths"]["/chat/"]["get"]["security"],
            [{"OptionalAuth": []}],
        )
        merged, _report = merge_openapi(spectacular, ninja_schema)
        # Chat security is exactly what the committed document carries:
        # AllowAny shape for list/add, protected shape for edit.
        allow_any: list[dict[str, Any]] = [{"tokenAuth": []}, {"cookieAuth": []}, {}]
        protected: list[dict[str, Any]] = [{"tokenAuth": []}, {"cookieAuth": []}]
        self.assertEqual(merged["paths"]["/chat/"]["get"]["security"], allow_any)
        self.assertEqual(merged["paths"]["/chat/add/"]["post"]["security"], allow_any)
        self.assertEqual(
            merged["paths"]["/chat/{message_id}/edit/"]["put"]["security"],
            protected,
        )
        for path, method in (
            ("/chat/", "get"),
            ("/chat/add/", "post"),
            ("/chat/{message_id}/edit/", "put"),
        ):
            self.assertEqual(
                merged["paths"][path][method]["security"],
                committed["paths"][path][method]["security"],
            )
        self.assertNotIn("OptionalAuth", merged["components"]["securitySchemes"])
        self.assertEqual(set(merged["paths"]), set(committed["paths"]))
        self.assertEqual(
            set(merged["components"]["schemas"]),
            set(committed["components"]["schemas"]),
        )
