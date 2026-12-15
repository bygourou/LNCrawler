"""Novels catalogue (list, detail, rate, autocomplete, home, search).

Ported wholesale from DRF (``views/novels_views.py``) so no part of
the resource is split across frameworks. Operation ids, tags, url
names, descriptions, response shapes and error bodies are pinned to
the DRF originals; see ``api_project.ninja_api`` for the shared
auth/error glue and ``lncrawler_api.pagination`` for the shared
envelope. Query construction, the search ranking arithmetic and the
home rankings live in ``lncrawler_api.services.novels``; query-string
validation replays the old DRF input serializers there.

The payloads are still built by the DRF ``NovelSerializer`` (card and
detail profiles, kept for the still-DRF profile/source/library
domains) and carried unchanged by the pass-through stubs in
``schemas.novels``/``schemas.reading_lists``, exactly as the
reading-lists port carries its item novels. Shaping runs through one
``many=True`` call per section/page, as the DRF views did, so the
prefetch caches and the home query count are preserved.

Auth: every operation is optional-auth (DRF's ``AllowAny`` with the
requesting user read opportunistically for viewer fields -- bookmarks,
reading history, the anonymous-IP rating, the adult default; a
present-but-invalid token still 401s, session writes still get the
CSRF check). The DRF serializers read the viewer off the context
request, so they get a shim whose ``user`` is the Ninja auth result
(token users included), never ``request.user`` alone.

``page``/``page_size`` and the other query parameters are declared
for the schema only (see ``paginate_items`` and ``services.novels``):
Ninja must not validate them, or pydantic would rewrite the strict
400 texts the shared paginator and the old query serializers own.

The two ``extend_schema_field`` attachments at the bottom keep the
spectacular shape of the still-DRF ``NovelDetail`` component (its
``reading_lists`` nested serializer is defined in a module that
imports ``novels_serializers``): they moved here from the deleted DRF
views module, where every serializer module is already loaded.
"""

import json
from typing import Annotated, Any, cast

from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from drf_spectacular.utils import extend_schema_field
from ninja import Body, Router
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.novels import (
    AutocompleteSuggestion,
    HomePage,
    NovelCardPage,
    NovelCardSearchNovelsExtrasPage,
    NovelDetail,
    RateNovelInputRequest,
    RatingSummary,
    ReviewCard,
    SearchNovelsFilters,
)
from lncrawler_api.schemas.reading_lists import NovelCard, NovelSourceCard
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.serializers.reading_lists_serializers import (
    ReadingListSerializer,
)
from lncrawler_api.serializers.reviews_serializers import ReviewSerializer
from lncrawler_api.serializers.sources_serializers import NovelSourceSerializer
from lncrawler_api.services.novels import (
    autocomplete_suggestions,
    home_sections,
    list_novels_queryset,
    novel_detail_novel,
    parse_autocomplete_params,
    parse_languages_param,
    parse_search_params,
    rate_novel,
    search_novels_queryset,
)
from lncrawler_api.utils.ip_utils import get_client_ip

router = Router()

_PAGE_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "page",
            "schema": {"type": "integer"},
            "description": "1-based page number.",
        },
        {
            "in": "query",
            "name": "page_size",
            "schema": {"type": "integer"},
            "description": "Items per page (endpoint max).",
        },
    ]
}

_LANGUAGES_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "languages",
            "schema": {"items": {"type": "string"}, "type": "array"},
        }
    ]
}

_SEARCH_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "adult",
            "schema": {
                "enum": ["hide", "show", "only"],
                "minLength": 1,
                "type": "string",
            },
            "description": "* `hide` - hide\n* `show` - show\n* `only` - only",
        },
        {
            "in": "query",
            "name": "author",
            "schema": {"items": {"type": "string"}, "type": "array"},
        },
        {
            "in": "query",
            "name": "exclude_tag",
            "schema": {"items": {"type": "string"}, "type": "array"},
        },
        {
            "in": "query",
            "name": "genre",
            "schema": {"items": {"type": "string"}, "type": "array"},
        },
        {
            "in": "query",
            "name": "language",
            "schema": {"items": {"type": "string"}, "type": "array"},
        },
        {
            "in": "query",
            "name": "languages",
            "schema": {"items": {"type": "string"}, "type": "array"},
        },
        {
            "in": "query",
            "name": "min_rating",
            "schema": {
                "format": "double",
                "maximum": 5,
                "minimum": 0,
                "type": "number",
            },
        },
        *_PAGE_PARAMETERS["parameters"],
        {
            "in": "query",
            "name": "query",
            "schema": {"default": "", "type": "string"},
        },
        {
            "in": "query",
            "name": "sort_by",
            "schema": {
                "default": "popularity",
                "enum": [
                    "title",
                    "rating",
                    "date_added",
                    "popularity",
                    "trending",
                    "last_updated",
                ],
                "minLength": 1,
                "type": "string",
            },
            "description": "* `title` - title\n"
            "* `rating` - rating\n"
            "* `date_added` - date_added\n"
            "* `popularity` - popularity\n"
            "* `trending` - trending\n"
            "* `last_updated` - last_updated",
        },
        {
            "in": "query",
            "name": "sort_order",
            "schema": {"enum": ["asc", "desc"], "minLength": 1, "type": "string"},
            "description": "* `asc` - asc\n* `desc` - desc",
        },
        {
            "in": "query",
            "name": "status",
            "schema": {
                "default": "",
                "enum": [
                    "Ongoing",
                    "Completed",
                    "Unknown",
                    "On Hiatus",
                    "Cancelled",
                    "",
                ],
                "type": "string",
            },
            "description": "* `Ongoing` - Ongoing\n"
            "* `Completed` - Completed\n"
            "* `Unknown` - Unknown\n"
            "* `On Hiatus` - On Hiatus\n"
            "* `Cancelled` - Cancelled",
        },
        {
            "in": "query",
            "name": "tag",
            "schema": {"items": {"type": "string"}, "type": "array"},
        },
    ]
}

