from functools import partial
from typing import Any, cast
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from auth_app.models import CustomUser
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.models.reviews_models import Review
from lncrawler_api.models.users_models import ProfilePinnedNovel
from lncrawler_api.privacy import can_view
from lncrawler_api.serializers.comments_serializers import CommentSerializer
from lncrawler_api.serializers.profile_serializers import (
    ProfileCommentsPageSerializer,
    ProfilePinnedNovelSerializer,
)
from lncrawler_api.serializers.reading_lists_serializers import ReadingListSerializer
from lncrawler_api.serializers.reviews_serializers import ReviewSerializer
from lncrawler_api.serializers.users_serializers import UserSerializer
from lncrawler_api.utils.pagination import paginate, paginated_reviews_response
from lncrawler_api.utils.pagination import paginated_response as _paginated_response
from lncrawler_api.utils.query_helpers import adult_allowed, exclude_adult
from lncrawler_api.utils.responses import forbidden as _forbidden
from lncrawler_api.views.comments_views import _load_replies, viewer_votes

User = get_user_model()

MAX_PINNED_NOVELS = 6

COMMENTS_PAGE_SIZE = 20
COMMENTS_MAX_PAGE_SIZE = 100
# What CommentSerializer reads off a profile comment and each of its replies:
# the author and the comment's target (novel or chapter).
COMMENT_SELECT_RELATED = (
    "user",
    "novel__canonical_source",
    "chapter__novel_from_source__novel",
)


def _target(username: str) -> CustomUser:
    return get_object_or_404(User, username=username)  # ty: ignore[invalid-explicit-return] -- ty resolves AUTH_USER_MODEL as AbstractBaseUser; django-stubs (mypy) resolves it to CustomUser


def _comment_title_prefetches(viewer: Any) -> list[Any]:
    """What CommentSerializer.get_target_title needs for novel comments, in
    bulk: the viewer's reading history (its source title wins, like on novel cards).
    The novel's canonical source is selected by the caller.

    Used for the page's comments and for every reply level ``user_comments``
    loads under them, so the title lookup stays flat for replies too. Do not
    add ``'replies'`` here: the serializer reads replies from the
    ``comment_children`` map ``user_comments`` passes, so a prefetched
    ``replies`` would never be read — dead weight on every request."""
    from lncrawler_api.models import ReadingHistory

    prefetches: list[Any] = []
    if viewer.is_authenticated:
        prefetches.append(
            Prefetch(
                "novel__reading_histories",
                queryset=ReadingHistory.objects.filter(
                    user=cast(CustomUser, viewer)
                ).select_related("source"),
                to_attr="viewer_histories",
            )
        )
    return prefetches


@api_view(["GET"])
def user_public_profile(request: Request, username: str) -> Response:
    """Public profile header for a user (bio, banner, socials, pinned novels,
    plus stats/genres/recent reads when visibility allows)."""
    owner = _target(username)
    serializer = UserSerializer(owner, context={"request": request}, profile="public")
    return Response(serializer.data)


@api_view(["GET"])
def user_library(request: Request, username: str) -> Response:
    owner = _target(username)
    viewer = request.user
    if not can_view(viewer, owner, "library"):
        _forbidden("This user's library is private.")
    from lncrawler_api.views.users_views import _library_response

    # The public mirror never carries reading progress, not even for its owner.
    return _library_response(
        owner,
        viewer,
        request,
        show_notes=can_view(viewer, owner, "library_notes"),
        show_ratings=can_view(viewer, owner, "library_ratings"),
        with_progress=False,
    )


@api_view(["GET"])
def user_reviews(request: Request, username: str) -> Response:
    owner = _target(username)
    if not can_view(request.user, owner, "reviews"):
        _forbidden("This user's reviews are private.")
    reviews = (
        Review.objects.filter(user=owner)
        .select_related("novel__canonical_source", "user")
        .prefetch_related("reactions__user")
    )
    reviews = exclude_adult(reviews, request.user, "novel__")
    return paginated_reviews_response(request, reviews, ReviewSerializer)


