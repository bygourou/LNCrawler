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
from ninja import Schema
from pydantic import Field, create_model

from lncrawler_api.api_errors import NotFound, ValidationError
from lncrawler_api.schemas.query import PositiveQueryInt

__all__ = [
    "Page",
    "PageData",
    "PageQuery",
    "page_of",
    "page_schema",
    "page_size_of",
    "paginate_items",
]


class PageQuery(Schema):
    """The ``page``/``page_size`` query parameters, declared as ``Query[PageQuery]``.

    Strictly validated like :func:`paginate_items` (400 on a bad value).
    """

    page: PositiveQueryInt | None = Field(None, description="1-based page number.")
    page_size: PositiveQueryInt | None = Field(
        None, description="Items per page (endpoint max)."
    )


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


def _page_size_from(
    request: HttpRequest,
    param: str | None,
    default: int,
    max_page_size: int | None,
) -> int:
    if param is None:
        return default
    raw = request.GET.get(param)
    if raw is None:
        return default
    value = _parse_positive_int(str(raw), param)
    if max_page_size is not None and value > max_page_size:
        raise ValidationError({param: [f"Must be at most {max_page_size}."]})
    return value


def _page_number_from(
    request: HttpRequest, param: str, page_override: int | None
) -> int:
    if page_override is not None:
        if page_override < 1:
            raise ValidationError({param: ["Must be at least 1."]})
        return page_override
    raw = request.GET.get(param)
    if raw is None:
        return 1
    return _parse_positive_int(str(raw), param)


def page_size_of(
    request: HttpRequest, default: int = 20, max_page_size: int | None = 100
) -> int:
    """The effective ``page_size`` for ``request``, validated like :func:`paginate_items`.

    Views that need the size before paginating (the chapters ``around``
    arithmetic) read it here instead of parsing query params by hand; an
    invalid or over-max value raises the same 400 :func:`paginate_items` would.
    """
    return _page_size_from(request, "page_size", default, max_page_size)


def page_of(request: HttpRequest) -> int | None:
    """The ``page`` the client asked for, or ``None`` when it sent none.

    Validates exactly like :func:`paginate_items` (400 on a bad value), for views
    that must tell an absent page from page 1.
    """
    raw = request.GET.get("page")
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
    request: HttpRequest, page: DjangoPage[Any], param: str = "page"
) -> str | None:
    if not page.has_next():
        return None
    url = request.build_absolute_uri()
    return _replace_query_param(url, param, page.next_page_number())


def _previous_link(
    request: HttpRequest, page: DjangoPage[Any], param: str = "page"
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
) -> DjangoPage[Any]:
    """The slicing/validation behind :func:`paginate_items`.

    Raises ``ValidationError`` (400 field errors) and ``NotFound`` (404
    past the last page); ``api_project.ninja_api`` renders both.
    """
    if unpaginated:
        # One page holding everything: size the paginator from the total
        # (a COUNT, or the override) without evaluating a queryset.
        # page/page_size are still validated like everywhere else, and
        # the single page is the only valid one.
        resolve_page_size()
        paginator: Paginator[Any] = Paginator(items, 1)
        if count_override is not None:
            paginator.count = count_override
        paginator.per_page = max(paginator.count, 1)
        page_number = resolve_page_number(paginator)
        if page_number != 1:
            raise NotFound("Invalid page.")
    else:
        paginator = Paginator(items, resolve_page_size())
        if count_override is not None:
            # Assignment shadows the cached count: no COUNT query runs.
            paginator.count = count_override
        page_number = resolve_page_number(paginator)
    try:
        return paginator.page(page_number)
    except InvalidPage as exc:
        raise NotFound("Invalid page.") from exc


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
    request: HttpRequest,
    items: QuerySet[Any, ItemT] | Sequence[ItemT],
    *,
    page_size: int = 20,
    max_page_size: int | None = 100,
    count: int | None = None,
    page: int | None = None,
    unpaginated: bool = False,
) -> PageData[ItemT]:
    """Pagination for Ninja routers: the one page-number scheme of the API.

    Reads ``page``/``page_size`` from ``request.GET``, validates them with the exact 400/404 semantics
    and messages of the former DRF paginator, and returns the page slice plus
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

    ``extras`` makes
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
    are cached; mapping extras are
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
