"""Public profiles as Django Ninja operations.

Ported wholesale from DRF (``views/profile_views.py`` plus the public
profile of ``UserSerializer``) so no part of these resources is split
across frameworks. Operation ids, tags, url names, descriptions,
response shapes and error bodies are pinned to the DRF originals; see
``api_project.ninja_api`` for the shared auth/error glue and
``lncrawler_api.pagination`` for the shared envelope. The logic lives
in ``lncrawler_api.services.profiles``; the embedded domains are reused
as-is: the library spans ``services.library.library_page_data`` (the
owner's list and its public mirror build the identical payload, the
mirror simply never carries progress), reviews and reading lists render
through their routers' card mappers, profile comments load reply trees
through ``services.comments`` like the thread views, and pinned/recent
novels still come from the DRF ``NovelSerializer`` (card profile),
carried by the pass-through stub in ``schemas.auth``.

Auth: the GETs are optional-auth operations (DRF's ``AllowAny`` with
the requesting user read opportunistically for the privacy checks, a
present-but-invalid token still 401s); each tab then applies
``privacy.can_view`` by hand with the DRF 403 texts, exactly as the DRF
views did. Pinning is protected (the NinjaAPI default), exactly like
DRF's ``IsAuthenticated``.

``page``/``page_size`` and the library query params are declared for
the schema only (see ``paginate_items``): Ninja must not validate them,
or pydantic would rewrite the strict 400 texts the shared paginator and
``services.library.parse_library_query`` own.
"""

from typing import Any, cast
from uuid import UUID

from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from ninja import Router

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.models.comments_models import Comment as CommentModel
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.privacy import can_view
from lncrawler_api.routers.reading_lists import _card as _reading_list_card
from lncrawler_api.routers.reviews import _review as _review_detail
from lncrawler_api.schemas.auth import NovelCard, SocialLinks
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.schemas.friends import UserCompactPage
from lncrawler_api.schemas.library import NovelLibrary
from lncrawler_api.schemas.profiles import (
    CurrentlyReading,
    NovelLibraryLibraryExtrasPage,
    ProfileCommentProfile,
    ProfileCommentProfilePage,
    ProfilePinnedNovel,
    RecentRead,
    TopGenre,
    UserPublic,
)
from lncrawler_api.schemas.reading_lists import ReadingListCardPage
from lncrawler_api.schemas.reviews import ReviewDetailPage
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.services.auth import pinned_novel_list
from lncrawler_api.services.friends import friend_user_queryset
from lncrawler_api.services.library import library_page_data, parse_library_query
from lncrawler_api.services.profiles import (
    ProfileCommentRoots,
    friend_count,
    friendship_id,
    friendship_status,
    get_owner,
    pin_novel,
    profile_comments_queryset,
    profile_reading_lists_queryset,
    profile_reviews_queryset,
    profile_stats,
    recent_histories,
    social_links,
    top_genres,
    unpin_novel,
    visibility_map,
)
from lncrawler_api.utils.ip_utils import get_client_ip
from lncrawler_api.utils.media_utils import absolute_media_url
from lncrawler_api.utils.responses import forbidden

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

# The old LibraryQuerySerializer parameters, exactly as spectacular
# published them (folder/search/sort defaults, languages as an array).
_LIBRARY_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "folder",
            "schema": {"type": "string", "minLength": 1, "default": "all"},
        },
        {
            "in": "query",
            "name": "languages",
            "schema": {"type": "array", "items": {"type": "string"}},
        },
        *_PAGE_PARAMETERS["parameters"],
        {
            "in": "query",
            "name": "search",
            "schema": {"type": "string", "default": ""},
        },
        {
            "in": "query",
            "name": "sort",
            "schema": {
                "enum": ["custom", "title", "date_added", "rating"],
                "type": "string",
                "default": "custom",
                "minLength": 1,
            },
            "description": "* `custom` - custom\n* `title` - title\n* `date_added` - date_added\n* `rating` - rating",
        },
    ]
}


