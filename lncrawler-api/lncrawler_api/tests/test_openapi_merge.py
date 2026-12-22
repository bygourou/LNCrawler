"""Unit tests for the OpenAPI merge/conversion rules.

Mostly synthetic dicts, plus tests building the real Ninja schema onto
``BASE_DOCUMENT`` and pinning the result against the committed
``openapi.yaml`` (byte for byte). The collision policy keeps the contract
safe: a path+method, operationId or component-name clash between the base
document and Ninja must abort generation instead of silently overwriting part of the
contract the frontend client is generated from.
"""

import copy
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from django.test import SimpleTestCase

import lncrawler_api.routers  # noqa: F401 -- importing registers the Ninja routers on ninja_api
from api_project.ninja_api import ninja_api
from api_project.openapi_merge import (
    BASE_DOCUMENT,
    MergeCollisionError,
    build_openapi,
    convert_31_to_30,
    merge_openapi,
)
from api_project.openapi_yaml import dump_openapi


def _base(paths: dict[str, Any], schemas: dict[str, Any]) -> dict[str, Any]:
    base = copy.deepcopy(BASE_DOCUMENT)
    base["paths"] = paths
    base["components"]["schemas"] = schemas
    return base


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
        spec = _base({"/a/": {"get": _op("a_list")}}, {})
        ninja = _ninja({"/a/": {"get": _op("a_list_ninja")}}, {})
        with self.assertRaisesRegex(MergeCollisionError, "GET /a/ exists in both"):
            merge_openapi(spec, ninja)

    def test_duplicated_operation_id_aborts(self) -> None:
        spec = _base({"/a/": {"get": _op("shared_id")}}, {})
        ninja = _ninja({"/b/": {"get": _op("shared_id")}}, {})
        with self.assertRaisesRegex(MergeCollisionError, "shared_id"):
            merge_openapi(spec, ninja)

    def test_differing_component_shape_aborts(self) -> None:
        other = {
            "type": "object",
            "properties": {"name": {"type": "integer"}},
            "required": ["name"],
        }
        spec = _base({}, {"Thing": THING})
        ninja = _ninja({}, {"Thing": other})
        with self.assertRaisesRegex(MergeCollisionError, "Thing"):
            merge_openapi(spec, ninja)

    def test_identical_component_is_deduped(self) -> None:
        # required order differs (the committed file sorts it): still one component.
        ninja_thing = {
            "type": "object",
            "title": "Thing",
            "properties": {"name": {"type": "string", "title": "Name"}},
            "required": ["name"],
        }
        spec = _base({}, {"Thing": THING})
        ninja = _ninja({}, {"Thing": ninja_thing})
        _merged, report = merge_openapi(spec, ninja)
        self.assertEqual(report["components_deduped"], ["Thing"])
        self.assertEqual(report["components_added"], [])

    def test_new_component_is_added(self) -> None:
        _merged, report = merge_openapi(_base({}, {}), _ninja({}, {"Thing": THING}))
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
            _base({}, {}), _ninja({}, {"Thing": ninja_thing})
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
    """OptionalAuth expands to the committed open (anonymous) security shape."""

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
        merged, _report = merge_openapi(_base({}, {}), ninja)
        self.assertEqual(
            merged["paths"]["/chat/"]["get"]["security"],
            [{"tokenAuth": []}, {"cookieAuth": []}, {}],
        )
        self.assertEqual(
            set(merged["components"]["securitySchemes"]),
            {"tokenAuth", "cookieAuth"},
        )

    def test_optional_auth_without_base_schemes_aborts_clearly(self) -> None:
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
        base = _base({}, {})
        base["components"]["securitySchemes"] = {}
        with self.assertRaisesRegex(
            MergeCollisionError, "no such security scheme.*tokenAuth"
        ):
            merge_openapi(base, ninja)

    def test_protected_schemes_still_rename(self) -> None:
        op = _op("chat_edit_update")
        op["security"] = [{"ApiTokenAuth": []}, {"SessionCookieAuth": []}]
        merged, _report = merge_openapi(
            _base({}, {}), _ninja({"/chat/x/": {"put": op}}, {})
        )
        self.assertEqual(
            merged["paths"]["/chat/x/"]["put"]["security"],
            [{"tokenAuth": []}, {"cookieAuth": []}],
        )

    def test_query_parameter_required_false_is_dropped_committed_style(self) -> None:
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
            _base({}, {}), _ninja({"/chat/": {"get": op}}, {})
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
            _base({}, {}), _ninja({}, {"Child": ninja_thing})
        )
        child = merged["components"]["schemas"]["Child"]
        self.assertEqual(child["required"], ["name", "parent"])
        parent = child["properties"]["parent"]
        self.assertEqual(list(parent), ["allOf", "readOnly", "nullable"])

    def test_new_converter_path_sorts_before_literal_sibling(self) -> None:
        # The committed pattern order puts <uuid:...>/edit/ before the
        # literal add/ sibling; templated alphabetical order would not.
        spec = _base({"/comments/": {"get": _op("comments_list")}}, {})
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
    def test_nullable_ref_through_merge_matches_committed_shape(self) -> None:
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
            _base({}, {}), _ninja({}, {"Child": ninja_thing})
        )
        parent = merged["components"]["schemas"]["Child"]["properties"]["parent"]
        self.assertEqual(parent["allOf"], [{"$ref": "#/components/schemas/Parent"}])
        self.assertTrue(parent["nullable"])
        self.assertTrue(parent["readOnly"])


