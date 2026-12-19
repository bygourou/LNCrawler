"""Django Ninja instance and the framework glue every Ninja operation shares.

Ninja renders the error contract of ``lncrawler_api.api_errors`` (the
handlers below) and keeps the same auth semantics
(``TokenAuthentication`` then ``SessionAuthentication``), so a
domain-by-domain migration needs no frontend-visible change.

Auth notes, measured against Ninja 1.8.0:

- ``SessionAuth`` CSRF-checks even anonymous unsafe requests (its
  ``APIKeyCookie._get_key`` runs ``check_csrf`` before looking at the user),
  which would turn DRF's 401 for an unauthenticated POST into a 403.
  ``DrfSessionAuth`` therefore replicates DRF's ``SessionAuthentication``
  exactly: no user (or inactive) -> ``None`` with no CSRF check; session user
  -> run ``CsrfViewMiddleware`` and raise ``api_errors.PermissionDenied`` with the
  ``"CSRF Failed: <reason>"`` detail DRF produces.
- DRF's token auth raises ``AuthenticationFailed`` for a present-but-invalid
  ``Token`` header instead of falling through to session auth; ``DrfTokenAuth``
  does the same so an expired token cannot silently ride on a stale cookie.
- Ninja views are ``csrf_exempt`` at the Django middleware level, like DRF's,
  so the CSRF check above is the only one, and token-authenticated unsafe
  requests need no CSRF token -- as with DRF.
- Views must read the authenticated user from ``request.auth`` (Ninja's auth
  result), not ``request.user``: with token auth, ``request.user`` stays
  anonymous (Django's AuthenticationMiddleware only knows the session).
  Read it through :func:`request_user`, which also unwraps optional auth.
- Three auth modes per operation: the protected default (API-level
  ``auth=[DrfTokenAuth(), DrfSessionAuth()]``; anonymous -> 401), public
  (``auth=None``) and viewer-aware (``auth=OptionalAuth()``: anonymous
  proceeds with ``request_user(request) is None``, a present-but-invalid
  token still 401s, session CSRF still applies on unsafe methods).
- Path parameters carry their Django converter in the route template
  (``{uuid:folder_id}``, ``{int:pk}``, ``{slug:...}``): Ninja's plain
  ``{folder_id}`` matches any segment and defers to pydantic (a 400),
  while a converter makes malformed values miss the route entirely and
  404 as JSON, exactly like DRF's ``<uuid:...>`` converters did.
"""

import json
import re
from collections.abc import Mapping
from functools import cache
from io import BytesIO
from types import UnionType
from typing import Annotated, Any, Union, cast, get_args, get_origin

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, HttpRequest, JsonResponse, QueryDict
from django.http.multipartparser import MultiPartParser, MultiPartParserError
from django.middleware.csrf import CsrfViewMiddleware
from ninja import NinjaAPI
from ninja.errors import AuthenticationError, HttpError, ValidationErrorContext
from ninja.errors import Throttled as NinjaThrottled
from ninja.errors import ValidationError as NinjaValidationError
from ninja.parser import Parser
from ninja.security import APIKeyHeader, SessionAuth
from ninja.security.base import AuthBase
from pydantic import BaseModel

from auth_app.models import ApiToken
from lncrawler_api import api_errors
from lncrawler_api.errors import DomainError

# Per-field DRF error texts that pydantic's generic messages cannot reproduce:
# LibraryFolderInputSerializer sets required/blank/null all to this text.
_FIELD_REQUIRED_MESSAGES = {"name": "Folder name is required."}

_SOURCES = {"payload", "query", "path", "header", "cookie", "form", "files", "body"}
_JSON_ERRORS = (json.JSONDecodeError, UnicodeDecodeError)


class DrfTokenAuth(APIKeyHeader):
    """DRF ``TokenAuthentication`` as a Ninja auth callback (scheme ``Token``)."""

    param_name = "Authorization"

    def authenticate(self, request: HttpRequest, key: str | None) -> Any:
        if not key:
            return None
        parts = key.split()
        if not parts or parts[0].lower() != "token":
            return None
        if len(parts) == 1:
            raise api_errors.AuthenticationFailed(
                "Invalid token header. No credentials provided."
            )
        if len(parts) > 2:
            raise api_errors.AuthenticationFailed(
                "Invalid token header. Token string should not contain spaces."
            )
        try:
            token = ApiToken.objects.select_related("user").get(key=parts[1])
        except ApiToken.DoesNotExist:
            raise api_errors.AuthenticationFailed("Invalid token.") from None
        if not token.user.is_active:
            raise api_errors.AuthenticationFailed("User inactive or deleted.")
        return token.user


