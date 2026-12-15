"""Public-profile domain logic shared by the Ninja profiles router.

Everything the former DRF ``views/profile_views.py`` and the public
profile of ``serializers/users_serializers.UserSerializer`` computed --
the header's friendship state, visibility map, stats, top genres and
recent reads, the per-tab querysets and the pin limit -- lives here
framework-free, with the DRF originals' exact queries and texts. The
library tab's data comes from ``services.library.library_page_data``
(the same call the owner's library makes); friends from
``services.friends.friend_user_queryset``; reply trees and votes from
``services.comments``.
"""

from collections.abc import Sequence
from typing import Any, cast, overload
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.db.models import Count, Prefetch, Q, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError as DrfValidationError

from auth_app.models import PRIVACY_SECTIONS, CustomUser
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.models.novels_models import Novel, Tag
from lncrawler_api.models.reviews_models import Review
from lncrawler_api.models.users_models import (
    Friendship,
    NovelBookmark,
    ProfilePinnedNovel,
    ReadingHistory,
)
from lncrawler_api.privacy import are_friends, can_view
from lncrawler_api.services.auth import chapters_counts
from lncrawler_api.services.comments import load_replies, viewer_votes
from lncrawler_api.utils.query_helpers import (
    adult_allowed,
    exclude_adult,
    novel_queryset,
    reading_lists_queryset,
)
from lncrawler_api.utils.social_links import SOCIAL_LINK_KEYS

__all__ = [
    "MAX_PINNED_NOVELS",
    "ProfileCommentRoots",
    "friend_count",
    "friendship_id",
    "friendship_status",
    "get_owner",
    "pin_novel",
    "profile_comments_queryset",
    "profile_reading_lists_queryset",
    "profile_reviews_queryset",
    "profile_stats",
    "recent_histories",
    "social_links",
    "top_genres",
    "unpin_novel",
    "visibility_map",
]

User = get_user_model()

MAX_PINNED_NOVELS = 6
RECENT_READS_LIMIT = 6

# What the profile comment shaping reads off a comment and each of its
# replies: the author and the comment's target (novel or chapter).
COMMENT_SELECT_RELATED = (
    "user",
    "novel__canonical_source",
    "chapter__novel_from_source__novel",
)


def get_owner(username: str) -> CustomUser:
    return get_object_or_404(User, username=username)  # ty: ignore[invalid-explicit-return] -- ty resolves AUTH_USER_MODEL as AbstractBaseUser; django-stubs (mypy) resolves it to CustomUser


def _is_authenticated(viewer: Any) -> bool:
    return viewer is not None and getattr(viewer, "is_authenticated", False)


def friendship_status(viewer: Any, owner: CustomUser) -> str:
    if _is_authenticated(viewer) and viewer.id == owner.id:
        return "self"
    if are_friends(viewer, owner):
        return "friends"
    if not _is_authenticated(viewer):
        return "none"
    if Friendship.objects.filter(
        requester=viewer, addressee=owner, status=Friendship.PENDING
    ).exists():
        return "request_sent"
    if Friendship.objects.filter(
        requester=owner, addressee=viewer, status=Friendship.PENDING
    ).exists():
        return "request_received"
    return "none"


def friendship_id(viewer: Any, owner: CustomUser) -> str | None:
    """The pending incoming friendship's id, so the addressee can accept
    or decline it directly without hunting through the requests list."""
    if not _is_authenticated(viewer) or viewer.id == owner.id:
        return None
    friendship = Friendship.objects.filter(
        requester=owner, addressee=viewer, status=Friendship.PENDING
    ).first()
    return str(friendship.pk) if friendship is not None else None


def friend_count(viewer: Any, owner: CustomUser) -> int | None:
    if not can_view(viewer, owner, "friends"):
        return None
    return (
        Friendship.objects.filter(status=Friendship.ACCEPTED)
        .filter(Q(requester=owner) | Q(addressee=owner))
        .count()
    )


def visibility_map(viewer: Any, owner: CustomUser) -> dict[str, str]:
    return {
        section: "public" if can_view(viewer, owner, section) else "private"
        for section in PRIVACY_SECTIONS
    }


def social_links(owner: CustomUser) -> dict[str, Any] | None:
    """Known handles only, in serializer field order; unset links absent."""
    if not isinstance(owner.social_links, dict):
        return None
    return {
        key: owner.social_links[key]
        for key in SOCIAL_LINK_KEYS
        if owner.social_links.get(key) is not None
    }


def profile_stats(viewer: Any, owner: CustomUser) -> dict[str, int] | None:
    if not can_view(viewer, owner, "stats"):
        return None
    chapters_read, chapters_not_read_yet = chapters_counts(owner)
    return {
        "chapters_read_count": chapters_read,
        "chapters_not_read_yet_count": chapters_not_read_yet,
        "novels_count": NovelBookmark.objects.filter(user=owner).count(),
    }


def top_genres(viewer: Any, owner: CustomUser) -> list[dict[str, Any]] | None:
    if not can_view(viewer, owner, "stats"):
        return None
    rows = (
        Tag.objects.filter(novels__novel__bookmarked_by_users__user=owner)
        .values("name")
        .annotate(count=Count("novels__novel", distinct=True))
        .order_by("-count", "name")[:5]
    )
    return [{"name": row["name"], "count": row["count"]} for row in rows]


