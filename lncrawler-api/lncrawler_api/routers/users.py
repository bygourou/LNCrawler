"""User search as a Django Ninja operation.

Ported from DRF (``views/users_views.py:search_users``) so no part of
the resource is split across frameworks; the public-profile
operations will join this router later. Operation id, tag, url name,
description and response shape are pinned to the DRF original (see
``tests/test_users_search.py`` for the characterization); the
operation is protected (the NinjaAPI default), exactly like DRF's
``IsAuthenticated``.
"""

from typing import cast

from django.http import HttpRequest
from ninja import Router
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import request_user
from auth_app.models import CustomUser
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.schemas.users import SEARCH_USERS_PARAMETERS
from lncrawler_api.utils.media_utils import absolute_media_url

router = Router()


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


def _search_query(request: HttpRequest) -> str:
    """The ``q`` query param as ``SearchUsersQuerySerializer`` read it.

    ``QueryDict.get`` (the last of repeated values wins) with the
    ``""`` default for a missing parameter; DRF's ``CharField`` then
    trims whitespace, allows blank, and rejects NUL characters, and
    the serializer's ``validate_q`` requires at least two characters
    on a non-blank value.
    """
    value = request.GET.get("q", "").strip()
    if "\x00" in value:
        raise DrfValidationError({"q": ["Null characters are not allowed."]})
    if value and len(value) < 2:
        raise DrfValidationError({"q": ["q must be at least 2 characters."]})
    return value


@router.get(
    "users/search/",
    response=list[UserCompact],
    operation_id="users_search_list",
    url_name="search_users",
    tags=["users"],
    openapi_extra=SEARCH_USERS_PARAMETERS,
)
def search_users(request: HttpRequest) -> list[UserCompact]:
    """Search users by username (case-insensitive), for adding list collaborators."""
    query = _search_query(request)
    if len(query) < 2:
        return []
    users = (
        CustomUser.objects.filter(username__icontains=query, discoverable=True)
        .exclude(pk=_user(request).pk)
        .order_by("username")[:20]
    )
    return [_user_compact(user, request) for user in users]