_AUTOCOMPLETE_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "limit",
            "schema": {"default": 10, "maximum": 50, "minimum": 1, "type": "integer"},
        },
        {
            "in": "query",
            "name": "query",
            "schema": {"default": "", "type": "string"},
        },
        {
            "in": "query",
            "name": "type",
            "schema": {
                "enum": ["tag", "genre", "author"],
                "minLength": 1,
                "type": "string",
            },
            "description": "* `tag` - tag\n* `genre` - genre\n* `author` - author",
            "required": True,
        },
    ]
}


class _ViewerRequest:
    """The real request with ``user`` swapped for the serializer viewer.

    The DRF serializers read the viewer (and the client IP) off the
    context request; under Ninja a token-authenticated user's
    ``request.user`` stays anonymous, so the viewer is the auth
    result (or an ``AnonymousUser``, as DRF presented it).
    """

    def __init__(self, request: HttpRequest, user: Any) -> None:
        self._request = request
        self.user = user

    def __getattr__(self, name: str) -> Any:
        return getattr(self._request, name)


def _current_user(request: HttpRequest) -> CustomUser | None:
    """The authenticated user, or None for an anonymous request."""
    return cast("CustomUser | None", request_user(request))


def _context(
    request: HttpRequest, languages: list[str] | None = None
) -> dict[str, Any]:
    viewer = _current_user(request)
    context: dict[str, Any] = {
        "request": _ViewerRequest(
            request, viewer if viewer is not None else AnonymousUser()
        )
    }
    if languages:
        context["languages"] = languages
    return context


def _novel_cards(novels: Any, context: dict[str, Any]) -> list[NovelCard]:
    return [
        NovelCard(**payload)
        for payload in NovelSerializer(novels, many=True, context=context).data
    ]


def _reject_non_object_body(request: HttpRequest) -> None:
    """DRF's Serializer ``invalid`` error for a non-object JSON body.

    ``RateNovelInputRequest`` is runtime-optional, so Ninja silently
    falls back to the defaults for ``[]``/``"x"``/``123``/``true``;
    DRF rejected them before saving. A blank body keeps the defaults
    (DRF parsed it as ``{}``). Malformed JSON never reaches here
    (Ninja parses it up front), and ``null`` is DRF's separate
    "No data provided" message.
    """
    raw = request.body or b""
    if not raw.strip():
        return
    try:
        parsed = json.loads(raw)
    except ValueError:
        return
    if isinstance(parsed, dict):
        return
    if parsed is None:
        message = "No data provided"
    else:
        message = (
            f"Invalid data. Expected a dictionary, but got {type(parsed).__name__}."
        )
    raise DrfValidationError({"non_field_errors": [message]}, code="invalid")


