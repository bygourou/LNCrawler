"""Comment threads: loading reply trees and casting votes.

Framework-free core of the former ``views/comments_views.py``, shared by
the Ninja comments router and the DRF profile comments tab (which reads
reply trees through :func:`load_replies` exactly as it did through the
view helper).
"""

from collections.abc import Iterable, Sequence
from typing import Any, overload
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet
from django.http import Http404
from django.shortcuts import get_object_or_404

from auth_app.models import CustomUser
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.comments_models import Comment, CommentVote
from lncrawler_api.models.novels_models import Novel

__all__ = [
    "MAX_REPLY_DEPTH",
    "ThreadRoots",
    "create_comment",
    "load_replies",
    "load_reply_parent",
    "viewer_votes",
    "vote_on_comment",
]

# How many reply levels are loaded under a page's roots. Deeper replies are not shown.
MAX_REPLY_DEPTH = 50


def load_replies(
    root_ids: Iterable[UUID],
    select_related: Iterable[str] = (
        "user",
        "chapter__novel_from_source__external_source",
    ),
    prefetches: Iterable[Any] = (),
) -> tuple[dict[UUID | None, list[Comment]], list[UUID]]:
    """Load the replies under ``root_ids`` one level at a time.

    Returns ``(children, reply_ids)``: a ``parent_id -> [replies]`` map (newest
    first) and the ids of every reply loaded. Each level is one query and the
    walk stops at the first empty level or after ``MAX_REPLY_DEPTH`` levels.
    ``select_related``/``prefetches`` let a caller load whatever else its
    serializer reads off a reply (the thread views need only the author).
    """
    children: dict[UUID | None, list[Comment]] = {}
    reply_ids: list[UUID] = []
    frontier = list(root_ids)
    for _ in range(MAX_REPLY_DEPTH):
        if not frontier:
            break
        level = list(
            Comment.objects.filter(parent_id__in=frontier)
            .select_related(*select_related)
            .prefetch_related(*prefetches)
            .order_by("-created_at")
        )
        for reply in level:
            children.setdefault(reply.parent_id, []).append(reply)
        reply_ids.extend(reply.id for reply in level)
        frontier = [reply.id for reply in level]
    return children, reply_ids


def viewer_votes(user: Any, comment_ids: Iterable[UUID]) -> dict[UUID, str]:
    """The viewer's vote on each of ``comment_ids``, in one query.

    Returns ``{comment_id: vote_type}`` for the requesting user only, so a
    viewer sharing another account's IP never inherits its votes; anonymous
    requests get ``{}`` (``user_vote`` is null for them). Shared by the
    thread views and the profile comments tab.
    """
    if user is None or not user.is_authenticated:
        return {}
    return dict(
        CommentVote.objects.filter(
            comment_id__in=list(comment_ids), user=user
        ).values_list("comment_id", "vote_type")
    )


class ThreadRoots(Sequence[Comment]):
    """Ranked roots as a sequence, loading each sliced page's reply trees.

    ``paginate_items`` slices this sequence through its paginator and only
    then shapes the page, so slicing is the moment the page's roots are
    known: their replies are loaded level by level into the
    ``parent_id -> [children]`` map (and the viewer's votes into their map)
    the caller already references, and shaping never queries.
    """

    def __init__(
        self,
        roots: QuerySet[Comment],
        user: Any,
        children: dict[UUID | None, list[Comment]],
        user_votes: dict[UUID, str],
    ) -> None:
        self._roots = roots
        self._user = user
        self._children = children
        self._user_votes = user_votes
        self._count: int | None = None

    def __len__(self) -> int:
        if self._count is None:
            self._count = self._roots.count()
        return self._count

    @overload
    def __getitem__(self, index: int) -> Comment: ...

    @overload
    def __getitem__(self, index: slice) -> list[Comment]: ...

    def __getitem__(self, index: int | slice) -> Comment | list[Comment]:
        if isinstance(index, slice):
            roots: list[Comment] = list(self._roots[index])
            self._load_page(roots)
            return roots
        page: list[Comment] = list(self._roots[index : index + 1])
        if not page:
            raise IndexError(index)
        self._load_page(page)
        return page[0]

    def _load_page(self, roots: list[Comment]) -> None:
        if not roots:
            return
        children, reply_ids = load_replies([comment.id for comment in roots])
        self._children.update(children)
        self._user_votes.update(
            viewer_votes(self._user, [comment.id for comment in roots] + reply_ids)
        )


