"""Build the committed OpenAPI document from the Django Ninja schema alone.

``lncrawler-api/openapi.yaml`` is OpenAPI 3.0 and Ninja emits 3.1, so the
Ninja schema is converted down before it is merged onto ``BASE_DOCUMENT``.
``BASE_DOCUMENT`` is the skeleton drf-spectacular emitted once every
operation had moved to Ninja: info, the two security schemes, no paths.

The 3.1 -> 3.0 conversion:

- ``anyOf``/``type`` unions with a ``null`` branch become ``nullable: true``
  (a lone ``$ref`` branch becomes ``allOf: [{$ref}]``, the committed shape
  for a nullable reference)
- ``enum``/``const`` containing ``null`` drop it and become ``nullable``
- ``const`` becomes a single-value ``enum``
- ``prefixItems`` collapses to ``items`` (approximation; no ported schema
  uses tuples today)

Presentation-only Ninja artefacts are normalised away: pydantic ``title``
keys, Ninja's auto-generated operation ``summary``, empty ``parameters``
lists, and response descriptions (the committed convention is ``""`` with a
body, ``"No response body"`` without).

Collisions are errors, not silent overwrites: a path+method present in both
the base and Ninja, a duplicated ``operationId`` across the merged document,
or a component whose converted Ninja shape differs from the base one all
abort the merge. Security schemes are the one exception: the base's
definitions win (they carry e.g. the ``Token``-prefix description) and
Ninja's class-named schemes are renamed to match via
``SECURITY_SCHEME_RENAMES`` -- Ninja 1.8 hardcodes the scheme name to the
auth class name and offers no setting. The composite ``OptionalAuth`` scheme
(token or session, anonymous allowed) is expanded per operation to the
AllowAny shape -- ``tokenAuth``, then ``cookieAuth``, then anonymous ``{}`` --
and contributes no scheme of its own, so no new security scheme ever appears
in the document.
"""

import copy
from typing import Any

from api_project.ninja_api import ninja_api

SECURITY_SCHEME_RENAMES = {"DrfTokenAuth": "tokenAuth", "DrfSessionAuth": "cookieAuth"}

# Ninja's OptionalAuth (api_project.ninja_api) is one composite scheme;
# The committed file lists the same AllowAny operations as three requirements.
_OPTIONAL_AUTH_SCHEME = "OptionalAuth"


# The skeleton of the committed file (drf-spectacular's output before the last
# DRF route moved to Ninja). Key order is the committed order; the merge
# deep-copies it, so this constant is never mutated.
BASE_DOCUMENT: dict[str, Any] = {
    "openapi": "3.0.3",
    # The title and version are set once, on the Ninja API.
    "info": {"title": ninja_api.title, "version": ninja_api.version},
    "paths": {},
    "components": {
        "securitySchemes": {
            "cookieAuth": {"type": "apiKey", "in": "cookie", "name": "sessionid"},
            "tokenAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "Authorization",
                "description": 'Token-based authentication with required prefix "Token"',
            },
        },
        "schemas": {},
    },
}


class MergeCollisionError(ValueError):
    """The two schemas cannot be merged without changing the contract."""


def _is_null_schema(node: Any) -> bool:
    return isinstance(node, dict) and node.get("type") == "null" and len(node) == 1


def convert_31_to_30(node: Any) -> Any:
    """Recursively rewrite the OpenAPI 3.1 constructs pydantic emits as 3.0."""
    if isinstance(node, list):
        return [convert_31_to_30(item) for item in node]
    if not isinstance(node, dict):
        return node

    converted: dict[str, Any] = {}
    for key, value in node.items():
        if key == "anyOf" and isinstance(value, list):
            branches = [convert_31_to_30(branch) for branch in value]
            nulls = [branch for branch in branches if _is_null_schema(branch)]
            rest = [branch for branch in branches if not _is_null_schema(branch)]
            if nulls and len(rest) == 1:
                branch = rest[0]
                if "$ref" in branch:
                    # The committed nullable-reference shape: the $ref moves
                    # under allOf; siblings (readOnly, description, ...)
                    # stay on the outer schema.
                    converted["allOf"] = [{"$ref": branch["$ref"]}]
                    for key, value in branch.items():
                        if key != "$ref":
                            converted[key] = value
                else:
                    converted.update(branch)
                converted["nullable"] = True
            elif nulls:
                converted["anyOf"] = rest
                converted["nullable"] = True
            else:
                converted["anyOf"] = branches
        elif key == "const":
            if value is None:
                converted["nullable"] = True
            else:
                converted.setdefault("enum", [value])
        elif key == "enum" and isinstance(value, list) and None in value:
            converted["enum"] = [item for item in value if item is not None]
            converted["nullable"] = True
        elif key == "prefixItems" and isinstance(value, list):
            converted.setdefault(
                "items", convert_31_to_30(value[0]) if len(value) == 1 else {}
            )
        elif key == "type" and isinstance(value, list):
            non_null = [t for t in value if t != "null"]
            if "null" in value and len(non_null) == 1:
                converted["type"] = non_null[0]
                converted["nullable"] = True
            else:
                converted["type"] = value
        else:
            converted[key] = convert_31_to_30(value)
    return converted


