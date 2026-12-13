from typing import cast
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import NotFound, Throttled, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from auth_app.models import CustomUser
from lncrawler_api.errors import ConflictError
from lncrawler_api.models.users_models import Friendship
from lncrawler_api.serializers.profile_serializers import FriendshipSerializer
from lncrawler_api.serializers.users_serializers import (
    ListFriendRequestsQuerySerializer,
    ListFriendsQuerySerializer,
    RespondFriendRequestInputSerializer,
    UserSerializer,
)

User = get_user_model()

MAX_PENDING_FRIEND_REQUESTS = 50
MAX_FRIENDS_PER_REQUEST = 50


def friend_user_queryset(user: CustomUser) -> QuerySet[CustomUser]:
    """Users who have an accepted friendship with ``user``."""
    return User.objects.filter(  # ty: ignore[invalid-explicit-return] -- ty resolves AUTH_USER_MODEL as AbstractBaseUser; django-stubs (mypy) resolves it to CustomUser
        Q(
            friend_requests_sent__addressee=user,
            friend_requests_sent__status=Friendship.ACCEPTED,
        )
        | Q(
            friend_requests_received__requester=user,
            friend_requests_received__status=Friendship.ACCEPTED,
        )
    ).distinct()


def _friendship_response(
    request: Request, friendship: Friendship, http_status: int = status.HTTP_200_OK
) -> Response:
    """The friendship resource (with its own ``status`` field) as a response body."""
    serializer = FriendshipSerializer(friendship, context={"request": request})
    return Response(serializer.data, status=http_status)


def _friend_users(user: CustomUser, limit: int | None = None) -> list[CustomUser]:
    friends = friend_user_queryset(user)
    if limit is not None:
        friends = friends[:limit]
    return list(friends)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_friends(request: Request) -> Response:
    """List the authenticated user's accepted friends.

    The frontend consumes a bare array (User[]), so we keep the response shape
    and cap the result via page_size instead of returning a paginated envelope.
    """
    query_serializer = ListFriendsQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
    limit: int = query_serializer.validated_data["page_size"]
    serializer = UserSerializer(
        _friend_users(cast(CustomUser, request.user), limit=limit),
        many=True,
        context={"request": request},
        profile="compact",
    )
    return Response(serializer.data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_friend_requests(request: Request) -> Response:
    """List the authenticated user's friend requests: ?type=incoming (default) or outgoing."""
    query_serializer = ListFriendRequestsQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
    direction: str = query_serializer.validated_data["type"]
    if direction == "outgoing":
        friendships = Friendship.objects.filter(
            requester=cast(CustomUser, request.user), status=Friendship.PENDING
        )
    else:
        friendships = Friendship.objects.filter(
            addressee=cast(CustomUser, request.user), status=Friendship.PENDING
        )
    friendships = friendships.select_related("requester", "addressee").order_by(
        "-created_at"
    )
    serializer = FriendshipSerializer(
        friendships, many=True, context={"request": request}
    )
    return Response(serializer.data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def send_friend_request(request: Request, username: str) -> Response:
    """Send a friend request. A pending request in the other direction is
    accepted automatically (both sides clearly want it)."""
    target = get_object_or_404(User, username=username)
    if target.pk == request.user.pk:
        raise ValidationError("You cannot add yourself.")

    try:
        with transaction.atomic():
            existing = (
                Friendship.objects.filter(
                    Q(requester=cast(CustomUser, request.user), addressee=target)
                    | Q(requester=target, addressee=cast(CustomUser, request.user))
                )
                .select_for_update()
                .first()
            )
            if existing:
                if existing.status == Friendship.ACCEPTED:
                    raise ValidationError("Already friends.")
                if existing.addressee_id == request.user.pk:
                    existing.status = Friendship.ACCEPTED
                    existing.save(update_fields=["status", "updated_at"])
                    return _friendship_response(request, existing)
                return _friendship_response(request, existing)

            pending_count = Friendship.objects.filter(
                requester=cast(CustomUser, request.user), status=Friendship.PENDING
            ).count()
            if pending_count >= MAX_PENDING_FRIEND_REQUESTS:
                raise Throttled(detail="You have too many pending friend requests.")

            friendship = Friendship.objects.create(
                requester=cast(CustomUser, request.user), addressee=target
            )
    except IntegrityError:
        # Lost a concurrent send: the other direction won the unique-pair race.
        existing = Friendship.objects.filter(
            Q(requester=cast(CustomUser, request.user), addressee=target)
            | Q(requester=target, addressee=cast(CustomUser, request.user))
        ).first()
        if existing is None:
            raise ConflictError(
                "This friend request changed concurrently, please retry."
            )
        if existing.status == Friendship.ACCEPTED:
            raise ValidationError("Already friends.")
        if existing.addressee_id == request.user.pk:
            existing.status = Friendship.ACCEPTED
            existing.save(update_fields=["status", "updated_at"])
            return _friendship_response(request, existing)
        return _friendship_response(request, existing)

    return _friendship_response(request, friendship, status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def respond_friend_request(request: Request, friendship_id: UUID) -> Response:
    """Accept or decline an incoming request. Declining deletes the request."""
    serializer = RespondFriendRequestInputSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    action: str = serializer.validated_data["action"]

    with transaction.atomic():
        friendship = get_object_or_404(
            Friendship.objects.select_for_update(),
            id=friendship_id,
            addressee=cast(CustomUser, request.user),
        )
        if friendship.status != Friendship.PENDING:
            raise ConflictError("This friend request is no longer pending.")
        if action == "accept":
            friendship.status = Friendship.ACCEPTED
            friendship.save(update_fields=["status", "updated_at"])
            return _friendship_response(request, friendship)
        friendship.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def remove_friend(request: Request, username: str) -> Response:
    """Unfriend someone, or cancel an outgoing request."""
    target = get_object_or_404(User, username=username)
    friendships = Friendship.objects.filter(
        Q(requester=cast(CustomUser, request.user), addressee=target)
        | Q(requester=target, addressee=cast(CustomUser, request.user))
    )
    deleted, _ = friendships.delete()
    if not deleted:
        raise NotFound("No friendship found.")
    return Response(status=status.HTTP_204_NO_CONTENT)
