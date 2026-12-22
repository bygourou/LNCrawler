"""Novels catalogue (list, detail, rate, autocomplete, home, search).

Ported wholesale from DRF (``views/novels_views.py``) so no part of
the resource is split across frameworks. Operation ids, tags, url
names, descriptions, response shapes and error bodies are pinned to
the DRF originals; see ``api_project.ninja_api`` for the shared
auth/error glue and ``lncrawler_api.pagination`` for the shared
envelope. Query construction, the search ranking arithmetic and the
home rankings live in ``lncrawler_api.services.novels``; query-string
validation replays the old DRF input serializers there.

The payloads are built by ``lncrawler_api.payloads.novels.NovelPayload`` (card and
detail profiles) and carried unchanged by the pass-through stubs in
``schemas.novels``/``schemas.reading_lists``, exactly as the
reading-lists port carries its item novels. Shaping runs through one
``many=True`` call per section/page, as the DRF views did, so the
prefetch caches and the home query count are preserved.

Auth: every operation is optional-auth (DRF's ``AllowAny`` with the
requesting user read opportunistically for viewer fields -- bookmarks,
reading history, the anonymous-IP rating, the adult default; a
present-but-invalid token still 401s, session writes still get the
CSRF check). The payload builders read the viewer off the context
request, so they get a shim whose ``user`` is the Ninja auth result
(token users included), never ``request.user`` alone.

Every query parameter is declared as a ``Query[...]`` schema (see
``schemas.novels`` and ``paginate_items`` for ``PageQuery``), so Ninja
validates it before the view runs.
"""

from typing import Annotated, Any, cast

from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from ninja import Body, Query, Router

from api_project.ninja_api import OptionalAuth, reject_non_object_body, request_user
from auth_app.models import CustomUser
from lncrawler_api.api_errors import ValidationError
from lncrawler_api.pagination import Page, PageQuery, paginate_items
from lncrawler_api.payloads.novels import NovelPayload
from lncrawler_api.payloads.reviews import ReviewPayload
from lncrawler_api.payloads.sources import NovelSourcePayload
from lncrawler_api.schemas.novels import (
    AutocompleteQuery,
    AutocompleteSuggestion,
    HomePage,
    LanguagesQuery,
    NovelCardPage,
    NovelCardSearchNovelsExtrasPage,
    NovelDetail,
    RateNovelInputRequest,
    RatingSummary,
    ReviewCard,
    SearchNovelsFilters,
    SearchNovelsQuery,
)
from lncrawler_api.schemas.reading_lists import NovelCard, NovelSourceCard
from lncrawler_api.services.novels import (
    autocomplete_suggestions,
    home_sections,
    list_novels_queryset,
    novel_detail_novel,
    rate_novel,
    resolve_search_params,
    search_novels_queryset,
)
from lncrawler_api.utils.ip_utils import get_client_ip

router = Router()


class _ViewerRequest:
    """The real request with ``user`` swapped for the serializer viewer.

    The payload builders read the viewer (and the client IP) off the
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
        for payload in NovelPayload(context=context).build_many(novels)
    ]


@router.get(
    "novels/",
    response=NovelCardPage,
    operation_id="list_novels",
    url_name="list_novels",
    tags=["novels"],
    auth=OptionalAuth(),
)
def list_novels(request: HttpRequest, paging: Query[PageQuery]) -> Page[NovelCard]:
    """
    List all novels with pagination
    """
    novels, total_count = list_novels_queryset(_current_user(request))
    page = paginate_items(
        request,
        novels,
        paging=paging,
        page_size=20,
        max_page_size=50,
        count=total_count,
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
)
def home_page(request: HttpRequest, params: Query[LanguagesQuery]) -> HomePage:
    """
    Get all data needed for the home page in a single request.

    When the ``languages`` query parameter is present (and non-empty) every
    section is restricted to novels available in those content languages; the
    rankings merge the selected languages together. The frontend omits the
    parameter when the user disabled language segregation.
    """
    # Selected content languages (empty list = no segregation)
    languages = params.languages
    sections = home_sections(_current_user(request), languages)
    context = _context(request, languages)
    return HomePage(
        top_novels=_novel_cards(sections.top_novels, context),
        trending_novels=_novel_cards(sections.trending_novels, context),
        top_rated_novels=_novel_cards(sections.top_rated_novels, context),
        recently_added=_novel_cards(sections.recently_added, context),
        recently_updated=[
            NovelSourceCard(**payload)
            for payload in NovelSourcePayload(
                context=context, profile="card"
            ).build_many(sections.recently_updated)
        ],
        recent_reviews=[
            ReviewCard(**payload)
            for payload in ReviewPayload(profile="card", context=context).build_many(
                sections.recent_reviews
            )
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
)
def search_novels(
    request: HttpRequest,
    params: Query[SearchNovelsQuery],
    paging: Query[PageQuery],
) -> Page[NovelCard]:
    """
    Search novels with various filters
    """
    viewer = _current_user(request)
    search = resolve_search_params(params, viewer)
    novels, total_count, hidden_adult = search_novels_queryset(search, viewer)
    page = paginate_items(
        request,
        novels,
        paging=paging,
        page_size=20,
        max_page_size=50,
        count=total_count,
    )
    return page.to_page(
        NovelCardSearchNovelsExtrasPage,
        results=_novel_cards(page.items, _context(request, search.languages)),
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
)
def autocomplete_suggestion(
    request: HttpRequest, params: Query[AutocompleteQuery]
) -> list[AutocompleteSuggestion]:
    """
    Get autocomplete suggestions for tags, or authors with novel counts
    """
    # ``alias`` is only set when an alias matched, so exclude_unset
    # omits it exactly like the DRF serializer did.
    return [
        AutocompleteSuggestion(**entry)
        for entry in autocomplete_suggestions(params.type, params.query, params.limit)
    ]


@router.get(
    "novels/{slug:novel_slug}/",
    response=NovelDetail,
    operation_id="get_novel_detail",
    url_name="novel_detail_by_slug",
    tags=["novels"],
    auth=OptionalAuth(),
)
def novel_detail_by_slug(
    request: HttpRequest, novel_slug: str, params: Query[LanguagesQuery]
) -> NovelDetail:
    """
    Get details for a specific novel using its slug
    """
    languages = params.languages
    novel = novel_detail_novel(
        novel_slug, _current_user(request), get_client_ip(request)
    )
    payload = NovelPayload(
        context=_context(request, languages),
        profile="detail",
    ).build(novel)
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
    reject_non_object_body(request)
    if "rating" not in payload.model_fields_set:
        raise ValidationError({"rating": ["This field is required."]})
    summary = rate_novel(
        novel_slug,
        _current_user(request),
        get_client_ip(request),
        cast(int, payload.rating),
    )
    return RatingSummary(**summary)
