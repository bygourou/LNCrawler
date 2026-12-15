"""User-facing views still on DRF: the shared library response.

The library, reading-history and reader-settings resources moved to
Django Ninja (``routers/library.py``); their logic lives in
``services.library`` / ``services.reading_history``. User search moved
to ``routers/users.py``. The public profile library tab
(``views/profile_views.py``, still DRF) shares :func:`_library_response`
below, which is now a thin adapter over ``library_page_data`` so both
callers build the identical payload.
"""

from typing import Any

from rest_framework.request import Request
from rest_framework.response import Response

from auth_app.models import CustomUser
from lncrawler_api.pagination import paginate
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.serializers.users_serializers import LibraryExtrasSerializer
from lncrawler_api.services.library import library_page_data, parse_library_query
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()


def _library_response(
    owner: CustomUser,
    viewer: CustomUser | Any,
    request: Request,
    show_notes: bool,
    show_ratings: bool,
    with_progress: bool,
    include_recommendations: bool = False,
) -> Response:
    """
    Build the shared library payload for both the owner's library and the
    public profile mirror. `owner` owns the bookmarks; `viewer` is who is
    asking (may be anonymous).

    With sort=custom the whole set is returned unpaginated so drag & drop can
    reorder it; other sort modes paginate.
    """
    # ast-grep-ignore: no-manual-request-parsing -- parse_library_query is the shared validator (services/library.py) the Ninja library router also calls; it replays LibraryQuerySerializer's exact errors
    query = parse_library_query(request.query_params)
    data = library_page_data(
        owner,
        viewer,
        query,
        show_ratings=show_ratings,
        with_progress=with_progress,
        include_recommendations=include_recommendations,
    )
    extras: dict[str, Any] = {"folders": data.folders, "sort": data.sort}
    if data.recommendations is not None:
        extras["recommendations"] = data.recommendations
    return paginate(
        request,
        data.novels,
        NovelSerializer,
        profile="library",
        context={"show_notes": show_notes, "show_ratings": show_ratings},
        page_size=24,
        max_page_size=100,
        extra=LibraryExtrasSerializer(
            extras, context={"request": request, "languages": data.languages}
        ),
        unpaginated=data.sort == "custom",
    )