def _user(request: HttpRequest) -> CustomUser:
    # request_user reads Ninja's auth result (request.auth), not
    # request.user: with token auth, request.user stays anonymous.
    return cast(CustomUser, request_user(request))


def _current_user(request: HttpRequest) -> CustomUser | None:
    """The authenticated user, or None for an anonymous request."""
    return cast("CustomUser | None", request_user(request))


class _ViewerRequest:
    """The real request with ``user`` swapped for the viewer (token-safe).

    The still-DRF ``NovelSerializer`` reads its viewer off the context
    request's ``user``; Ninja's ``request.user`` only knows the session,
    so token viewers are swapped in the same way ``routers.auth`` does.
    Anonymous becomes ``AnonymousUser``, as DRF handed serializers.
    """

    def __init__(self, request: HttpRequest, user: Any) -> None:
        self._request = request
        self.user = user if user is not None else AnonymousUser()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._request, name)


def _user_compact(user: CustomUser, request: HttpRequest) -> UserCompact:
    pic = user.profile_pic
    return UserCompact(
        id=user.id,
        username=user.username,
        profile_pic=absolute_media_url(pic.url if pic else None, {"request": request}),
    )


def _novel_card(novel: Any, context: dict[str, Any]) -> NovelCard:
    return NovelCard(**NovelSerializer(novel, context=context).data)


def _currently_reading(history: Any, context: dict[str, Any]) -> CurrentlyReading:
    source = history.source
    return CurrentlyReading(
        novel=_novel_card(history.novel, context),
        last_read_at=history.last_read_at,
        current_chapter=(
            history.current_chapter.chapter_id if history.current_chapter else None
        ),
        position=history.position,
        source_slug=source.source_slug if source else None,
    )


def _recent_read(history: Any, context: dict[str, Any]) -> RecentRead:
    return RecentRead(
        novel=_novel_card(history.novel, context),
        last_read_at=history.last_read_at,
        current_chapter=(
            history.current_chapter.chapter_id if history.current_chapter else None
        ),
        position=history.position,
    )