class ExportedDocumentTests(SimpleTestCase):
    """The real Ninja schema, built onto BASE_DOCUMENT, is the committed contract."""

    def test_base_document_is_not_mutated(self) -> None:
        before = copy.deepcopy(BASE_DOCUMENT)
        build_openapi(ninja_api.get_openapi_schema(path_prefix=""))
        self.assertEqual(BASE_DOCUMENT, before)

    def test_document_renders_to_the_committed_bytes(self) -> None:
        committed_path = Path(__file__).resolve().parents[2] / "openapi.yaml"
        merged, _report = build_openapi(ninja_api.get_openapi_schema(path_prefix=""))
        self.assertEqual(dump_openapi(merged), committed_path.read_bytes())

    def test_chat_security_matches_committed_yaml(self) -> None:
        committed_path = Path(__file__).resolve().parents[2] / "openapi.yaml"
        committed: dict[str, Any] = yaml.safe_load(committed_path.read_text())
        ninja_schema = ninja_api.get_openapi_schema(path_prefix="")
        # The live Ninja schema really does carry the composite scheme
        # on the chat operations before merging.
        self.assertEqual(
            ninja_schema["paths"]["/chat/"]["get"]["security"],
            [{"OptionalAuth": []}],
        )
        merged, _report = build_openapi(ninja_schema)
        # Chat security is exactly what the committed document carries:
        # Open (anonymous) shape for list/add, protected shape for edit.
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


class DumperTests(SimpleTestCase):
    """The committed YAML conventions (the renderer options the spec was generated with)."""

    def test_libyaml_dumper_is_in_use(self) -> None:
        # The pure-Python dumper folds emoji lines differently: no fallback.
        self.assertTrue(yaml.__with_libyaml__)

    def test_multiline_string_is_a_literal_block(self) -> None:
        text = dump_openapi({"description": "line 1\nline 2"}).decode()
        self.assertEqual(text, "description: |-\n  line 1\n  line 2\n")

    def test_shared_objects_are_written_out_not_aliased(self) -> None:
        shared = {"type": "string"}
        text = dump_openapi({"a": shared, "b": shared}).decode()
        self.assertEqual(text, "a:\n  type: string\nb:\n  type: string\n")

    def test_fractionless_decimal_is_an_integer(self) -> None:
        text = dump_openapi({"whole": Decimal(2), "exact": Decimal("1.5")}).decode()
        self.assertEqual(text, "whole: 2\nexact: 1.5\n")

    def test_key_order_is_kept_and_unicode_is_literal(self) -> None:
        text = dump_openapi({"z": "é", "a": 1}).decode()
        self.assertEqual(text, "z: é\na: 1\n")
