"""The one pagination for every paginated list.

Envelope: ``{count, next, previous, total_pages, results}`` plus any
view-declared extra keys. ``page``/``page_size`` are validated strictly:
invalid values are a 400 (field errors), a page past the end a 404, and
page 1 of an empty list a 200 with ``total_pages == 1``.
"""

import copy
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from django.core.paginator import InvalidPage, Paginator
from django.core.paginator import Page as DjangoPage
from django.db.models import QuerySet
from django.http import HttpRequest
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter
from ninja import Schema
from pydantic import Field, create_model
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.pagination import (
    PageNumberPagination as _DRFPageNumberPagination,
)
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.serializers import (
    BaseSerializer,
    IntegerField,
    JSONField,
    ListField,
    Serializer,
    URLField,
)

__all__ = [
    "PAGE_PARAMETERS",
    "Page",
    "PageData",
    "PageNumberPagination",
    "page_of",
    "page_schema",
    "page_serializer",
    "page_size_of",
    "paginate",
    "paginate_items",
]

# Query parameters of every paginated endpoint, for @extend_schema(parameters=...).
PAGE_PARAMETERS = [
    OpenApiParameter("page", OpenApiTypes.INT, description="1-based page number."),
    OpenApiParameter(
        "page_size", OpenApiTypes.INT, description="Items per page (endpoint max)."
    ),
]


def _parse_positive_int(raw: str, field_name: str) -> int:
    """Parse a query value as a strictly positive int, or raise a field error."""
    try:
        value = int(raw)
    except TypeError, ValueError:
        value = 0
    # int() alone would accept "1_0" and surrounding whitespace tricks stay
    # harmless, but underscores are not a plain decimal representation.
    if value < 1 or "_" in raw:
        raise ValidationError({field_name: ["Must be a positive integer."]})
    return value


def _query_params(request: HttpRequest | Request) -> Mapping[str, Any]:
    params = getattr(request, "query_params", None)
    if params is None:
        params = getattr(request, "GET", {})
    return cast("Mapping[str, Any]", params)


def _page_size_from(
    request: HttpRequest | Request,
    param: str | None,
    default: int,
    max_page_size: int | None,
) -> int:
    if param is None:
        return default
    raw = _query_params(request).get(param)
    if raw is None:
        return default
    value = _parse_positive_int(str(raw), param)
    if max_page_size is not None and value > max_page_size:
        raise ValidationError({param: [f"Must be at most {max_page_size}."]})
    return value


def _page_number_from(
    request: HttpRequest | Request, param: str, page_override: int | None
) -> int:
    if page_override is not None:
        if page_override < 1:
            raise ValidationError({param: ["Must be at least 1."]})
        return page_override
    raw = _query_params(request).get(param)
    if raw is None:
        return 1
    return _parse_positive_int(str(raw), param)


def page_size_of(
    request: HttpRequest | Request, default: int = 20, max_page_size: int | None = 100
) -> int:
    """The effective ``page_size`` for ``request``, validated like the paginator.

    Views that need the size before paginating (the chapters ``around``
    arithmetic) read it here instead of parsing query params by hand; an
    invalid or over-max value raises the same 400 the paginator would.
    """
    return _page_size_from(request, "page_size", default, max_page_size)


def page_of(request: HttpRequest | Request) -> int | None:
    """The ``page`` the client asked for, or ``None`` when it sent none.

    Validates exactly like the paginator (400 on a bad value), for views
    that must tell an absent page from page 1.
    """
    raw = _query_params(request).get("page")
    if raw is None:
        return None
    return _parse_positive_int(str(raw), "page")


def _replace_query_param(url: str, param: str, value: Any) -> str:
    """DRF ``replace_query_param``: set one param, others sorted by key."""
    scheme, netloc, path, query, fragment = urlsplit(url)
    query_dict = parse_qs(query, keep_blank_values=True)
    query_dict[param] = [str(value)]
    return urlunsplit(
        (
            scheme,
            netloc,
            path,
            urlencode(sorted(query_dict.items()), doseq=True),
            fragment,
        )
    )