def _canonical(node: Any) -> Any:
    """Comparison form: ``required`` is a set, but the committed file sorts it
    alphabetically while pydantic keeps field order."""
    if isinstance(node, list):
        return [_canonical(item) for item in node]
    if isinstance(node, dict):
        return {
            key: (
                sorted(value)
                if key == "required" and isinstance(value, list)
                else _canonical(value)
            )
            for key, value in node.items()
        }
    return node


_SCHEMA_MARKER_KEYS = {
    "$ref",
    "additionalProperties",
    "allOf",
    "anyOf",
    "enum",
    "format",
    "items",
    "not",
    "oneOf",
    "properties",
    "required",
    "type",
}
# Keys whose values are example data, not schemas: never descended into
# (an example may legitimately contain a "title" key).
_DATA_KEYS = {"default", "enum", "example", "examples"}


def _strip_titles(node: Any) -> Any:
    """Drop pydantic ``title`` keywords from schema objects.

    Structural, not textual: a ``title`` key is dropped only when it sits
    on a dict that looks like a schema (carries a marker key such as
    ``type`` or ``$ref``). Keys of a ``properties`` mapping are field
    names -- a field literally named ``title`` survives -- and data-valued
    keys (``enum``/``default``/``example``/``examples``) are not descended
    into at all.
    """
    if isinstance(node, list):
        return [_strip_titles(item) for item in node]
    if isinstance(node, dict):
        is_schema = bool(_SCHEMA_MARKER_KEYS.intersection(node))
        stripped: dict[str, Any] = {}
        for key, value in node.items():
            if key == "title" and is_schema:
                continue
            if key in _DATA_KEYS:
                stripped[key] = copy.deepcopy(value)
            elif key == "properties" and isinstance(value, dict):
                stripped[key] = {
                    field_name: _strip_titles(field_schema)
                    for field_name, field_schema in value.items()
                }
            else:
                stripped[key] = _strip_titles(value)
        return stripped
    return node


# The committed file builds operation dicts in this order and the YAML renderer
# preserves insertion order, so rebuild Ninja operations the same way to
# keep the committed schema diff to content, not key order. The same goes
# for parameter dicts and for components only Ninja contributes (their
# key order follows pydantic's, so re-order them the committed way), and
# new components slot in alphabetically -- the committed file lists
# components sorted by name.
_PARAMETER_KEY_ORDER = ["in", "name", "schema", "description", "required"]
_SCHEMA_KEY_ORDER = [
    "type",
    "format",
    "enum",
    "nullable",
    "readOnly",
    "description",
    "minLength",
    "maxLength",
    "minimum",
    "exclusiveMinimum",
    "maximum",
    "exclusiveMaximum",
    "pattern",
    "minItems",
    "maxItems",
    "items",
    "properties",
    "required",
    "$ref",
    "default",
    "example",
]
_COMPONENT_KEY_ORDER = [
    "type",
    "description",
    "enum",
    "nullable",
    "properties",
    "required",
    "items",
    "allOf",
    "anyOf",
    "oneOf",
    "$ref",
]


def _order_property(prop: Any) -> Any:
    if not isinstance(prop, dict):
        return prop
    prop = _order_schema_dicts(prop)
    if "allOf" in prop:
        # The committed nullable-reference shape puts its wrapper first:
        # allOf, then readOnly, then nullable -- unlike scalar schemas,
        # where nullable precedes readOnly in _SCHEMA_KEY_ORDER.
        return _ordered(prop, ["allOf", "readOnly", "nullable"])
    return _ordered(prop, _SCHEMA_KEY_ORDER)


def _order_schema_dicts(node: Any) -> Any:
    """Re-order property/parameter schema dicts to the committed key order."""
    if isinstance(node, list):
        return [_order_schema_dicts(item) for item in node]
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            node = dict(node)
            node["properties"] = {
                name: _order_property(prop) for name, prop in props.items()
            }
        items = node.get("items")
        if isinstance(items, dict):
            node = dict(node)
            node["items"] = _order_property(items)
        return node
    return node


def _sort_required(node: Any) -> Any:
    """The committed file lists required fields alphabetically; pydantic in field order."""
    if isinstance(node, list):
        return [_sort_required(item) for item in node]
    if isinstance(node, dict):
        return {
            key: (
                sorted(value)
                if key == "required" and isinstance(value, list)
                else _sort_required(value)
            )
            for key, value in node.items()
        }
    return node