@router.get(
    "users/profile/{str:username}/",
    response=UserPublic,
    operation_id="users_profile_retrieve",
    url_name="user_public_profile",
    tags=["users"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def user_public_profile(request: HttpRequest, username: str) -> UserPublic:
    """Public profile header for a user (bio, banner, socials, pinned novels,
    plus stats/genres/recent reads when visibility allows)."""
    owner = get_owner(username)
    viewer = _current_user(request)
    context = {"request": _ViewerRequest(request, viewer)}

    links = social_links(owner)
    histories = (
        recent_histories(owner, viewer)
        if can_view(viewer, owner, "reading_history")
        else None
    )
    pic = owner.profile_pic
    banner = owner.banner
    genre_rows = top_genres(viewer, owner)
    return UserPublic(
        id=owner.id,
        username=owner.username,
        profile_pic=absolute_media_url(pic.url if pic else None, context),
        banner=absolute_media_url(banner.url if banner else None, context),
        bio=owner.bio,
        date_joined=owner.date_joined,
        social_links=SocialLinks(**links) if links is not None else None,
        friendship_status=friendship_status(viewer, owner),
        friendship_id=friendship_id(viewer, owner),
        friend_count=friend_count(viewer, owner),
        visibility=visibility_map(viewer, owner),
        pinned_novels=[
            _novel_card(novel, context) for novel in pinned_novel_list(owner, viewer)
        ],
        stats=profile_stats(viewer, owner),
        currently_reading=(
            _currently_reading(histories[0], context) if histories else None
        ),
        top_genres=(
            [TopGenre(**genre) for genre in genre_rows]
            if genre_rows is not None
            else None
        ),
        recent_reads=(
            [_recent_read(history, context) for history in histories]
            if histories is not None
            else None
        ),
    )


def _folder(folder: Any) -> dict[str, Any]:
    return {
        "id": folder.id,
        "name": folder.name,
        "count": int(getattr(folder, "count", 0) or 0),
    }


@router.get(
    "users/profile/{str:username}/library/",
    response=NovelLibraryLibraryExtrasPage,
    operation_id="users_profile_library_retrieve",
    url_name="user_library",
    tags=["users"],
    auth=OptionalAuth(),
    exclude_unset=True,
    openapi_extra=_LIBRARY_PARAMETERS,
)
def user_library(request: HttpRequest, username: str) -> Page[NovelLibrary]:
    owner = get_owner(username)
    viewer = _current_user(request)
    if not can_view(viewer, owner, "library"):
        forbidden("This user's library is private.")
    query = parse_library_query(request.GET)
    # The public mirror never carries reading progress, not even for its owner.
    data = library_page_data(
        owner,
        viewer,
        query,
        show_ratings=can_view(viewer, owner, "library_ratings"),
        with_progress=False,
    )
    page = paginate_items(
        request,
        data.novels,
        page_size=24,
        max_page_size=100,
        unpaginated=data.sort == "custom",
    )
    results = [
        NovelLibrary(
            **NovelSerializer(
                novel,
                profile="library",
                context={
                    "request": request,
                    "show_notes": can_view(viewer, owner, "library_notes"),
                    "show_ratings": can_view(viewer, owner, "library_ratings"),
                },
            ).data
        )
        for novel in page.items
    ]
    return page.to_page(
        NovelLibraryLibraryExtrasPage,
        results=results,
        extras={
            "folders": [_folder(folder) for folder in data.folders],
            "sort": data.sort,
        },
    )


@router.get(
    "users/profile/{str:username}/reviews/",
    response=ReviewDetailPage,
    operation_id="users_profile_reviews_retrieve",
    url_name="profile_user_reviews",
    tags=["users"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def user_reviews(request: HttpRequest, username: str) -> Page[Any]:
    owner = get_owner(username)
    viewer = _current_user(request)
    if not can_view(viewer, owner, "reviews"):
        forbidden("This user's reviews are private.")
    page = paginate_items(
        request,
        profile_reviews_queryset(owner, viewer),
        page_size=20,
        max_page_size=50,
    )
    ip_address = get_client_ip(request)
    return page.to_page(
        ReviewDetailPage,
        results=[
            _review_detail(review, request, viewer, ip_address) for review in page.items
        ],
    )


def _target_fields(
    comment: CommentModel,
) -> tuple[str | None, str | None, str | None, str | None, str | None, int | None]:
    """The profile target labels of a comment, mirroring the DRF serializer."""
    if comment.novel_id and comment.novel is not None:
        novel = comment.novel
        histories = getattr(novel, "viewer_histories", None)
        if histories and histories[0].source.title:
            title: str | None = histories[0].source.title
        else:
            title = str(novel)
        return "novel", title, novel.slug, novel.slug, None, None
    if comment.chapter_id and comment.chapter is not None:
        chapter = comment.chapter
        source = chapter.novel_from_source
        return (
            "chapter",
            chapter.display_title,
            None,
            source.novel.slug,
            source.source_slug,
            chapter.chapter_id,
        )
    return None, None, None, None, None, None


def _profile_comment(
    comment: CommentModel,
    request: HttpRequest,
    children: dict[UUID | None, list[CommentModel]],
    user_votes: dict[UUID, str],
) -> ProfileCommentProfile:
    """Shape one profile comment, replies nested recursively."""
    user = comment.user
    (
        target_type,
        target_title,
        target_slug,
        target_novel_slug,
        target_source_slug,
        target_chapter_number,
    ) = _target_fields(comment)
    return ProfileCommentProfile(
        id=comment.id,
        author_name=comment.author_name,
        message=comment.message,
        contains_spoiler=comment.contains_spoiler,
        created_at=comment.created_at,
        upvotes=comment.upvotes,
        downvotes=comment.downvotes,
        vote_score=comment.vote_score,
        user=_user_compact(user, request) if user is not None else None,
        replies=[
            _profile_comment(reply, request, children, user_votes)
            for reply in children.get(comment.id, [])
        ],
        user_vote=user_votes.get(comment.id),
        target_type=target_type,
        target_title=target_title,
        target_slug=target_slug,
        target_novel_slug=target_novel_slug,
        target_source_slug=target_source_slug,
        target_chapter_number=target_chapter_number,
    )


@router.get(
    "users/profile/{str:username}/comments/",
    response=ProfileCommentProfilePage,
    operation_id="users_profile_comments_retrieve",
    url_name="profile_user_comments",
    tags=["users"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def user_comments(request: HttpRequest, username: str) -> Page[ProfileCommentProfile]:
    owner = get_owner(username)
    viewer = _current_user(request)
    if not can_view(viewer, owner, "comments"):
        forbidden("This user's comments are private.")
    children: dict[UUID | None, list[CommentModel]] = {}
    user_votes: dict[UUID, str] = {}
    page = paginate_items(
        request,
        ProfileCommentRoots(
            profile_comments_queryset(owner, viewer), viewer, children, user_votes
        ),
        page_size=20,
        max_page_size=100,
    )
    return page.to_page(
        ProfileCommentProfilePage,
        results=[
            _profile_comment(comment, request, children, user_votes)
            for comment in page.items
        ],
    )


@router.get(
    "users/profile/{str:username}/reading-lists/",
    response=ReadingListCardPage,
    operation_id="users_profile_reading_lists_retrieve",
    url_name="profile_user_reading_lists",
    tags=["users"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def user_reading_lists(request: HttpRequest, username: str) -> Page[Any]:
    owner = get_owner(username)
    viewer = _current_user(request)
    is_owner = viewer is not None and viewer.pk == owner.pk
    if not is_owner and not can_view(viewer, owner, "reading_lists"):
        forbidden("This user's reading lists are private.")
    page = paginate_items(
        request,
        profile_reading_lists_queryset(owner, viewer),
        page_size=20,
        max_page_size=100,
    )
    return page.to_page(
        ReadingListCardPage,
        results=[
            _reading_list_card(reading_list, viewer, request)
            for reading_list in page.items
        ],
    )


@router.get(
    "users/profile/{str:username}/friends/",
    response=UserCompactPage,
    operation_id="users_profile_friends_retrieve",
    url_name="user_friends",
    tags=["users"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def user_friends(request: HttpRequest, username: str) -> Page[UserCompact]:
    owner = get_owner(username)
    viewer = _current_user(request)
    if not can_view(viewer, owner, "friends"):
        forbidden("This user's friends are private.")
    friends = friend_user_queryset(owner).order_by("username")
    page = paginate_items(request, friends, page_size=20, max_page_size=100)
    return page.to_page(
        UserCompactPage,
        results=[_user_compact(user, request) for user in page.items],
    )


@router.post(
    "users/profile/pinned/{uuid:novel_id}/",
    response={200: ProfilePinnedNovel, 201: ProfilePinnedNovel},
    operation_id="users_profile_pinned_create",
    url_name="pinned_novel",
    tags=["users"],
)
def create_pinned_novel(
    request: HttpRequest, novel_id: UUID
) -> tuple[int, ProfilePinnedNovel]:
    """Pin or unpin a novel on the authenticated user's own profile."""
    pin, created = pin_novel(_user(request), novel_id)
    return (201 if created else 200), ProfilePinnedNovel(
        id=pin.id,
        novel=pin.novel_id,
        position=pin.position,
        created_at=pin.created_at,
    )


@router.delete(
    "users/profile/pinned/{uuid:novel_id}/",
    response={204: None},
    operation_id="users_profile_pinned_destroy",
    url_name="pinned_novel",
    tags=["users"],
)
def destroy_pinned_novel(request: HttpRequest, novel_id: UUID) -> tuple[int, None]:
    """Pin or unpin a novel on the authenticated user's own profile."""
    unpin_novel(_user(request), novel_id)
    return 204, None