class DrfSessionAuth(SessionAuth):
    """DRF ``SessionAuthentication`` (session user + CSRF), see module docstring."""

    def __init__(self) -> None:
        super().__init__(csrf=True)
        # No scheme-name setting exists: Ninja 1.8 names security schemes
        # after the auth class (``DrfSessionAuth`` here); the OpenAPI merge
        # renames them to ``cookieAuth``/``tokenAuth``.

    def __call__(self, request: HttpRequest) -> Any:
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.is_active:
            return None

        def _no_response(_request: HttpRequest) -> JsonResponse:
            return JsonResponse({})  # never called: process_view does not dispatch

        # DRF's enforce_csrf, including its CSRFCheck subclass whose
        # _reject returns the plain reason string (Django 6's default
        # _reject renders the HTML failure page instead).
        check = _DrfCsrfCheck(_no_response)
        check.process_request(request)
        reason = check.process_view(request, _no_response, (), {})
        if reason is not None:
            raise api_errors.PermissionDenied(f"CSRF Failed: {reason}")
        return user


class OptionalAuthResult:
    """Truthy wrapper Ninja accepts as an auth pass; ``user`` may be None.

    Ninja treats a falsy auth result as "try the next callback" and,
    failing all, as 401 -- so an optional-auth callback cannot simply
    return ``None`` for an anonymous request. It returns this wrapper
    instead, and views read the real user (or ``None``) through
    :func:`request_user`.
    """

    __slots__ = ("user",)

    def __init__(self, user: Any) -> None:
        self.user = user

    def __bool__(self) -> bool:
        return True


def request_user(request: HttpRequest) -> Any:
    """The authenticated user for a Ninja view, or ``None`` when anonymous.

    Unwraps :class:`OptionalAuthResult` (optional-auth operations) and
    passes protected operations' ``request.auth`` user through unchanged.
    """
    auth = getattr(request, "auth", None)
    if isinstance(auth, OptionalAuthResult):
        return auth.user
    return auth


class OptionalAuth(AuthBase):
    """Token-then-session auth that also lets anonymous requests through.

    For viewer-aware operations (``auth=OptionalAuth()``): a valid token
    or session user lands on ``request.auth`` (read it via
    :func:`request_user`); an absent/inactive one proceeds anonymously;
    a present-but-invalid token still raises ``AuthenticationFailed``
    (401), and session calls on unsafe methods still get the DRF CSRF
    check (403). Public operations use ``auth=None`` instead.

    The OpenAPI side is deliberately minimal -- one apiKey scheme named
    after the class; expanding it to tokenAuth+cookieAuth in the merged
    schema is per-domain work for the first optional-auth port.
    """

    openapi_type = "apiKey"
    openapi_in = "header"
    openapi_name = "Authorization"

    def __init__(self) -> None:
        super().__init__()
        self._token_auth = DrfTokenAuth()
        self._session_auth = DrfSessionAuth()

    def __call__(self, request: HttpRequest) -> OptionalAuthResult:
        user = self._token_auth(request)
        if user is None:
            user = self._session_auth(request)
        return OptionalAuthResult(user)


# DRF's TokenAuthentication.keyword value; DRF puts it on every 401
# so clients know the scheme that was tried.
_WWW_AUTHENTICATE = api_errors.CHALLENGE_SCHEME

_BRACKET_KEY_RE = re.compile(r"^(?P<name>[^\[\]]+)\[(?P<index>\d+)\](?P<rest>.*)$")


