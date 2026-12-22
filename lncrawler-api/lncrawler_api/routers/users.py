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
from ninja import Query, Router

from api_project.ninja_api import request_user
from auth_app.models import CustomUser
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.schemas.users import UserSearchQuery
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


@router.get(
    "users/search/",
    response=list[UserCompact],
    operation_id="users_search_list",
    url_name="search_users",
    tags=["users"],
)
def search_users(
    request: HttpRequest, params: Query[UserSearchQuery]
) -> list[UserCompact]:
    """Search users by username (case-insensitive), for adding list collaborators."""
    query = params.q
    if len(query) < 2:
        return []
    users = (
        CustomUser.objects.filter(username__icontains=query, discoverable=True)
        .exclude(pk=_user(request).pk)
        .order_by("username")[:20]
    )
    return [_user_compact(user, request) for user in users]