def load_reply_parent(
    novel: Novel, parent_id: UUID, *, chapter_number: int | None
) -> tuple[Comment, Chapter | None]:
    """Load the comment a reply is posted under, scoped to ``novel``.

    A reply takes its parent's target: on the chapter route the parent
    must also be a comment of that chapter number. A parent belonging
    elsewhere (including a deleted one, which the initial lookup already
    misses) is a 404, exactly as the DRF view raised it.
    """
    # The parent's chapter (and its source) is loaded with it so a chapter
    # reply can be serialized with the chapter labels, without extra queries.
    parent = get_object_or_404(
        Comment.objects.select_related("chapter__novel_from_source__external_source"),
        id=parent_id,
    )
    parent_chapter = parent.chapter
    parent_novel_id = parent.novel_id or (
        parent_chapter.novel_from_source.novel_id
        if parent_chapter is not None
        else None
    )
    if parent_novel_id != novel.id or (
        chapter_number is not None
        and (parent_chapter is None or parent_chapter.chapter_id != chapter_number)
    ):
        raise Http404("No comment matches the given query.")
    return parent, parent_chapter


def create_comment(
    novel: Novel,
    *,
    user: CustomUser | None,
    author_name: str,
    message: str,
    contains_spoiler: bool,
    ip_address: str | None,
    chapter: Chapter | None = None,
    parent: Comment | None = None,
) -> Comment:
    """Save a comment on ``chapter`` (or on ``novel`` when there is no chapter)
    and count it on ``novel``."""
    comment = Comment.objects.create(
        novel=novel if chapter is None else None,
        chapter=chapter,
        parent=parent,
        user=user,
        author_name=author_name,
        message=message,
        contains_spoiler=contains_spoiler,
        ip_address=ip_address,
    )
    novel.increment_comment_count()
    return comment


def vote_on_comment(
    comment_id: UUID,
    vote_type: str,
    *,
    user: CustomUser | None,
    client_ip: str | None,
) -> tuple[Comment, str | None]:
    """Cast, switch or remove ``user``/guest-IP's vote on a comment.

    One transaction with the comment row locked, so concurrent votes on
    the same comment serialize instead of racing to double-count. Voting
    the same type again removes the vote; the other type switches it.
    Returns the comment (counts refreshed) and the resulting vote.
    """
    with transaction.atomic():
        comment = get_object_or_404(Comment.objects.select_for_update(), id=comment_id)
        # An authenticated vote is keyed by its user and stores no IP; a guest vote
        # stays IP-keyed (its row carries no user, so no account ever reads it
        # back as its own).
        existing = (
            CommentVote.objects.select_for_update()
            .filter(comment=comment, user=user)
            .first()
            if user
            else CommentVote.objects.select_for_update()
            .filter(comment=comment, user__isnull=True, ip_address=client_ip)
            .first()
        )
        if existing is None and user is not None and client_ip:
            # Guest-to-login continuity: a guest who logs in on the same IP
            # keeps their vote, so adopt this IP's guest (user-less) row
            # instead of creating a second one, then apply the toggle/switch
            # semantics to it. Clearing the IP keeps the now-authenticated
            # row out of the guest constraint when the account is deleted;
            # saving with only ``user``/``ip_address`` changed leaves the
            # counts untouched.
            existing = (
                CommentVote.objects.select_for_update()
                .filter(comment=comment, user__isnull=True, ip_address=client_ip)
                .first()
            )
            if existing is not None:
                existing.user = user
                existing.ip_address = None
                existing.save(update_fields=["user", "ip_address", "updated_at"])
        if existing is not None and existing.vote_type == vote_type:
            existing.delete()
            user_vote: str | None = None
        elif existing is not None:
            existing.vote_type = vote_type
            if user is not None:
                existing.ip_address = None
            existing.save()
            user_vote = vote_type
        else:
            CommentVote.objects.create(
                comment=comment,
                user=user,
                ip_address=None if user is not None else client_ip,
                vote_type=vote_type,
            )
            user_vote = vote_type

        # Re-fetch comment to get updated vote counts
        comment.refresh_from_db()
    return comment, user_vote