def _remove_query_param(url: str, param: str) -> str:
    """DRF ``remove_query_param``: drop one param, others sorted by key."""
    scheme, netloc, path, query, fragment = urlsplit(url)
    query_dict = parse_qs(query, keep_blank_values=True)
    query_dict.pop(param, None)
    return urlunsplit(
        (
            scheme,
            netloc,
            path,
            urlencode(sorted(query_dict.items()), doseq=True),
            fragment,
        )
    )


def _next_link(
    request: HttpRequest | Request, page: DjangoPage[Any], param: str = "page"
) -> str | None:
    if not page.has_next():
        return None
    url = request.build_absolute_uri()
    return _replace_query_param(url, param, page.next_page_number())


def _previous_link(
    request: HttpRequest | Request, page: DjangoPage[Any], param: str = "page"
) -> str | None:
    if not page.has_previous():
        return None
    url = request.build_absolute_uri()
    page_number = page.previous_page_number()
    if page_number == 1:
        return _remove_query_param(url, param)
    return _replace_query_param(url, param, page_number)


def _slice_page(
    items: QuerySet[Any, Any] | Sequence[Any],
    *,
    resolve_page_size: Callable[[], int],
    resolve_page_number: Callable[[Paginator[Any]], int],
    count_override: int | None,
    unpaginated: bool,
    paginator_class: type[Paginator[Any]] = Paginator,
    invalid_page_message: str = "Invalid page.",
) -> DjangoPage[Any]:
    """The one slicing/validation implementation behind both paginators.

    Page size/number resolution is injected so the DRF paginator keeps
    its subclass contract (``get_page_size``/``get_page_number`` are
    honoured, with the paginator passed to the latter) while
    :func:`paginate_items` resolves them from the query string.
    Raises the same DRF ``ValidationError`` (400 field errors) and
    ``NotFound`` (404 past the last page) the DRF paginator always has;
    ``api_project.ninja_api`` renders those identically in Ninja views.
    """
    if unpaginated:
        # One page holding everything: size the paginator from the total
        # (a COUNT, or the override) without evaluating a queryset.
        # page/page_size are still validated like everywhere else, and
        # the single page is the only valid one.
        resolve_page_size()
        paginator: Paginator[Any] = paginator_class(items, 1)
        if count_override is not None:
            paginator.count = count_override
        paginator.per_page = max(paginator.count, 1)
        page_number = resolve_page_number(paginator)
        if page_number != 1:
            raise NotFound(invalid_page_message)
    else:
        paginator = paginator_class(items, resolve_page_size())
        if count_override is not None:
            # Assignment shadows the cached count: no COUNT query runs.
            paginator.count = count_override
        page_number = resolve_page_number(paginator)
    try:
        return paginator.page(page_number)
    except InvalidPage as exc:
        raise NotFound(invalid_page_message) from exc


@dataclass(frozen=True)
class PageData[ItemT]:
    """One page produced by :func:`paginate_items` (framework-free result)."""

    items: list[ItemT]
    count: int
    next: str | None
    previous: str | None
    total_pages: int

    def envelope(self, results: Any) -> dict[str, Any]:
        """The shared envelope dict, without extras.

        Extras are deliberately not merged here: responses are
        validated against a pydantic schema, which would silently
        drop any key it does not declare. Declare extras with
        :func:`page_schema` and build the response with
        :meth:`to_page`, which refuses undeclared extras loudly.
        """
        return {
            "count": self.count,
            "next": self.next,
            "previous": self.previous,
            "total_pages": self.total_pages,
            "results": results,
        }

    def to_page(
        self,
        page_schema_cls: type[Page[Any]],
        results: Any,
        extras: Mapping[str, Any] | None = None,
    ) -> Page[Any]:
        """Build a ``page_schema`` response instance from this page.

        ``extras`` keys must be declared on ``page_schema_cls`` (via
        ``page_schema(..., extras=...)``) and must not collide with
        the envelope fields; anything else raises ``ValueError``
        instead of being silently dropped by pydantic validation
        against the response schema.
        """
        extra_values = dict(extras or {})
        declared = set(page_schema_cls.model_fields)
        undeclared = sorted(set(extra_values) - declared)
        if undeclared:
            raise ValueError(
                f"Undeclared page extras {undeclared}: pydantic would drop "
                "them from the response. Declare them with "
                "page_schema(..., extras=...) so the schema emits them."
            )
        collisions = sorted(set(extra_values) & _PAGE_FIELD_NAMES)
        if collisions:
            raise ValueError(
                f"Page extras {collisions} collide with envelope fields; "
                "the envelope values from paginate_items always win."
            )
        return page_schema_cls(
            count=self.count,
            next=self.next,
            previous=self.previous,
            total_pages=self.total_pages,
            results=results,
            **extra_values,
        )