def _normalize_component(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return schema
    return _sort_required(_ordered(_order_schema_dicts(schema), _COMPONENT_KEY_ORDER))


def _path_sort_key(path: str) -> str:
    """The committed file enumerates paths by their Django converter pattern.

    ``<uuid:message_id>`` sorts before a literal sibling segment such
    as ``add`` (``<`` < letters), while the templated ``{message_id}``
    would sort after it -- so compare paths in converter form.
    """
    return path.replace("{", "<").replace("}", ">")


_OPERATION_KEY_ORDER = [
    "operationId",
    "description",
    "parameters",
    "tags",
    "requestBody",
    "security",
    "responses",
]
_METHOD_ORDER = ["get", "post", "put", "patch", "delete", "head", "options", "trace"]


def _ordered(mapping: dict[str, Any], preferred: list[str]) -> dict[str, Any]:
    rest = {k: v for k, v in mapping.items() if k not in preferred}
    return {k: mapping[k] for k in preferred if k in mapping} | rest


def _normalize_operation(operation: dict[str, Any]) -> dict[str, Any]:
    operation = copy.deepcopy(operation)
    operation.pop("summary", None)
    if operation.get("parameters") == []:
        operation.pop("parameters")
    responses = operation.get("responses") or {}
    # Ninja keys responses by int; the committed file by string ("200").
    if any(not isinstance(status, str) for status in responses):
        responses = {str(status): response for status, response in responses.items()}
        operation["responses"] = responses
    parameters = operation.get("parameters")
    if isinstance(parameters, list):
        normalized_parameters = []
        for parameter in parameters:
            if isinstance(parameter, dict):
                # The committed file omits required=False (its query parameters
                # are all optional); Ninja spells it out. Drop it so the
                # merged document keeps the committed shape byte-for-byte.
                parameter = {
                    key: value
                    for key, value in parameter.items()
                    if not (key == "required" and value is False)
                }
                parameter = _ordered(parameter, _PARAMETER_KEY_ORDER)
                schema = parameter.get("schema")
                if isinstance(schema, dict):
                    parameter["schema"] = _ordered(schema, _SCHEMA_KEY_ORDER)
            normalized_parameters.append(parameter)
        operation["parameters"] = normalized_parameters
    for status, response in responses.items():
        if isinstance(response, dict):
            if "content" in response:
                response["description"] = ""
            elif str(status) == "204":
                response["description"] = "No response body"
            ordered_response = _ordered(
                response, ["content", "description", "headers", "links"]
            )
            responses[status] = ordered_response
            content = ordered_response.get("content") or {}
            for media_type in content.values():
                schema = (
                    media_type.get("schema") if isinstance(media_type, dict) else None
                )
                if (
                    isinstance(schema, dict)
                    and "items" in schema
                    and "$ref" not in schema
                ):
                    media_type["schema"] = _ordered(schema, ["type", "items"])
    security = operation.get("security")
    if isinstance(security, list):
        normalized_security: list[dict[str, Any]] = []
        for requirement in security:
            if not isinstance(requirement, dict):
                continue
            for name, scopes in requirement.items():
                if name == _OPTIONAL_AUTH_SCHEME:
                    # The committed AllowAny shape, in its order.
                    normalized_security.append({"tokenAuth": []})
                    normalized_security.append({"cookieAuth": []})
                    normalized_security.append({})
                else:
                    scheme_name: str = SECURITY_SCHEME_RENAMES.get(str(name), str(name))
                    normalized_security.append({scheme_name: scopes})
        operation["security"] = normalized_security
    request_body = operation.get("requestBody")
    if isinstance(request_body, dict):
        operation["requestBody"] = _ordered(
            request_body, ["content", "required", "description"]
        )
    return _ordered(operation, _OPERATION_KEY_ORDER)


def merge_openapi(
    base: dict[str, Any], ninja: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Merge ``ninja`` (3.1) into ``base`` (3.0); return (merged, report)."""
    ninja = _strip_titles(convert_31_to_30(copy.deepcopy(ninja)))
    merged = copy.deepcopy(base)
    merged_paths = merged.setdefault("paths", {})
    report: dict[str, list[str]] = {
        "operations": [],
        "components_added": [],
        "components_deduped": [],
        "security_schemes_kept_base": [],
    }

    operation_ids = {
        operation["operationId"]
        for path_item in merged_paths.values()
        if isinstance(path_item, dict)
        for operation in path_item.values()
        if isinstance(operation, dict) and "operationId" in operation
    }
    ninja_paths: dict[str, Any] = ninja.get("paths") or {}
    # OptionalAuth expands to tokenAuth+cookieAuth+anonymous per
    # operation; that expansion dangles if the base document has
    # no such schemes, so fail here with the actual problem named.
    ninja_schemes: dict[str, Any] = (ninja.get("components") or {}).get(
        "securitySchemes"
    ) or {}
    uses_optional_auth = _OPTIONAL_AUTH_SCHEME in ninja_schemes or any(
        isinstance(requirement, dict) and _OPTIONAL_AUTH_SCHEME in requirement
        for path_item in ninja_paths.values()
        if isinstance(path_item, dict)
        for operation in path_item.values()
        if isinstance(operation, dict)
        for requirement in operation.get("security") or []
    )
    if uses_optional_auth:
        base_schemes: dict[str, Any] = (merged.get("components") or {}).get(
            "securitySchemes"
        ) or {}
        missing_schemes = sorted({"tokenAuth", "cookieAuth"} - set(base_schemes))
        if missing_schemes:
            raise MergeCollisionError(
                "OptionalAuth expands to tokenAuth + cookieAuth + {} per "
                f"operation, but the base document defines no such "
                f"security scheme(s): {', '.join(missing_schemes)}"
            )
    preexisting_paths = list(merged_paths)
    touched_paths = [path for path in ninja_paths if path in merged_paths]
    for path, path_item in ninja_paths.items():
        for method, operation in path_item.items():
            target = merged_paths.setdefault(path, {})
            if method in target:
                raise MergeCollisionError(
                    f"{method.upper()} {path} exists in both schemas"
                )
            operation_id = operation.get("operationId")
            if operation_id in operation_ids:
                raise MergeCollisionError(
                    f"operationId {operation_id!r} would be duplicated by "
                    f"{method.upper()} {path}"
                )
            operation_ids.add(operation_id)
            target[method] = _normalize_operation(operation)
            report["operations"].append(f"{method.upper()} {path} ({operation_id})")
    # Entries already in the base keep their places; a Ninja-only path goes
    # in at its slot under the committed converter-pattern order (see
    # _path_sort_key). Touched path items get the conventional method order.
    new_paths = sorted(
        (path for path in ninja_paths if path not in preexisting_paths),
        key=_path_sort_key,
    )
    rebuilt: dict[str, Any] = {}
    for existing_path in preexisting_paths:
        while new_paths and _path_sort_key(new_paths[0]) < _path_sort_key(
            existing_path
        ):
            new_path = new_paths.pop(0)
            rebuilt[new_path] = _ordered(merged_paths[new_path], _METHOD_ORDER)
        path_item = merged_paths[existing_path]
        if existing_path in touched_paths:
            path_item = _ordered(path_item, _METHOD_ORDER)
        rebuilt[existing_path] = path_item
    for new_path in new_paths:
        rebuilt[new_path] = _ordered(merged_paths[new_path], _METHOD_ORDER)
    merged["paths"] = rebuilt

    components = merged.setdefault("components", {})
    merged_schemas = components.setdefault("schemas", {})
    conflicts: list[str] = []
    ninja_schemas = (ninja.get("components") or {}).get("schemas") or {}
    for name, schema in ninja_schemas.items():
        if name not in merged_schemas:
            merged_schemas[name] = _normalize_component(schema)
            report["components_added"].append(name)
        elif _canonical(merged_schemas[name]) == _canonical(schema):
            report["components_deduped"].append(name)
        else:
            conflicts.append(name)
    # The committed file lists components sorted by name; keep that order.
    components["schemas"] = {
        name: merged_schemas[name] for name in sorted(merged_schemas)
    }
    if conflicts:
        raise MergeCollisionError(
            "Component shape collision(s): "
            + ", ".join(sorted(conflicts))
            + " -- the Ninja schema must match the existing one exactly, "
            "or be renamed (which would change the generated client)."
        )

    merged_schemes = components.setdefault("securitySchemes", {})
    ninja_schemes = (ninja.get("components") or {}).get("securitySchemes") or {}
    for raw_name, scheme in ninja_schemes.items():
        if raw_name == _OPTIONAL_AUTH_SCHEME:
            # Composite of tokenAuth + cookieAuth + anonymous (expanded
            # per operation above); never a scheme of its own.
            continue
        name = SECURITY_SCHEME_RENAMES.get(raw_name, raw_name)
        if name not in merged_schemes:
            merged_schemes[name] = scheme
        elif merged_schemes[name] != scheme:
            report["security_schemes_kept_base"].append(name)
    return merged, report


def build_openapi(ninja: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """The committed document: ``BASE_DOCUMENT`` merged with the Ninja schema."""
    return merge_openapi(BASE_DOCUMENT, ninja)