def _html_body_model(request: HttpRequest) -> type[BaseModel] | None:
    """The opted-in payload schema of the matched operation, if any.

    Auth schemas set ``__ninja_html_body__``: under DRF their form and
    multipart bodies parsed through HTML-input semantics (and the
    frontend uploads profile pictures that way), unlike the domains
    ported before them, which are JSON-only. Every other operation
    keeps the JSON parser, so this stays scoped to the auth domain.
    """
    resolver_match = getattr(request, "resolver_match", None)
    for operation in _operations_of(getattr(resolver_match, "func", None)):
        if request.method not in getattr(operation, "methods", []):
            continue
        for model_cls in getattr(operation, "models", None) or []:
            if getattr(model_cls, "__ninja_param_source__", None) != "body":
                continue
            fields = getattr(model_cls, "model_fields", None) or {}
            if len(fields) != 1:
                continue
            annotation = next(iter(fields.values())).annotation
            if isinstance(annotation, type) and getattr(
                annotation, "__ninja_html_body__", False
            ):
                return cast("type[BaseModel]", annotation)
    return None


def _is_list_annotation(annotation: Any) -> bool:
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return bool(args) and _is_list_annotation(args[0])
    if origin is Union or origin is UnionType:
        return any(_is_list_annotation(arg) for arg in get_args(annotation))
    return origin in (list, set, tuple) or annotation in (list, set, tuple)


@cache
def _list_field_names(model: type[BaseModel]) -> frozenset[str]:
    """Fields of ``model`` whose values are lists (repeated-key form fields).

    Derived from the annotations plus the published JSON schema, so
    ``Any``-annotated fields published as arrays (``preferred_languages``)
    count too.
    """
    names = {
        name
        for name, field in model.model_fields.items()
        if _is_list_annotation(field.annotation)
    }
    properties = model.model_json_schema().get("properties") or {}
    for name, prop in properties.items():
        if isinstance(prop, dict) and prop.get("type") == "array":
            names.add(name)
    return frozenset(names)


def _parse_html_body(
    request: HttpRequest, model: type[BaseModel] | None = None
) -> dict[str, Any]:
    """Rebuild the dict DRF's form/multipart parsers handed serializers.

    Django only populates ``request.POST``/``request.FILES`` for POST,
    so multipart bodies (profile updates are PUT/PATCH) are parsed
    directly, streamed like DRF's ``MultiPartParser``: the request
    itself is the parser's stream (its ``read`` delegates to the
    underlying stream) unless Ninja's body check already read it
    into memory, in which case the cached bytes are replayed — the
    same choice Django's own ``_load_post_and_files`` makes. File
    parts go through ``request.upload_handlers``, so large uploads
    spill to ``TemporaryFileUploadHandler`` instead of being held
    in memory twice over. Plain keys keep their last value
    (``QueryDict.get`` semantics), except the payload schema's
    list-typed fields, which keep every value; ``a.b`` keys nest
    under ``a`` (DRF's dotted HTML dicts) and ``a[0]`` keys collect
    into a list (DRF's HTML lists); uploaded files land under
    their field name.
    """
    content_type = (request.content_type or "").lower()
    if "multipart/form-data" in content_type:
        # META as-is: its CONTENT_TYPE carries the boundary, whereas
        # ``request.content_type`` is the bare media type.
        meta = request.META.copy()
        cached_body = getattr(request, "_body", None)
        stream: Any = (
            BytesIO(cached_body) if isinstance(cached_body, bytes) else request
        )
        post, files = MultiPartParser(
            meta, stream, request.upload_handlers, request.encoding
        ).parse()
    else:
        post = QueryDict(request.body)
        files = QueryDict()
    # Like DRF, stash the result where Django expects it so uploaded
    # files are closable objects the request handler cleans up.
    # (The stubs do not declare these private attributes on HttpRequest.)
    django_request: Any = request
    django_request._post = post
    django_request._files = files
    list_fields = _list_field_names(model) if model is not None else frozenset()
    data: dict[str, Any] = {}
    bracketed: dict[str, dict[int, Any]] = {}
    for key in post:
        values = post.getlist(key)
        bracket = _BRACKET_KEY_RE.match(key)
        if bracket:
            by_index = bracketed.setdefault(bracket["name"], {})
            index = int(bracket["index"])
            rest = bracket["rest"]
            if rest:
                entry = by_index.get(index)
                if not isinstance(entry, dict):
                    entry = {}
                    by_index[index] = entry
                entry[rest.lstrip(".")] = values[-1]
            else:
                by_index[index] = values[0] if len(values) == 1 else list(values)
        elif "." in key:
            prefix, rest = key.split(".", 1)
            nested = data.get(prefix)
            if not isinstance(nested, dict):
                nested = {}
                data[prefix] = nested
            nested[rest] = values[-1]
        else:
            data[key] = list(values) if key in list_fields else values[-1]
    for name, by_index in bracketed.items():
        data[name] = [by_index[index] for index in sorted(by_index)]
    for key in files:
        data[key] = files[key]
    return data