def paginate_items[ItemT](
    request: HttpRequest | Request,
    items: QuerySet[Any, ItemT] | Sequence[ItemT],
    *,
    page_size: int = 20,
    max_page_size: int | None = 100,
    count: int | None = None,
    page: int | None = None,
    unpaginated: bool = False,
) -> PageData[ItemT]:
    """Framework-free pagination for Ninja routers (and the DRF helper).

    Reads ``page``/``page_size`` from ``request.GET`` (or DRF's
    ``query_params``), validates them with the exact 400/404 semantics
    and messages of the DRF paginator, and returns the page slice plus
    the absolute ``next``/``previous`` links. Serialize ``items``
    yourself (a mapper, a schema) and build the response with
    :func:`page_schema` + :meth:`PageData.to_page` (typed extras),
    or :meth:`PageData.envelope` for a plain dict without extras.

    Ninja operations declare ``page``/``page_size`` in the OpenAPI
    ``openapi_extra`` parameters (type integer) rather than the view
    signature, so this function stays the single validator: pydantic
    would otherwise rewrite the error texts (``abc``/``0``/``1_0``...).
    """
    if page_size < 1 or (max_page_size is not None and max_page_size < page_size):
        raise ValueError("Expected 1 <= page_size <= max_page_size.")
    if count is not None and count < 0:
        raise ValueError("count must be >= 0.")
    page_obj = _slice_page(
        items,
        resolve_page_size=lambda: _page_size_from(
            request, "page_size", page_size, max_page_size
        ),
        resolve_page_number=lambda _paginator: _page_number_from(request, "page", page),
        count_override=count,
        unpaginated=unpaginated,
    )
    return PageData(
        items=list(page_obj),
        count=page_obj.paginator.count,
        next=_next_link(request, page_obj),
        previous=_previous_link(request, page_obj),
        total_pages=page_obj.paginator.num_pages,
    )


class Page[ItemT](Schema):
    """Envelope serializer base: undeclared mapping keys pass through.

    The dynamic subclasses built by :func:`page_serializer` declare the
    envelope fields (and the extra serializer's fields, when one is given);
    anything else present on the instance mapping — already-serialized
    ``extra`` data — is merged into the representation untouched.
    """

    count: int
    next: str | None = Field(..., json_schema_extra={"format": "uri"})
    previous: str | None = Field(..., json_schema_extra={"format": "uri"})
    total_pages: int
    results: list[ItemT]


_PAGE_FIELD_NAMES = frozenset({"count", "next", "previous", "total_pages", "results"})
_page_schema_cache: dict[
    tuple[type[Any], type[Any] | None, str | None], type[Page[Any]]
] = {}


