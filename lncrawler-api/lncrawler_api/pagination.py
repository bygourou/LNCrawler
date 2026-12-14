"""The one pagination for every paginated list.

Envelope: ``{count, next, previous, total_pages, results}`` plus any
view-declared extra keys. ``page``/``page_size`` are validated strictly:
invalid values are a 400 (field errors), a page past the end a 404, and
page 1 of an empty list a 200 with ``total_pages == 1``.
"""

from collections.abc import Mapping, Sequence
from typing import Any, cast

from django.core.paginator import InvalidPage, Paginator
from django.db.models import QuerySet
from django.http import HttpRequest
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter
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
    "PageNumberPagination",
    "page_of",
    "page_serializer",
    "page_size_of",
    "paginate",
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


def page_size_of(
    request: HttpRequest | Request, default: int = 20, max_page_size: int | None = 100
) -> int:
    """The effective ``page_size`` for ``request``, validated like the paginator.

    Views that need the size before paginating (the chapters ``around``
    arithmetic) read it here instead of parsing query params by hand; an
    invalid or over-max value raises the same 400 the paginator would.
    """
    raw = _query_params(request).get("page_size")
    if raw is None:
        return default
    value = _parse_positive_int(str(raw), "page_size")
    if max_page_size is not None and value > max_page_size:
        raise ValidationError({"page_size": [f"Must be at most {max_page_size}."]})
    return value


def page_of(request: HttpRequest | Request) -> int | None:
    """The ``page`` the client asked for, or ``None`` when it sent none.

    Validates exactly like the paginator (400 on a bad value), for views
    that must tell an absent page from page 1.
    """
    raw = _query_params(request).get("page")
    if raw is None:
        return None
    return _parse_positive_int(str(raw), "page")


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
        if self.page_override is not None:
            if self.page_override < 1:
                raise ValidationError({"page": ["Must be at least 1."]})
            return self.page_override
        raw = request.query_params.get(self.page_query_param)
        if raw is None:
            return 1
        return _parse_positive_int(raw, "page")

    def paginate_queryset(
        self,
        queryset: QuerySet[Any, Any] | Sequence[Any],
        request: Request,
        view: Any = None,
    ) -> list[Any]:
        self.request = request
        if self.unpaginated:
            # One page holding everything: size the paginator from the total
            # (a COUNT, or the override) without evaluating a queryset.
            # page/page_size are still validated like everywhere else, and
            # the single page is the only valid one.
            self.get_page_size(request)
            paginator: Paginator[Any] = self.django_paginator_class(queryset, 1)
            if self.count_override is not None:
                paginator.count = self.count_override
            paginator.per_page = max(paginator.count, 1)
            page_number = self.get_page_number(request, paginator)
            if page_number != 1:
                raise NotFound(str(self.invalid_page_message))
        else:
            paginator = self.django_paginator_class(
                queryset, self.get_page_size(request)
            )
            if self.count_override is not None:
                # Assignment shadows the cached count: no COUNT query runs.
                paginator.count = self.count_override
            page_number = self.get_page_number(request, paginator)
        try:
            self.page = paginator.page(page_number)
        except InvalidPage as exc:
            raise NotFound(str(self.invalid_page_message)) from exc
        if paginator.num_pages > 1 and self.template is not None:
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
    if page_size < 1 or max_page_size < page_size:
        raise ValueError("Expected 1 <= page_size <= max_page_size.")
    if count is not None and count < 0:
        raise ValueError("count must be >= 0.")
    drf_request = request if isinstance(request, Request) else Request(request)
    pagination = PageNumberPagination()
    pagination.page_size = page_size
    pagination.max_page_size = max_page_size
    pagination.count_override = count
    pagination.page_override = page
    pagination.unpaginated = unpaginated
    page_items = pagination.paginate_queryset(items, drf_request)
    current_page = pagination.page
    if current_page is None:  # pragma: no cover - paginate_queryset set it
        raise RuntimeError("paginate_queryset did not produce a page")
    paginator = current_page.paginator
    payload: dict[str, Any] = {
        "count": paginator.count,
        "next": pagination.get_next_link(),
        "previous": pagination.get_previous_link(),
        "total_pages": paginator.num_pages,
        "results": page_items,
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
