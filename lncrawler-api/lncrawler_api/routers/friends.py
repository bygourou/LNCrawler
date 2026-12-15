"""Friends (list, requests, send/respond/remove) as Django Ninja operations.

Ported wholesale from DRF (``views/friends_views.py``) so no part of
the resource is split across frameworks. Operation ids, tags, url
names, descriptions, response shapes and error bodies are pinned to
the DRF originals; see ``api_project.ninja_api`` for the shared
auth/error glue and ``lncrawler_api.pagination`` for the shared
envelope. All five operations are protected (the NinjaAPI default),
exactly like DRF's ``IsAuthenticated``. The transitions themselves
live in ``lncrawler_api.services.friends``.

``page``/``page_size``/``type`` are declared for the schema only (see
``paginate_items``): Ninja must not validate them, or pydantic would
rewrite the strict 400 texts the shared paginator and the old
``ListFriendRequestsQuerySerializer`` ChoiceField own. Types and
descriptions match the old spectacular parameters exactly.
"""

from typing import cast
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Router
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import request_user
from auth_app.models import CustomUser
from lncrawler_api.models.users_models import Friendship as FriendshipModel
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.schemas.friends import (
    Friendship,
    FriendshipPage,
    FriendshipStatusEnum,
    RespondFriendRequestInputRequest,
    UserCompactPage,
)
from lncrawler_api.services.friends import (
    friend_requests_queryset,
    friend_user_queryset,
    remove_friend,
    respond_friend_request,
    send_friend_request,
)
from lncrawler_api.utils.media_utils import absolute_media_url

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

_REQUESTS_PARAMETERS = {
    "parameters": [
        *_PAGE_PARAMETERS["parameters"],
        {
            "in": "query",
            "name": "type",
            "schema": {
                "enum": ["incoming", "outgoing"],
                "type": "string",
                "default": "incoming",
                "minLength": 1,
            },
            "description": "* `incoming` - incoming\n* `outgoing` - outgoing",
        },
    ]
}


def _user(request: HttpRequest) -> CustomUser:
    # request_user reads Ninja's auth result (request.auth), not
    # request.user: with token auth, request.user stays anonymous.
    return cast(CustomUser, request_user(request))


def _user_compact(user: CustomUser, request: HttpRequest) -> UserCompact:
    pic = user.profile_pic
    return UserCompact(
        id=user.id,
        username=user.username,
        profile_pic=absolute_media_url(pic.url if pic else None, {"request": request}),
    )


def _friendship(friendship: FriendshipModel, request: HttpRequest) -> Friendship:
    return Friendship(
        id=friendship.id,
        requester=_user_compact(friendship.requester, request),
        addressee=_user_compact(friendship.addressee, request),
        status=FriendshipStatusEnum(friendship.status),
        created_at=friendship.created_at,
    )


def _request_direction(request: HttpRequest) -> str:
    """The ``type`` query param: incoming (default) or outgoing.

    Mirrors the old ``ListFriendRequestsQuerySerializer`` ChoiceField:
    a missing or blank value falls back to the default, the last of
    repeated values wins (``QueryDict.get``), anything else is the
    ChoiceField's invalid-choice 400.
    """
    raw = request.GET.get("type")
    if raw is None or raw == "":
        return "incoming"
    if raw not in ("incoming", "outgoing"):
        raise DrfValidationError({"type": [f'"{raw}" is not a valid choice.']})
    return raw


@router.get(
    "friends/",
    response=UserCompactPage,
    operation_id="friends_retrieve",
    url_name="list_friends",
    tags=["friends"],
    openapi_extra=_PAGE_PARAMETERS,
)
def list_friends(request: HttpRequest) -> Page[UserCompact]:
    """List the authenticated user's accepted friends, paginated."""
    friends = friend_user_queryset(_user(request)).order_by("username")
    page = paginate_items(request, friends, page_size=50, max_page_size=50)
    return page.to_page(
        UserCompactPage,
        results=[_user_compact(user, request) for user in page.items],
    )


@router.get(
    "friends/requests/",
    response=FriendshipPage,
    operation_id="friends_requests_retrieve",
    url_name="list_friend_requests",
    tags=["friends"],
    openapi_extra=_REQUESTS_PARAMETERS,
)
def list_friend_requests(request: HttpRequest) -> Page[Friendship]:
    """List the authenticated user's friend requests: ?type=incoming (default) or outgoing."""
    friendships: QuerySet[FriendshipModel] = friend_requests_queryset(
        _user(request), _request_direction(request)
    )
    page = paginate_items(request, friendships, page_size=20, max_page_size=100)
    return page.to_page(
        FriendshipPage,
        results=[_friendship(friendship, request) for friendship in page.items],
    )


@router.post(
    "friends/requests/{str:username}/send/",
    response={200: Friendship, 201: Friendship},
    operation_id="friends_requests_send_create",
    url_name="send_friend_request",
    tags=["friends"],
)
def send_friend_request_view(
    request: HttpRequest, username: str
) -> tuple[int, Friendship]:
    """Send a friend request. A pending request in the other direction is
    accepted automatically (both sides clearly want it)."""
    friendship, status = send_friend_request(_user(request), username)
    return status, _friendship(friendship, request)


@router.post(
    "friends/requests/{uuid:friendship_id}/respond/",
    response={200: Friendship, 204: None},
    operation_id="friends_requests_respond_create",
    url_name="respond_friend_request",
    tags=["friends"],
)
def respond_friend_request_view(
    request: HttpRequest, friendship_id: UUID, payload: RespondFriendRequestInputRequest
) -> tuple[int, Friendship | None]:
    """Accept or decline an incoming request. Declining deletes the request."""
    friendship = respond_friend_request(
        _user(request), friendship_id, payload.action.value
    )
    if friendship is None:
        return 204, None
    return 200, _friendship(friendship, request)


@router.delete(
    "friends/{str:username}/remove/",
    response={204: None},
    operation_id="friends_remove_destroy",
    url_name="remove_friend",
    tags=["friends"],
)
def remove_friend_view(request: HttpRequest, username: str) -> tuple[int, None]:
    """Unfriend someone, or cancel an outgoing request."""
    remove_friend(_user(request), username)
    return 204, None