def page_schema(
    item_schema: type[Any],
    extras: type[Any] | Mapping[str, Any] | None = None,
    *,
    name: str | None = None,
) -> type[Page[Any]]:
    """Return the Ninja envelope schema for one paginated response.

    The Ninja analogue of :func:`page_serializer`. ``extras`` makes
    any view-declared envelope keys explicit in the schema (pydantic
    silently drops undeclared keys, so a plain ``Page[Item]`` response
    would lose them): pass either an extras ``Schema`` class -- its
    fields are copied in, extras first, and its name (minus any
    ``Serializer`` suffix) joins the component name -- or a mapping
    of field definitions (``name -> (annotation, Field(...))``
    tuples, or a bare annotation for a required field), which joins
    no name segment, so pass ``name=`` to keep the component name
    distinct. Envelope fields win definition collisions. Without
    extras the class is named ``<Item>Page`` (``ChatMessage`` ->
    ``ChatMessagePage``, exactly as spectacular named it); ``name``
    always wins when given. Profiles are already in the item
    schema's name (``NovelCard``, ``UserCompact``), so no profile
    segment is derived here. Build instances with
    :meth:`PageData.to_page`, which refuses undeclared extras
    instead of letting validation drop them. Schema-class extras
    are cached like :func:`page_serializer`; mapping extras are
    rebuilt per call (their field definitions are unhashable).
    """
    cacheable = extras is None or isinstance(extras, type)
    key: tuple[type[Any], type[Any] | None, str | None] = (
        item_schema,
        extras if isinstance(extras, type) else None,
        name,
    )
    if cacheable:
        cached = _page_schema_cache.get(key)
        if cached is not None:
            return cached
    base_name = item_schema.__name__.removesuffix("Serializer")
    extra_name = ""
    if isinstance(extras, type):
        extra_name = extras.__name__.removesuffix("Serializer")
    page_name = name or f"{base_name}{extra_name}Page"
    item_any: Any = item_schema
    if extras is None:
        page_cls = cast(
            "type[Page[Any]]",
            type(
                page_name,
                (Page[item_any],),
                {"__module__": __name__, "__doc__": Page.__doc__},
            ),
        )
    else:
        fields: dict[str, Any] = {}
        if isinstance(extras, Mapping):
            extra_fields: Iterable[tuple[str, Any]] = extras.items()
        else:
            extra_fields = [
                (field_name, (field_info.annotation, copy.deepcopy(field_info)))
                for field_name, field_info in extras.model_fields.items()
            ]
        for field_name, field_def in extra_fields:
            if field_name in _PAGE_FIELD_NAMES:
                continue
            # Mapping values are (annotation, default/FieldInfo)
            # tuples, or a bare annotation meaning a required field.
            fields[field_name] = (
                field_def if isinstance(field_def, tuple) else (field_def, Field(...))
            )
        fields["count"] = (int, Field(...))
        fields["next"] = (
            str | None,
            Field(..., json_schema_extra={"format": "uri"}),
        )
        fields["previous"] = (
            str | None,
            Field(..., json_schema_extra={"format": "uri"}),
        )
        fields["total_pages"] = (int, Field(...))
        fields["results"] = (list[item_any], Field(...))
        page_cls = cast(
            "type[Page[Any]]",
            create_model(
                page_name,
                __base__=Schema,
                __doc__=Page.__doc__,
                __module__=__name__,
                **fields,
            ),
        )
    if cacheable:
        _page_schema_cache[key] = page_cls
    return page_cls


class _PageSerializer(Serializer[Any]):
    """Envelope serializer base: undeclared mapping keys pass through.

    The dynamic subclasses built by :func:`page_serializer` declare the
    envelope fields (and the extra serializer's fields, when one is given);
    anything else present on the instance mapping — already-serialized
    ``extra`` data — is merged into the representation untouched.
    """

    def to_representation(self, instance: Any) -> dict[str, Any]:
        representation = super().to_representation(instance)
        if isinstance(instance, Mapping):
            for key, value in instance.items():
                representation.setdefault(str(key), value)
        return representation


class _SerializedPageSerializer(_PageSerializer):
    """Envelope for already-serialized ``results`` (``get_paginated_response``)."""

    count = IntegerField()
    next = URLField(allow_null=True)
    previous = URLField(allow_null=True)
    total_pages = IntegerField()
    # ``data`` is already serialized by the view, so items pass through.
    results = ListField(child=JSONField())