@router.get(
    "novels/",
    response=NovelCardPage,
    operation_id="list_novels",
    url_name="list_novels",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def list_novels(request: HttpRequest) -> Page[NovelCard]:
    """
    List all novels with pagination
    """
    novels, total_count = list_novels_queryset(_current_user(request))
    page = paginate_items(
        request, novels, page_size=20, max_page_size=50, count=total_count
    )
    return page.to_page(
        NovelCardPage, results=_novel_cards(page.items, _context(request))
    )


@router.get(
    "novels/home/",
    response=HomePage,
    operation_id="novels_home_retrieve",
    url_name="home_page",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_LANGUAGES_PARAMETERS,
)
def home_page(request: HttpRequest) -> HomePage:
    """
    Get all data needed for the home page in a single request.

    When the ``languages`` query parameter is present (and non-empty) every
    section is restricted to novels available in those content languages; the
    rankings merge the selected languages together. The frontend omits the
    parameter when the user disabled language segregation.
    """
    # Selected content languages (empty list = no segregation)
    languages = parse_languages_param(request.GET)
    sections = home_sections(_current_user(request), languages)
    context = _context(request, languages)
    return HomePage(
        top_novels=_novel_cards(sections.top_novels, context),
        trending_novels=_novel_cards(sections.trending_novels, context),
        top_rated_novels=_novel_cards(sections.top_rated_novels, context),
        recently_added=_novel_cards(sections.recently_added, context),
        recently_updated=[
            NovelSourceCard(**payload)
            for payload in NovelSourceSerializer(
                sections.recently_updated, many=True, context=context, profile="card"
            ).data
        ],
        recent_reviews=[
            ReviewCard(**payload)
            for payload in ReviewSerializer(
                sections.recent_reviews, many=True, context=context, profile="card"
            ).data
        ],
        recommended_novels=_novel_cards(list(sections.recommended_novels), context),
    )


@router.get(
    "novels/search/",
    response=NovelCardSearchNovelsExtrasPage,
    operation_id="novels_search_retrieve",
    url_name="search_novels",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_SEARCH_PARAMETERS,
)
def search_novels(request: HttpRequest) -> Page[NovelCard]:
    """
    Search novels with various filters
    """
    viewer = _current_user(request)
    params = parse_search_params(request.GET, viewer)
    novels, total_count, hidden_adult = search_novels_queryset(params, viewer)
    page = paginate_items(
        request, novels, page_size=20, max_page_size=50, count=total_count
    )
    return page.to_page(
        NovelCardSearchNovelsExtrasPage,
        results=_novel_cards(page.items, _context(request, params.languages)),
        extras={
            "hidden_adult": hidden_adult,
            "filters": SearchNovelsFilters(
                statuses=[
                    "Ongoing",
                    "Completed",
                    "Unknown",
                    "On Hiatus",
                    "Cancelled",
                ]
            ),
        },
    )


@router.get(
    "novels/autocomplete/",
    response=list[AutocompleteSuggestion],
    operation_id="novels_autocomplete_list",
    url_name="autocomplete_suggestion",
    tags=["novels"],
    auth=OptionalAuth(),
    exclude_unset=True,
    openapi_extra=_AUTOCOMPLETE_PARAMETERS,
)
def autocomplete_suggestion(request: HttpRequest) -> list[AutocompleteSuggestion]:
    """
    Get autocomplete suggestions for tags, or authors with novel counts
    """
    params = parse_autocomplete_params(request.GET)
    # ``alias`` is only set when an alias matched, so exclude_unset
    # omits it exactly like the DRF serializer did.
    return [
        AutocompleteSuggestion(**entry)
        for entry in autocomplete_suggestions(
            params.search_type, params.query, params.limit
        )
    ]


@router.get(
    "novels/{slug:novel_slug}/",
    response=NovelDetail,
    operation_id="get_novel_detail",
    url_name="novel_detail_by_slug",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_LANGUAGES_PARAMETERS,
)
def novel_detail_by_slug(request: HttpRequest, novel_slug: str) -> NovelDetail:
    """
    Get details for a specific novel using its slug
    """
    languages = parse_languages_param(request.GET)
    novel = novel_detail_novel(
        novel_slug, _current_user(request), get_client_ip(request)
    )
    payload = NovelSerializer(
        novel,
        context=_context(request, languages),
        profile="detail",
    ).data
    return NovelDetail(**payload)


@router.post(
    "novels/{slug:novel_slug}/rate/",
    response=RatingSummary,
    operation_id="novels_rate_create",
    url_name="rate_novel",
    tags=["novels"],
    auth=OptionalAuth(),
    # The runtime-optional body (for the non-object replay) would
    # publish required:false; spectacular required the rating body.
    openapi_extra={"requestBody": {"required": True}},
)
def rate_novel_view(
    request: HttpRequest,
    novel_slug: str,
    payload: Annotated[
        RateNovelInputRequest,
        Body(default_factory=RateNovelInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> RatingSummary:
    """
    Rate a novel from 1-5 stars
    """
    # DRF order: body validation, then slug resolution (in the service).
    _reject_non_object_body(request)
    if "rating" not in payload.model_fields_set:
        raise DrfValidationError({"rating": ["This field is required."]})
    summary = rate_novel(
        novel_slug,
        _current_user(request),
        get_client_ip(request),
        cast(int, payload.rating),
    )
    return RatingSummary(**summary)


# Schema field for a NovelSerializer method field whose serializer
# imports novels_serializers (reading lists directly): it cannot be
# referenced from novels_serializers at module load (circular import),
# so it is attached here, where every serializer module is loaded --
# the port of the attachment the deleted DRF views module carried.
NovelSerializer.get_reading_lists = extend_schema_field(  # type: ignore[method-assign]  # reading_lists_serializers imports novels_serializers
    ReadingListSerializer(many=True)
)(NovelSerializer.get_reading_lists)
