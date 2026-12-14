"""Unit tests for the OpenAPI merge/conversion rules (synthetic dicts).

The collision policy is what makes the DRF -> Ninja transition safe: a
path+method, operationId or component-name clash between spectacular and
Ninja must abort generation instead of silently overwriting part of the
contract the frontend client is generated from.
"""

from typing import Any

from django.test import SimpleTestCase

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