_PageSerializerT = type[Serializer[Any]]
_page_serializer_cache: dict[
    tuple[
        type[BaseSerializer[Any]],
        type[Serializer[Any]] | None,
        tuple[tuple[str, Any], ...],
    ],
    _PageSerializerT,
] = {}


def page_serializer(
    item_serializer_class: type[BaseSerializer[Any]],
    extra: type[Serializer[Any]] | None = None,
    *,
    profile: str | None = None,
) -> type[Serializer[Any]]:
    """Return (cached) the serializer class for one paginated envelope.

    ``extra`` is an output serializer class whose fields are declared next to
    ``results``; use it to declare the response shape for drf-spectacular via
    ``responses=page_serializer(ItemSerializer, extra=ExtraSerializer)``.
    ``profile`` is forwarded to the item serializer and is part of the
    cache key.

    The class is named ``<Base><Profile><Extra>PageSerializer`` — the item
    class name without its ``Serializer`` suffix, the effective profile
    (the serializer's ``default_profile`` when none is given), and the extra
    serializer's name without its ``Serializer`` suffix — so distinct
    envelopes never collide on one component name.
    """
    effective_kwargs: dict[str, Any] = {}
    if profile is not None:
        effective_kwargs["profile"] = profile
    kwargs_key = tuple(sorted(effective_kwargs.items()))
    key = (item_serializer_class, extra, kwargs_key)
    cached = _page_serializer_cache.get(key)
    if cached is not None:
        return cached
    namespace: dict[str, Any] = {
        "__module__": __name__,
        "count": IntegerField(),
        "next": URLField(allow_null=True),
        "previous": URLField(allow_null=True),
        "total_pages": IntegerField(),
        "results": item_serializer_class(many=True, **effective_kwargs),
    }
    if extra is not None:
        # Envelope field names win over a colliding extra field.
        for field_name, field in extra._declared_fields.items():
            namespace.setdefault(field_name, field)
    base_name = item_serializer_class.__name__
    base_name = base_name.removesuffix("Serializer")
    profile_name = str(
        effective_kwargs.get("profile")
        or getattr(item_serializer_class, "default_profile", None)
        or ""
    )
    profile_segment = "".join(
        part.capitalize() for part in profile_name.split("_") if part
    )
    extra_name = extra.__name__ if extra is not None else ""
    extra_name = extra_name.removesuffix("Serializer")
    serializer_class = cast(
        _PageSerializerT,
        type(
            f"{base_name}{profile_segment}{extra_name}PageSerializer",
            (_PageSerializer,),
            namespace,
        ),
    )
    _page_serializer_cache[key] = serializer_class
    return serializer_class