def recent_histories(owner: CustomUser, viewer: Any) -> list[ReadingHistory]:
    history_qs = ReadingHistory.objects.filter(user=owner)
    history_qs = exclude_adult(history_qs, viewer, "novel__")
    return list(
        history_qs.select_related("source", "current_chapter")
        .prefetch_related(
            Prefetch(
                "novel",
                queryset=novel_queryset(user=viewer),
            )
        )
        .order_by("-last_read_at")[:RECENT_READS_LIMIT]
    )


def profile_reviews_queryset(owner: CustomUser, viewer: Any) -> QuerySet[Review]:
    reviews = (
        Review.objects.filter(user=owner)
        .select_related("novel__canonical_source", "user")
        .prefetch_related("reactions__user")
    )
    return exclude_adult(reviews, viewer, "novel__")


def _comment_title_prefetches(viewer: Any) -> list[Any]:
    """What the profile comment target title needs for novel comments, in
    bulk: the viewer's reading history (its source title wins, like on novel
    cards). The novel's canonical source is selected by the caller.

    Used for the page's comments and for every reply level the roots load
    under them, so the title lookup stays flat for replies too. Do not add
    ``'replies'`` here: shaping reads replies from the children map the
    roots pass, so a prefetched ``replies`` would never be read."""
    prefetches: list[Any] = []
    if _is_authenticated(viewer):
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


def profile_comments_queryset(owner: CustomUser, viewer: Any) -> QuerySet[Comment]:
    comments = (
        Comment.objects.filter(user=owner)
        .select_related(*COMMENT_SELECT_RELATED)
        .prefetch_related(*_comment_title_prefetches(viewer))
        .order_by("-created_at")
    )
    if not adult_allowed(viewer):
        # Comments can target a novel directly or a chapter of one.
        comments = comments.exclude(
            Q(novel__is_adult=True)
            | Q(chapter__novel_from_source__novel__is_adult=True)
        )
    return comments


class ProfileCommentRoots(Sequence[Comment]):
    """A profile's comments whose reply trees resolve one page at a time.

    The paginator slices this sequence; each slice loads its roots' replies
    and the viewer's votes in bulk into the maps the caller passes (the
    ``ThreadRoots`` pattern in ``services.comments``), so shaping a page
    never queries. Replies load with the profile select/prefetches because
    the shaping reads each reply's target (and the viewer's reading
    history) too. Like the thread views, replies truncate at
    ``MAX_REPLY_DEPTH`` (50).
    """

    def __init__(
        self,
        comments: QuerySet[Comment],
        viewer: Any,
        children: dict[UUID | None, list[Comment]],
        user_votes: dict[UUID, str],
    ) -> None:
        self._comments = comments
        self._viewer = viewer
        self._children = children
        self._user_votes = user_votes
        self._count: int | None = None

    def __len__(self) -> int:
        if self._count is None:
            self._count = self._comments.count()
        return self._count

    @overload
    def __getitem__(self, index: int) -> Comment: ...
    @overload
    def __getitem__(self, index: slice) -> list[Comment]: ...
    def __getitem__(self, index: int | slice) -> Comment | list[Comment]:
        if isinstance(index, slice):
            roots: list[Comment] = list(self._comments[index])
            self._load_page(roots)
            return roots
        page: list[Comment] = list(self._comments[index : index + 1])
        if not page:
            raise IndexError(index)
        self._load_page(page)
        return page[0]

    def _load_page(self, roots: list[Comment]) -> None:
        if not roots:
            return
        children, reply_ids = load_replies(
            [comment.id for comment in roots],
            select_related=COMMENT_SELECT_RELATED,
            prefetches=_comment_title_prefetches(self._viewer),
        )
        self._children.update(children)
        self._user_votes.update(
            viewer_votes(self._viewer, [comment.id for comment in roots] + reply_ids)
        )


def profile_reading_lists_queryset(owner: CustomUser, viewer: Any) -> QuerySet[Any]:
    is_owner = _is_authenticated(viewer) and viewer.pk == owner.pk
    query_set = reading_lists_queryset(viewer, full=False).filter(user=owner)
    if not is_owner:
        query_set = query_set.filter(is_public=True)
    return query_set.order_by("-updated_at")


def pin_novel(user: CustomUser, novel_id: UUID) -> tuple[ProfilePinnedNovel, bool]:
    """Pin ``novel_id`` on ``user``'s profile (404 unknown, 400 past the limit)."""
    novel = get_object_or_404(Novel, id=novel_id)
    try:
        pin, created = ProfilePinnedNovel.objects.get_or_create(user=user, novel=novel)
    except IntegrityError:
        pin = ProfilePinnedNovel.objects.get(user=user, novel=novel)
        created = False
    if (
        created
        and ProfilePinnedNovel.objects.filter(user=user).count() > MAX_PINNED_NOVELS
    ):
        pin.delete()
        raise DrfValidationError(f"You can pin at most {MAX_PINNED_NOVELS} novels.")
    return pin, created


def unpin_novel(user: CustomUser, novel_id: UUID) -> None:
    """Remove a pin (404 unknown novel; unpinning a non-pin is a no-op)."""
    novel = get_object_or_404(Novel, id=novel_id)
    ProfilePinnedNovel.objects.filter(user=user, novel=novel).delete()