class _HtmlAwareParser(Parser):
    """JSON parser that also reads HTML form bodies for opted-in operations."""

    def parse_body(self, request: HttpRequest) -> dict[str, Any]:
        content_type = (getattr(request, "content_type", "") or "").lower()
        if (
            "multipart/form-data" in content_type
            or "application/x-www-form-urlencoded" in content_type
        ) and (model := _html_body_model(request)) is not None:
            return _parse_html_body(request, model)
        return super().parse_body(request)


def _multipart_schema_operations(api: NinjaAPI) -> dict[str, Any]:
    """Map operation id -> Schema class for ``__ninja_multipart_schema__`` views.

    A native ``File`` parameter (which streams, unlike a body Schema
    whose validation reads ``request.body`` into memory) publishes an
    inline request schema; a view opting in by carrying the marker
    attribute gets its named Schema published as the multipart body
    instead, exactly as spectacular published it. Opt-in per view
    function, like ``__ninja_html_body__`` on schemas above.
    """
    marked: dict[str, Any] = {}
    routers: Any = getattr(api, "_routers", None) or []
    for _prefix, registered in routers:
        path_operations: Any = getattr(registered, "path_operations", None) or {}
        for path_view in path_operations.values():
            for operation in getattr(path_view, "operations", []) or []:
                view_func = getattr(operation, "view_func", None)
                schema_cls = getattr(view_func, "__ninja_multipart_schema__", None)
                if schema_cls is None:
                    continue
                operation_id = getattr(operation, "operation_id", None) or (
                    api.get_openapi_operation_id(operation)
                )
                marked[str(operation_id)] = schema_cls
    return marked


def _remap_loc(
    loc: tuple[Any, ...], flattened: Mapping[Any, tuple[str, ...]]
) -> tuple[Any, ...]:
    """``loc`` with its longest flattened prefix replaced by the parameter's name."""
    for end in range(len(loc), 0, -1):
        mapped = flattened.get(loc[:end])
        if mapped is not None:
            return mapped + loc[end:]
    return loc


def _normalise_query_parameter(parameter: dict[str, Any]) -> None:
    """Publish an optional query parameter as its plain type.

    pydantic renders ``X | None`` as ``anyOf: [X, {type: null}]`` plus a title.
    An absent query value is simply not sent, so the client keeps ``X``.
    """
    schema = parameter.get("schema")
    if not isinstance(schema, dict):
        return
    any_of = schema.get("anyOf")
    if isinstance(any_of, list):
        present = [member for member in any_of if member != {"type": "null"}]
        if len(present) == 1 and isinstance(present[0], dict):
            del schema["anyOf"]
            schema.update(present[0])
    schema.pop("title", None)
    if "default" in schema and schema["default"] is None:
        del schema["default"]
    if schema.get("description") == parameter.get("description"):
        schema.pop("description", None)


def _normalise_query_parameters(schema: dict[str, Any]) -> None:
    """Apply :func:`_normalise_query_parameter` to every published query parameter."""
    for path_item in (schema.get("paths") or {}).values():
        if not isinstance(path_item, dict):
            continue
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            for parameter in operation.get("parameters") or []:
                if isinstance(parameter, dict) and parameter.get("in") == "query":
                    _normalise_query_parameter(parameter)