class PageNumberPagination(_DRFPageNumberPagination):
    """Page-number pagination with strict ``page``/``page_size`` validation.

    Invalid values raise a ``ValidationError`` keyed by the query parameter
    (rendered as ``errors.page`` / ``errors.page_size``); a page past the
    last one raises ``NotFound``. Per-use knobs (``count_override``,
    ``page_override``, ``unpaginated``) are set by :func:`paginate`.
    """

    page_size = 20
    max_page_size = 100
    page_size_query_param = "page_size"

    count_override: int | None = None
    page_override: int | None = None
    unpaginated: bool = False

    def get_page_size(self, request: Request) -> int:
        if self.page_size_query_param is None:
            return self.page_size if self.page_size is not None else 20
        return page_size_of(
            request,
            self.page_size if self.page_size is not None else 20,
            self.max_page_size,
        )

    def get_page_number(self, request: Request, paginator: Paginator[Any]) -> int:
        # The error key stays "page" even if page_query_param is
        # customised -- that is the long-standing contract of this
        # class, whatever subclass knobs are turned.
        if self.page_override is not None:
            if self.page_override < 1:
                raise ValidationError({"page": ["Must be at least 1."]})
            return self.page_override
        raw = request.query_params.get(self.page_query_param)
        if raw is None:
            return 1
        return _parse_positive_int(raw, "page")

    def get_next_link(self) -> str | None:
        request, page = self.request, self.page
        if page is None or request is None:  # pragma: no cover - ran first
            return None
        return _next_link(request, page, self.page_query_param or "page")

    def get_previous_link(self) -> str | None:
        request, page = self.request, self.page
        if page is None or request is None:  # pragma: no cover - ran first
            return None
        return _previous_link(request, page, self.page_query_param or "page")

    def paginate_queryset(
        self,
        queryset: QuerySet[Any, Any] | Sequence[Any],
        request: Request,
        view: Any = None,
    ) -> list[Any]:
        self.request = request
        # Resolution goes through this class's own get_page_size/
        # get_page_number, so subclass overrides keep working exactly
        # as they did when this method held the whole implementation.
        self.page = _slice_page(
            queryset,
            resolve_page_size=lambda: self.get_page_size(request),
            resolve_page_number=lambda paginator: self.get_page_number(
                request, paginator
            ),
            count_override=self.count_override,
            unpaginated=self.unpaginated,
            paginator_class=self.django_paginator_class,
            invalid_page_message=str(self.invalid_page_message),
        )
        if self.page.paginator.num_pages > 1 and self.template is not None:
            self.display_page_controls = True
        return list(self.page)

    def get_paginated_response(self, data: Any) -> Response:
        page = self.page
        if page is None:  # pragma: no cover - paginate_queryset ran first
            raise RuntimeError("get_paginated_response called before paginate_queryset")
        serializer = _SerializedPageSerializer(
            {
                "count": page.paginator.count,
                "next": self.get_next_link(),
                "previous": self.get_previous_link(),
                "total_pages": page.paginator.num_pages,
                "results": data,
            }
        )
        return Response(serializer.data)


def paginate[ItemT](
    request: HttpRequest | Request,
    items: QuerySet[Any, Any] | Sequence[ItemT],
    item_serializer_class: type[BaseSerializer[Any]],
    *,
    context: Mapping[str, Any] | None = None,
    page_size: int = 20,
    max_page_size: int = 100,
    count: int | None = None,
    page: int | None = None,
    extra: Serializer[Any] | None = None,
    unpaginated: bool = False,
    profile: str | None = None,
) -> Response:
    """Paginate ``items`` and return the shared envelope as a ``Response``.

    ``count`` skips the COUNT query (pass a total you already computed);
    ``page`` overrides the ``page`` query parameter when given;
    ``extra`` is a bound output serializer (``SearchExtrasSerializer(obj)``):
    its data sits next to ``results`` and its fields are declared on the page
    serializer, so the schema matches the body; ``unpaginated=True``
    returns the whole list as a single page; ``profile`` is forwarded to
    the item serializer (see ``ProfileFieldsMixin``), so views need no
    profile-only subclass just to set a default profile.

    Example::

        return paginate(request, novels, NovelSerializer, max_page_size=50,
                        count=total, extra=SearchExtrasSerializer(filters))
    """
    drf_request = request if isinstance(request, Request) else Request(request)
    # Argument validation (page_size/count) lives in paginate_items, the
    # framework-free core this DRF helper now delegates slicing to.
    page_data = paginate_items(
        drf_request,
        items,
        page_size=page_size,
        max_page_size=max_page_size,
        count=count,
        page=page,
        unpaginated=unpaginated,
    )
    payload: dict[str, Any] = {
        "count": page_data.count,
        "next": page_data.next,
        "previous": page_data.previous,
        "total_pages": page_data.total_pages,
        "results": page_data.items,
    }
    serializer_context: dict[str, Any] = {"request": drf_request}
    if context:
        serializer_context.update(context)
    # The envelope and the extras are each rendered by their own serializer;
    # page_serializer(item, extra=type(extra)) declares the combined shape.
    envelope = page_serializer(item_serializer_class, profile=profile)(
        payload, context=serializer_context
    ).data
    if extra is None:
        return Response(envelope)
    return Response({**extra.data, **envelope})
