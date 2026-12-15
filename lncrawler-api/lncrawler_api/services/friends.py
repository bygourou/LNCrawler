"""Friend-graph queries and friendship transitions.

Shared by the friends router (the ``/friends/`` operations) and public
profiles (``friend_user_queryset``). Error bodies and status codes are
the DRF originals': ``ValidationError``/``Throttled``/``NotFound`` from
DRF and ``ConflictError`` from the domain errors, all rendered by the
handlers in ``api_project.ninja_api``.
"""

from uuid import UUID

from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import NotFound, Throttled
from rest_framework.exceptions import ValidationError as DrfValidationError

from auth_app.models import CustomUser
from lncrawler_api.errors import ConflictError
from lncrawler_api.models.users_models import Friendship

__all__ = [
    "MAX_PENDING_FRIEND_REQUESTS",
    "friend_requests_queryset",
    "friend_user_queryset",
    "remove_friend",
    "respond_friend_request",
    "send_friend_request",
]

User = get_user_model()

MAX_PENDING_FRIEND_REQUESTS = 50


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


def friend_requests_queryset(user: CustomUser, direction: str) -> QuerySet[Friendship]:
    """The user's pending requests, newest first: incoming (default) or outgoing."""
    if direction == "outgoing":
        friendships = Friendship.objects.filter(
            requester=user, status=Friendship.PENDING
        )
    else:
        friendships = Friendship.objects.filter(
            addressee=user, status=Friendship.PENDING
        )
    return friendships.select_related("requester", "addressee").order_by("-created_at")


def _between(user: CustomUser, target: AbstractBaseUser) -> Q:
    """Either direction of a friendship between the two users."""
    return Q(requester=user, addressee=target) | Q(requester=target, addressee=user)


def _with_users(friendship: Friendship) -> Friendship:
    """The friendship reloaded with its parties, for the response.

    The locking queries below take no ``select_related`` (with
    ``select_for_update`` that would lock the user rows too), so the
    row is re-fetched here, still inside the transaction, in one
    query instead of two lazy loads.
    """
    return Friendship.objects.select_related("requester", "addressee").get(
        pk=friendship.pk
    )


def _resolve_existing(existing: Friendship, user: CustomUser) -> Friendship:
    """The outcome when a friendship already exists for a send.

    Already friends is a validation error; a pending request addressed
    to the sender is accepted (both sides clearly want it); our own
    pending request is returned unchanged.
    """
    if existing.status == Friendship.ACCEPTED:
        raise DrfValidationError("Already friends.")
    if existing.addressee_id == user.pk:
        existing.status = Friendship.ACCEPTED
        existing.save(update_fields=["status", "updated_at"])
    return existing


def send_friend_request(user: CustomUser, username: str) -> tuple[Friendship, int]:
    """Send a friend request; returns the friendship and HTTP status (200 or 201)."""
    target = get_object_or_404(User, username=username)
    if target.pk == user.pk:
        raise DrfValidationError("You cannot add yourself.")

    try:
        with transaction.atomic():
            existing = (
                Friendship.objects.filter(_between(user, target))
                .select_for_update(of=("self",))
                .first()
            )
            if existing:
                return _with_users(_resolve_existing(existing, user)), 200

            pending_count = Friendship.objects.filter(
                requester=user, status=Friendship.PENDING
            ).count()
            if pending_count >= MAX_PENDING_FRIEND_REQUESTS:
                raise Throttled(detail="You have too many pending friend requests.")

            friendship = Friendship.objects.create(requester=user, addressee=target)
    except IntegrityError:
        # Lost a concurrent send: the other direction won the unique-pair race.
        existing = (
            Friendship.objects.filter(_between(user, target))
            .select_related("requester", "addressee")
            .first()
        )
        if existing is None:
            raise ConflictError(
                "This friend request changed concurrently, please retry."
            ) from None
        return _resolve_existing(existing, user), 200

    return friendship, 201


def respond_friend_request(
    user: CustomUser, friendship_id: UUID, action: str
) -> Friendship | None:
    """Accept or decline an incoming request; ``None`` when declined (deleted)."""
    with transaction.atomic():
        friendship = get_object_or_404(
            Friendship.objects.select_for_update(of=("self",)),
            id=friendship_id,
            addressee=user,
        )
        if friendship.status != Friendship.PENDING:
            raise ConflictError("This friend request is no longer pending.")
        if action == "accept":
            friendship.status = Friendship.ACCEPTED
            friendship.save(update_fields=["status", "updated_at"])
            return _with_users(friendship)
        friendship.delete()
        return None


def remove_friend(user: CustomUser, username: str) -> None:
    """Unfriend someone, or cancel an outgoing request."""
    target = get_object_or_404(User, username=username)
    deleted, _ = Friendship.objects.filter(_between(user, target)).delete()
    if not deleted:
        raise NotFound("No friendship found.")
