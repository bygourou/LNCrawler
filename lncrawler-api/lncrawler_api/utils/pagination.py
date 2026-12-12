from collections.abc import Callable
from typing import Any

from django.core.paginator import Page, Paginator
from django.db.models import QuerySet
from django.http import HttpRequest
from rest_framework.response import Response
from rest_framework.serializers import BaseSerializer


def parse_page_size(request: HttpRequest, default: int = 20, max_size: int = 50) -> int:
    """Parse a user-supplied page_size safely, clamped to [1, max_size]."""
    raw = request.GET.get("page_size", default) if hasattr(request, "GET") else default
    try:
        value = int(raw)
    except TypeError, ValueError:
        return default
    return max(1, min(value, max_size))


def paginate(
    request: HttpRequest,
    queryset: QuerySet[Any, Any],
    default_size: int,
    max_size: int,
    count_queryset: QuerySet[Any, Any] | None = None,
    count: int | None = None,
) -> tuple[Paginator[Any], Page[Any]]:
    """Return ``(paginator, page)``.

    The total comes from one of two places, never both:
    ``count_queryset`` is COUNTed here (a pre-trimmed queryset, e.g. distinct ids
    with no display-only annotations, is much cheaper than the full SELECT);
    ``count`` is an int the caller already computed, e.g. from one aggregate that
    also yields other figures, so no COUNT runs here.
    """
    if count is not None and count_queryset is not None:
        raise ValueError("Pass either count or count_queryset, not both.")
    paginator = Paginator(queryset, parse_page_size(request, default_size, max_size))
    if count is not None:
        paginator.count = count
    elif count_queryset is not None:
        paginator.count = count_queryset.count()
    return paginator, paginator.get_page(request.GET.get("page", 1))


def paginated_response(
    request: HttpRequest,
    queryset: QuerySet[Any, Any],
    serializer_class: Callable[..., BaseSerializer[Any]],
    *,
    default_size: int = 20,
    max_size: int = 100,
    context: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    count_queryset: QuerySet[Any, Any] | None = None,
    count: int | None = None,
) -> Response:
    """Standard list envelope: {count, total_pages, current_page, results}.

    ``count`` and ``count_queryset`` are mutually exclusive, see ``paginate``.
    """
    paginator, page_obj = paginate(
        request,
        queryset,
        default_size,
        max_size,
        count_queryset=count_queryset,
        count=count,
    )
    serializer_context = {"request": request}
    if context:
        serializer_context.update(context)
    payload = {
        "count": paginator.count,
        "total_pages": paginator.num_pages,
        "current_page": page_obj.number,
        "results": serializer_class(
            page_obj, many=True, context=serializer_context
        ).data,
    }
    if extra:
        payload.update(extra)
    return Response(payload)


def paginated_reviews_response(
    request: HttpRequest,
    queryset: QuerySet[Any, Any],
    serializer_class: Callable[..., BaseSerializer[Any]],
    *,
    default_size: int = 20,
    max_size: int = 50,
) -> Response:
    """Reviews envelope: {reviews, pagination:{...}}."""
    paginator, page_obj = paginate(request, queryset, default_size, max_size)
    serializer = serializer_class(page_obj, many=True, context={"request": request})
    return Response(
        {
            "reviews": serializer.data,
            "pagination": {
                "current_page": page_obj.number,
                "total_pages": paginator.num_pages,
                "total_reviews": paginator.count,
                "has_next": page_obj.has_next(),
                "has_previous": page_obj.has_previous(),
            },
        }
    )