class _MultipartSchemaNinjaAPI(NinjaAPI):
    """``NinjaAPI`` honouring the ``__ninja_multipart_schema__`` view opt-in."""

    def get_openapi_schema(
        self,
        *,
        path_prefix: str | None = None,
        path_params: dict[str, Any] | None = None,
    ) -> Any:
        schema = super().get_openapi_schema(
            path_prefix=path_prefix, path_params=path_params
        )
        _normalise_query_parameters(schema)
        marked = _multipart_schema_operations(self)
        if not marked:
            return schema
        components: dict[str, Any] = schema.setdefault("components", {}).setdefault(
            "schemas", {}
        )
        operations: dict[str, Any] = {}
        for path_item in (schema.get("paths") or {}).values():
            if isinstance(path_item, dict):
                for operation in path_item.values():
                    if isinstance(operation, dict) and isinstance(
                        operation.get("operationId"), str
                    ):
                        operations[operation["operationId"]] = operation
        for operation_id, schema_cls in marked.items():
            definition = schema_cls.model_json_schema(
                mode="validation",
                ref_template="#/components/schemas/{model}",
            )
            for def_name, def_schema in (definition.pop("$defs", {}) or {}).items():
                components.setdefault(def_name, def_schema)
            components[schema_cls.__name__] = definition
            operation = operations.get(operation_id)
            if operation is None:
                continue
            operation["requestBody"] = {
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "$ref": f"#/components/schemas/{schema_cls.__name__}"
                        }
                    }
                },
                "required": True,
            }
        return schema

    def validation_error_from_error_contexts(
        self, error_contexts: list[ValidationErrorContext[Any]]
    ) -> NinjaValidationError:
        """Ninja's loc mapping, with two corrections for ``Query[...]`` schemas.

        Ninja maps a pydantic loc only when it matches exactly, so an error on an
        item of a list field (``("params", "tag", 1)``) keeps the schema's parameter
        name (``params.tag.1``). Mapping the longest flattened prefix gives
        ``tag.1``. Ninja also drops ``input``; it is kept for ``literal_error``,
        whose message quotes the rejected value.
        """
        errors: list[dict[str, Any]] = []
        for context in error_contexts:
            model: Any = context.model
            flattened = getattr(model, "__ninja_flatten_map_reverse__", None) or {}
            for error in context.pydantic_validation_error.errors(include_url=False):
                error_dict: dict[str, Any] = dict(error)
                error_dict["loc"] = (model.__ninja_param_source__,) + _remap_loc(
                    tuple(error["loc"]), flattened
                )
                if error_dict["type"] != "literal_error":
                    error_dict.pop("input", None)
                ctx = error_dict.get("ctx")
                if isinstance(ctx, dict) and isinstance(ctx.get("error"), Exception):
                    ctx["error"] = str(ctx["error"])
                errors.append(error_dict)
        return NinjaValidationError(errors)


def _error_response(
    body: dict[str, Any],
    status: int,
    *,
    authenticate: bool = False,
    headers: dict[str, str] | None = None,
) -> JsonResponse:
    response = JsonResponse(body, status=status)
    if authenticate:
        response.headers["WWW-Authenticate"] = _WWW_AUTHENTICATE
    for name, value in (headers or {}).items():
        response.headers[name] = value
    return response


def json_object_body(
    request: HttpRequest, *, null_is_no_data: bool = True
) -> dict[str, Any] | None:
    """The raw JSON body of an optional-body operation, which must be an object.

    Ninja cannot type a body that may be absent or be any JSON value, so such
    operations read it here. A blank body gives ``None``. Anything that is not a
    JSON object is a 400 ``non_field_errors``: ``null`` reads "No data provided"
    when ``null_is_no_data``, else the invalid-type text. Malformed JSON raises
    its decode error (the parse-error handler renders it).
    """
    raw = request.body or b""
    if not raw.strip():
        return None
    parsed = json.loads(raw)
    if isinstance(parsed, dict):
        return parsed
    if parsed is None and null_is_no_data:
        message = "No data provided"
    else:
        message = (
            f"Invalid data. Expected a dictionary, but got {type(parsed).__name__}."
        )
    raise api_errors.ValidationError({"non_field_errors": [message]}, code="invalid")


def reject_non_object_body(
    request: HttpRequest, *, null_is_no_data: bool = True
) -> None:
    """Raise the 400 of :func:`json_object_body` for a non-object body; pass otherwise.

    A malformed body passes: the guard reports the shape, not the syntax.
    """
    try:
        json_object_body(request, null_is_no_data=null_is_no_data)
    except _JSON_ERRORS:
        return


class _DrfCsrfCheck(CsrfViewMiddleware):
    """DRF's CSRFCheck: the plain reason string, not Django's failure page."""

    def _reject(self, request: HttpRequest, reason: str) -> str:
        return reason


