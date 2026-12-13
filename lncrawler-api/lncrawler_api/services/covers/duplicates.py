from typing import Any, cast

from django.db.models import Count, QuerySet

from lncrawler_api.models import NovelFromSource


def duplicate_cover_groups(
    min_novels: int = 2,
) -> QuerySet[NovelFromSource, dict[str, Any]]:
    """Cover hashes shared by at least ``min_novels`` distinct novels, most common first."""
    return cast(  # ty: ignore[redundant-cast]  # mypy needs this cast (values() QuerySet type); ty already sees it
        QuerySet[NovelFromSource, dict[str, Any]],
        (
            NovelFromSource.objects.exclude(cover_phash__isnull=True)
            .exclude(cover_phash="")
            .values("cover_phash")
            .annotate(sources=Count("id"), novels=Count("novel", distinct=True))
            .filter(novels__gte=min_novels)
            .order_by("-novels", "-sources")
        ),
    )