@api_view(["GET"])
def user_comments(request: Request, username: str) -> Response:
    owner = _target(username)
    if not can_view(request.user, owner, "comments"):
        _forbidden("This user's comments are private.")
    comments = (
        Comment.objects.filter(user=owner)
        .select_related(*COMMENT_SELECT_RELATED)
        .prefetch_related(*_comment_title_prefetches(request.user))
        .order_by("-created_at")
    )
    if not adult_allowed(request.user):
        # Comments can target a novel directly or a chapter of one.
        comments = comments.exclude(
            Q(novel__is_adult=True)
            | Q(chapter__novel_from_source__novel__is_adult=True)
        )
    # Paginate first, then resolve the page's reply trees and the viewer's
    # votes in bulk — the same ``comment_children``/``comment_user_votes``
    # context the thread views pass — instead of one query per comment for
    # each. Replies carry the comment's target (and the viewer's reading
    # history) because the profile serializer reads both off every reply.
    # Like the thread views, replies truncate at ``MAX_REPLY_DEPTH`` (50).
    paginator, page_obj = paginate(
        request, comments, COMMENTS_PAGE_SIZE, COMMENTS_MAX_PAGE_SIZE
    )
    roots = list(page_obj)
    children, reply_ids = _load_replies(
        [comment.id for comment in roots],
        select_related=COMMENT_SELECT_RELATED,
        prefetches=_comment_title_prefetches(request.user),
    )
    user_votes = viewer_votes(request, [comment.id for comment in roots] + reply_ids)
    results = CommentSerializer(
        roots,
        many=True,
        profile="profile",
        context={
            "request": request,
            "comment_children": children,
            "comment_user_votes": user_votes,
        },
    ).data
    return Response(
        ProfileCommentsPageSerializer(
            {
                "count": paginator.count,
                "total_pages": paginator.num_pages,
                "current_page": page_obj.number,
                "results": results,
            }
        ).data
    )


@api_view(["GET"])
def user_reading_lists(request: Request, username: str) -> Response:
    owner = _target(username)
    viewer = request.user
    is_owner = viewer.is_authenticated and viewer.pk == owner.pk
    if not is_owner and not can_view(viewer, owner, "reading_lists"):
        _forbidden("This user's reading lists are private.")
    from lncrawler_api.utils.query_helpers import reading_lists_queryset

    query_set = reading_lists_queryset(viewer, full=False).filter(user=owner)
    if not is_owner:
        query_set = query_set.filter(is_public=True)
    return _paginated_response(
        request, query_set.order_by("-updated_at"), ReadingListSerializer
    )


@api_view(["GET"])
def user_friends(request: Request, username: str) -> Response:
    owner = _target(username)
    if not can_view(request.user, owner, "friends"):
        _forbidden("This user's friends are private.")
    from lncrawler_api.views.friends_views import friend_user_queryset

    friends = friend_user_queryset(owner).order_by("username")
    return _paginated_response(
        request, friends, partial(UserSerializer, profile="compact")
    )


@api_view(["POST", "DELETE"])
@permission_classes([IsAuthenticated])
def pinned_novel(request: Request, novel_id: UUID) -> Response:
    """Pin or unpin a novel on the authenticated user's own profile."""
    novel = get_object_or_404(Novel, id=novel_id)
    if request.method == "POST":
        pin, created = ProfilePinnedNovel.objects.get_or_create(
            user=cast(CustomUser, request.user), novel=novel
        )
        if (
            created
            and ProfilePinnedNovel.objects.filter(
                user=cast(CustomUser, request.user)
            ).count()
            > MAX_PINNED_NOVELS
        ):
            pin.delete()
            raise ValidationError(f"You can pin at most {MAX_PINNED_NOVELS} novels.")
        return Response(
            ProfilePinnedNovelSerializer(pin).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )
    ProfilePinnedNovel.objects.filter(
        user=cast(CustomUser, request.user), novel=novel
    ).delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