def _drf_field_message(error: dict[str, Any], field: str) -> str:
    """Translate one pydantic error to the message DRF would have produced."""
    error_type = str(error.get("type", ""))
    ctx: dict[str, Any] = error.get("ctx") or {}
    # The per-field catalogue is keyed by the trailing field name, so a
    # nested loc ("items.0.name") finds the same text as a top-level one.
    leaf = field.rsplit(".", 1)[-1] if field else field
    if error_type == "missing":
        return _FIELD_REQUIRED_MESSAGES.get(leaf, "This field is required.")
    if error_type == "string_too_short":
        # Reached for blank-after-trim input (DRF CharField trims whitespace).
        if leaf in _FIELD_REQUIRED_MESSAGES:
            return _FIELD_REQUIRED_MESSAGES[leaf]
        return f"Ensure this field has at least {ctx.get('min_length')} characters."
    if error_type == "string_too_long":
        return f"Ensure this field has no more than {ctx.get('max_length')} characters."
    if error_type in {"string_type", "string_unicode_writer"}:
        return "Not a valid string."
    if error_type in {"int_parsing", "int_type"}:
        return "A valid integer is required."
    if error_type in {"float_parsing", "float_type"}:
        return "A valid number is required."
    if error_type in {"bool_parsing", "bool_type"}:
        return "Must be a valid boolean."
    if error_type in {
        "greater_than_equal",
        "less_than_equal",
        "greater_than",
        "less_than",
    }:
        operators = {
            "greater_than_equal": ("greater than or equal to", "ge"),
            "less_than_equal": ("less than or equal to", "le"),
            "greater_than": ("greater than", "gt"),
            "less_than": ("less than", "lt"),
        }
        words, ctx_key = operators[error_type]
        bound = ctx.get(ctx_key)
        # A float bound (Field(le=5.0)) reads "5", as the DRF min/max texts did.
        if isinstance(bound, float) and bound.is_integer():
            bound = int(bound)
        return f"Ensure this value is {words} {bound}."
    if error_type == "literal_error":
        # Ninja keeps ``input`` for this error (see validation_error_from_error_contexts).
        return f'"{error.get("input")}" is not a valid choice.'
    if error_type == "value_error":
        # Custom field validators raise with DRF-ready text (see the schemas);
        # pydantic prefixes it with "Value error, ".
        return str(error.get("msg", "Invalid input.")).removeprefix("Value error, ")
    return str(error.get("msg", "Invalid input."))


ninja_api = _MultipartSchemaNinjaAPI(
    title="LNCrawler API",
    version="1.0.0",
    # The committed schema is built by export_openapi from these routes;
    # Ninja's own docs/openapi routes must not shadow DRF paths or leak in.
    docs_url=None,
    openapi_url=None,
    urls_namespace="api",
    auth=[DrfTokenAuth(), DrfSessionAuth()],
    parser=_HtmlAwareParser(),
)


def _operations_of(func: Any) -> list[Any]:
    """The Ninja operations behind a resolved view callable.

    ``resolver_match.func`` is Ninja's per-path view wrapper (a closure
    over its PathView, itself possibly wrapped by our urls.py 405
    wrapper): unwrap ``__wrapped__`` and closure cells until an object
    carrying ``.operations`` shows up.
    """
    seen: set[int] = set()
    stack = [func] if func is not None else []
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        group = getattr(current, "__self__", None)
        if group is not None and getattr(group, "operations", None):
            return list(group.operations)
        operations = getattr(current, "operations", None)
        if operations:
            return list(operations)
        wrapped = getattr(current, "__wrapped__", None)
        if wrapped is not None:
            stack.append(wrapped)
        for cell in getattr(current, "__closure__", None) or ():
            try:
                contents = cell.cell_contents
            except ValueError:
                continue
            if getattr(contents, "operations", None):
                return list(contents.operations)
            if callable(contents):
                stack.append(contents)
    return []


def _body_shape(request: HttpRequest) -> tuple[str | None, list[str]] | None:
    """The matched operation's body parameter: ``(wrapper, required_fields)``.

    ``wrapper`` is the view function's body-parameter name when the
    payload is a Schema model (the segment Ninja puts in error locs
    before the field path), else ``None`` for a scalar body parameter
    (whose name *is* the field). ``required_fields`` are the payload
    model's required fields. Returns ``None`` when the operation cannot
    be located (synthetic requests in handler unit tests); the caller
    then falls back to a purely syntactic loc rewrite.
    """
    resolver_match = getattr(request, "resolver_match", None)
    for operation in _operations_of(getattr(resolver_match, "func", None)):
        if request.method not in getattr(operation, "methods", []):
            continue
        for model_cls in getattr(operation, "models", None) or []:
            if getattr(model_cls, "__ninja_param_source__", None) != "body":
                continue
            fields = getattr(model_cls, "model_fields", None) or {}
            if len(fields) != 1:
                return None
            param_name, field_info = next(iter(fields.items()))
            annotation = getattr(field_info, "annotation", None)
            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                required = [
                    name
                    for name, sub in annotation.model_fields.items()
                    if sub.is_required()
                ]
                return param_name, required
            return None, [param_name]
    return None


@ninja_api.exception_handler(NinjaValidationError)
def _ninja_validation_handler(
    request: HttpRequest, exc: NinjaValidationError
) -> JsonResponse:
    """Pydantic errors -> DRF's 400 contract (never Ninja's default 422)."""
    non_field: list[str] = []
    errors: dict[str, list[str]] = {}
    shape = _body_shape(request)
    for error in exc.errors:
        loc = tuple(error.get("loc") or ())
        was_body = bool(loc) and loc[0] == "body"
        if loc and isinstance(loc[0], str) and loc[0] in _SOURCES:
            loc = loc[1:]
        # Empty/missing body: Ninja reports the whole payload parameter
        # as missing (loc == ("body", <wrapper>)). DRF parsed an empty
        # body as {} and reported every required field, so expand the
        # payload model's required fields with their catalogue messages.
        if (
            was_body
            and shape is not None
            and shape[0] is not None
            and loc == (shape[0],)
            and str(error.get("type", "")) == "missing"
        ):
            for field_name in shape[1]:
                message = _drf_field_message(
                    {"type": "missing", "msg": "Field required"}, field_name
                )
                errors.setdefault(field_name, []).append(message)
            continue
        # Drop the source, then the body-parameter wrapper segment --
        # whatever the view function named its payload parameter. A
        # scalar body parameter (shape wrapper None) has no wrapper: its
        # first loc segment is the field itself.
        if (
            was_body
            and loc
            and not (shape is not None and shape[0] is None)
            and len(loc) > 1
        ):
            loc = loc[1:]
        field = ".".join(str(part) for part in loc)
        message = _drf_field_message(error, field)
        if field:
            errors.setdefault(field, []).append(message)
        else:
            non_field.append(message)
    body: dict[str, Any] = {
        "detail": next(
            iter(non_field + [m for messages in errors.values() for m in messages]),
            "Invalid input.",
        ),
        "code": "invalid",
    }
    if errors:
        body["errors"] = errors
    return _error_response(body, 400)


@ninja_api.exception_handler(api_errors.ApiError)
def _api_error_handler(request: HttpRequest, exc: api_errors.ApiError) -> JsonResponse:
    """In-house API exceptions (``lncrawler_api.api_errors``), DRF's rendering."""
    return _error_response(
        cast(dict[str, Any], exc.error_body()),
        exc.status_code,
        headers=exc.headers(),
    )


@ninja_api.exception_handler(DomainError)
def _domain_error_handler(request: HttpRequest, exc: DomainError) -> JsonResponse:
    body: dict[str, Any] = {"detail": exc.detail, "code": exc.code}
    if exc.context is not None:
        body["context"] = dict(exc.context)
    return _error_response(body, exc.status_code)


@ninja_api.exception_handler(NinjaThrottled)
def _ninja_throttled_handler(request: HttpRequest, exc: NinjaThrottled) -> JsonResponse:
    """Ninja's own throttle refusal, rendered as DRF's ``Throttled``.

    Ninja's ``throttle=`` check (which runs before body validation,
    as DRF's did) raises ``ninja.errors.Throttled``; converting it to
    DRF's exception reuses the rendering above -- same detail text
    (with the ``wait`` suffix), ``code`` and ``Retry-After`` header.
    """
    return _api_error_handler(request, api_errors.Throttled(wait=exc.wait))


@ninja_api.exception_handler(AuthenticationError)
def _authentication_error_handler(
    request: HttpRequest, exc: AuthenticationError
) -> JsonResponse:
    """No auth callback produced a user: DRF's NotAuthenticated body."""
    return _error_response(
        {
            "detail": "Authentication credentials were not provided.",
            "code": "not_authenticated",
        },
        401,
        authenticate=True,
    )


@ninja_api.exception_handler(DjangoPermissionDenied)
def _django_permission_denied_handler(
    request: HttpRequest, exc: DjangoPermissionDenied
) -> JsonResponse:
    return _error_response(
        {
            "detail": str(exc) or "You do not have permission to perform this action.",
            "code": "permission_denied",
        },
        403,
    )


@ninja_api.exception_handler(Http404)
def _http404_handler(request: HttpRequest, exc: Http404) -> JsonResponse:
    return _error_response(
        {"detail": str(exc) or "Not found.", "code": "not_found"}, 404
    )


@ninja_api.exception_handler(ValueError)
def _json_parse_error_handler(request: HttpRequest, exc: ValueError) -> JsonResponse:
    # Only JSON/Unicode decode errors reach here (see the two registrations
    # below via _JSON_ERRORS); DRF's JSONParser turns any ValueError from
    # json.load into ParseError("JSON parse error - ..."). Other ValueErrors
    # are programming errors and must stay 500s, so this handler re-raises
    # anything that is not a decode error. (Registered for ValueError itself
    # because Ninja's handler lookup walks the MRO of JSONDecodeError and
    # UnicodeDecodeError up to it.)
    if not isinstance(exc, _JSON_ERRORS):
        raise exc
    return _error_response(
        {"detail": f"JSON parse error - {exc}", "code": "parse_error"}, 400
    )


def _multipart_error_response(
    request: HttpRequest, exc: MultiPartParserError
) -> JsonResponse:
    """DRF's ``ParseError("Multipart form parse error - ...")`` rendering."""
    return _error_response(
        {"detail": f"Multipart form parse error - {exc}", "code": "parse_error"},
        400,
    )


@ninja_api.exception_handler(HttpError)
def _http_error_handler(request: HttpRequest, exc: HttpError) -> JsonResponse:
    """Any other Ninja HttpError.

    Malformed JSON arrives here: Ninja wraps the parser's decode error as
    ``HttpError(400, "Cannot parse request body")`` keeping it as
    ``__cause__``. Unwrap it to rebuild DRF's ``JSON parse error - ...``
    detail (the cause carries line/column; the message alone does not).
    Malformed multipart bodies arrive the same way, with Django's
    ``MultiPartParserError`` as the cause; DRF's parser turned that
    into ``ParseError("Multipart form parse error - ...")``.
    """
    cause = exc.__cause__
    if exc.status_code == 400 and isinstance(cause, _JSON_ERRORS):
        return _error_response(
            {"detail": f"JSON parse error - {cause}", "code": "parse_error"}, 400
        )
    if exc.status_code == 400 and isinstance(cause, MultiPartParserError):
        return _multipart_error_response(request, cause)
    return _error_response({"detail": exc.message, "code": "error"}, exc.status_code)


@ninja_api.exception_handler(MultiPartParserError)
def _multipart_parse_error_handler(
    request: HttpRequest, exc: MultiPartParserError
) -> JsonResponse:
    """Malformed multipart reaching a ``File`` parameter's FILES read.

    Same rendering as the wrapped-cause branch above.
    """
    return _multipart_error_response(request, exc)


@ninja_api.exception_handler(Exception)
def _reraise_handler(request: HttpRequest, exc: Exception) -> JsonResponse:
    """Catch-all: unknown exceptions propagate to Django (handler500).

    Ninja's default Exception handler renders a plaintext traceback when
    ``DEBUG`` is on; re-raising keeps both DEBUG modes on Django's error
    handling (and its logging), like DRF. Specific handlers above win by
    MRO order, so only unhandled exception types reach this one.
    """
    raise exc


def build_test_api(*, urls_namespace: str, title: str = "Test API") -> NinjaAPI:
    """A throwaway ``NinjaAPI`` for tests: the production class and exception handlers.

    Its routes go through the same validation mapping and error rendering as the
    real API, without publishing anything (no docs or OpenAPI route). Mount it in a
    test URLconf; ``auth`` and ``parser`` stay Ninja's defaults.
    """
    api = _MultipartSchemaNinjaAPI(
        title=title,
        version="1.0.0",
        docs_url=None,
        openapi_url=None,
        urls_namespace=urls_namespace,
    )
    for exc_class, handler in ninja_api._exception_handlers.items():
        api.add_exception_handler(exc_class, handler)
    return api
