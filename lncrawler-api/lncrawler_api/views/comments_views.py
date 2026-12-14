from collections.abc import Iterable, Sequence
from typing import Any, overload
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet
from django.http import Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import PolymorphicProxySerializer
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.serializer_helpers import ReturnDict

from api_project.schema import extend_schema
from auth_app.models import CustomUser
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.comments_models import Comment, CommentQuerySet, CommentVote
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.pagination import PAGE_PARAMETERS, page_serializer, paginate
from lncrawler_api.serializers.comments_serializers import (
    AddCommentInputSerializer,
    CommentSerializer,
    EditCommentInputSerializer,
    VoteOnCommentInputSerializer,
    chapter_comment_context,
)
from lncrawler_api.serializers.sources_serializers import (
    CommentVoteSummarySerializer,
)
from lncrawler_api.utils import get_client_ip, resolve_novel_slug
from lncrawler_api.utils.novel_resolution import get_chapter_or_404, get_source_or_404

# How many reply levels are loaded under a page's roots. Deeper replies are not shown.
MAX_REPLY_DEPTH = 50

# Creating or editing returns the comment serialized for its own target: a
# novel comment in the ``novel`` profile, a chapter comment in ``chapter``;
# the ``type`` field carries that profile name.
_COMMENT_RESPONSE = PolymorphicProxySerializer(
    component_name="Comment",
    serializers=[
        CommentSerializer(profile="novel"),
        CommentSerializer(profile="chapter"),
    ],
    resource_type_field_name="type",
)


def _load_replies(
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


def viewer_votes(request: Request, comment_ids: Iterable[UUID]) -> dict[UUID, str]:
    """The viewer's vote on each of ``comment_ids``, in one query.

    Returns ``{comment_id: vote_type}`` for the requesting user only, so a
    viewer sharing another account's IP never inherits its votes; anonymous
    requests get ``{}`` (``user_vote`` is null for them). Shared by the
    thread views and the profile comments tab.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return dict(
        CommentVote.objects.filter(
            comment_id__in=list(comment_ids), user=user
        ).values_list("comment_id", "vote_type")
    )


def _serialize_comment(
    request: Request, comment: Comment, **extra_context: Any
) -> ReturnDict[str, Any]:
    """Serialize one comment with the labels of the target it was posted on.

    A chapter comment uses the ``chapter`` profile, so its chapter must be
    loaded with its source. ``extra_context`` is merged into the serializer
    context (the thread views pass the reply map and the vote map).
    """
    chapter = comment.chapter
    if comment.chapter_id and chapter is not None:
        context = chapter_comment_context(request, chapter)
        profile = "chapter"
    else:
        context = {"request": request}
        profile = "novel"
    return CommentSerializer(
        comment, context={**context, **extra_context}, profile=profile
    ).data


def _create_comment(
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


class _ThreadRoots(Sequence[Comment]):
    """Ranked roots as a sequence, loading each sliced page's reply trees.

    ``paginate`` slices this sequence through its paginator and only then
    serializes the page, so slicing is the moment the page's roots are known:
    their replies are loaded level by level into the ``parent_id -> [children]``
    map (and the viewer's votes into their map) that the serializer context
    already references, and the recursive serializer never queries.
    """

    def __init__(
        self,
        roots: QuerySet[Comment],
        request: Request,
        children: dict[UUID | None, list[Comment]],
        user_votes: dict[UUID, str],
    ) -> None:
        self._roots = roots
        self._request = request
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
        children, reply_ids = _load_replies([comment.id for comment in roots])
        self._children.update(children)
        self._user_votes.update(
            viewer_votes(self._request, [comment.id for comment in roots] + reply_ids)
        )


def _threaded_comments_response(
    request: Request, comments: CommentQuerySet
) -> Response:
    """Paginate the top-level comments, each with its full reply tree.

    ``comments`` is the base queryset of the target (novel or chapter, replies
    included). Roots are ranked by vote score, highest first (then newest
    first); replies are always newest first. Only the page's roots are loaded,
    with their replies level by level (see ``_ThreadRoots``).
    """
    roots = (
        comments.roots()
        .ranked()
        .select_related("user", "chapter__novel_from_source__external_source")
    )
    children: dict[UUID | None, list[Comment]] = {}
    user_votes: dict[UUID, str] = {}
    return paginate(
        request,
        _ThreadRoots(roots, request, children, user_votes),
        CommentSerializer,
        profile="thread",
        page_size=20,
        max_page_size=100,
        context={"comment_children": children, "comment_user_votes": user_votes},
    )


@extend_schema(
    parameters=PAGE_PARAMETERS,
    responses={200: page_serializer(CommentSerializer, profile="thread")},
)
@api_view(["GET"])
def novel_comments(request: Request, novel_slug: str) -> Response:
    """
    Get comments for a specific novel and its chapters
    """
    novel = resolve_novel_slug(novel_slug)
    return _threaded_comments_response(request, Comment.objects.for_novel(novel))


@extend_schema(
    request=AddCommentInputSerializer,
    responses={201: _COMMENT_RESPONSE},
)
@api_view(["POST"])
def add_comment(
    request: Request,
    novel_slug: str,
    source_slug: str | None = None,
    chapter_number: int | None = None,
) -> Response:
    """
    Add a comment to a novel or a chapter.
    If source_slug and chapter_number are provided, it's a chapter comment.
    Otherwise, it's a novel comment. A ``parent_id`` makes it a reply, which
    must belong to the same novel.
    """
    input_serializer = AddCommentInputSerializer(
        data=request.data, context={"request": request}
    )
    input_serializer.is_valid(raise_exception=True)
    validated = input_serializer.validated_data
    parent_id = validated.get("parent_id")

    user_instance = validated.get("user")
    author_name = validated["author_name"]
    message = validated["message"]
    contains_spoiler = validated["contains_spoiler"]

    client_ip = get_client_ip(request)
    novel = resolve_novel_slug(novel_slug)

    chapter = None
    parent = None
    # If we are replying to a comment, the reply takes the parent's target
    if parent_id is not None:
        # The parent's chapter (and its source) is loaded with it so a chapter
        # reply can be serialized with the chapter labels, without extra queries.
        parent = get_object_or_404(
            Comment.objects.select_related(
                "chapter__novel_from_source__external_source"
            ),
            id=parent_id,
        )
        parent_chapter = parent.chapter
        parent_novel_id = parent.novel_id or (
            parent_chapter.novel_from_source.novel_id
            if parent_chapter is not None
            else None
        )
        # A reply to a comment of another novel is not found on this novel. On
        # the chapter route the parent must also be a comment of this chapter number.
        on_chapter_route = bool(source_slug and chapter_number)
        if parent_novel_id != novel.id or (
            on_chapter_route
            and (parent_chapter is None or parent_chapter.chapter_id != chapter_number)
        ):
            raise Http404("No comment matches the given query.")
        chapter = parent.chapter
    elif source_slug and chapter_number:
        source = get_source_or_404(novel, source_slug)
        chapter = get_chapter_or_404(source, chapter_number)

    comment_obj = _create_comment(
        novel,
        chapter=chapter,
        parent=parent,
        user=user_instance,
        author_name=author_name,
        message=message,
        contains_spoiler=contains_spoiler,
        ip_address=client_ip,
    )
    # A new comment has no replies and no votes yet, so the thread maps stay empty.
    return Response(
        _serialize_comment(
            request, comment_obj, comment_children={}, comment_user_votes={}
        ),
        status=status.HTTP_201_CREATED,
    )


@extend_schema(
    parameters=PAGE_PARAMETERS,
    responses={200: page_serializer(CommentSerializer, profile="thread")},
)
@api_view(["GET"])
def chapter_comments(
    request: Request, novel_slug: str, source_slug: str, chapter_number: int
) -> Response:
    """
    Get comments for a specific chapter across all sources of the novel
    """
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    get_chapter_or_404(source, chapter_number)

    # Every source of the novel carries its own copy of this chapter number;
    # the commented chapter is shared across them, so one query covers them all.
    return _threaded_comments_response(
        request, Comment.objects.for_chapter_number(novel.id, chapter_number)
    )


@extend_schema(
    request=VoteOnCommentInputSerializer,
    responses={200: CommentVoteSummarySerializer},
)
@api_view(["POST"])
def vote_comment(request: Request, comment_id: UUID) -> Response:
    """
    Vote on a comment (upvote or downvote).
    """
    input_serializer = VoteOnCommentInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)
    vote_type = input_serializer.validated_data["vote_type"]
    client_ip = get_client_ip(request)
    # An authenticated vote is keyed by its user and stores no IP; a guest vote
    # stays IP-keyed (its row carries no user, so no account ever reads it
    # back as its own).
    user = request.user if request.user.is_authenticated else None
    if user is None and not client_ip:
        raise ValidationError("Could not identify the voter.")

    # One transaction with the comment row locked, so concurrent votes on
    # the same comment serialize instead of racing to double-count.
    with transaction.atomic():
        comment = get_object_or_404(Comment.objects.select_for_update(), id=comment_id)
        # Voting the same type again removes the vote; the other type switches it.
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

        return Response(
            CommentVoteSummarySerializer(
                {
                    "id": comment.id,
                    "upvotes": comment.upvotes,
                    "downvotes": comment.downvotes,
                    "vote_score": comment.vote_score,
                    "user_vote": user_vote,
                }
            ).data
        )


@extend_schema(
    request=EditCommentInputSerializer,
    responses={200: _COMMENT_RESPONSE},
)
@api_view(["PUT"])
@permission_classes([IsAuthenticated])
def edit_comment(request: Request, comment_id: UUID) -> Response:
    """
    Edit a comment. Only the comment owner can edit it.
    """
    comment = get_object_or_404(
        Comment.objects.select_related("chapter__novel_from_source__external_source"),
        id=comment_id,
    )

    # Only the comment owner can edit it (authentication is enforced by the permission class).
    if comment.user != request.user:
        raise PermissionDenied("You can only edit your own comments")

    input_serializer = EditCommentInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)
    message = input_serializer.validated_data["message"]
    contains_spoiler = input_serializer.validated_data.get(
        "contains_spoiler", comment.contains_spoiler
    )

    # Update comment fields
    comment.message = message
    comment.contains_spoiler = contains_spoiler
    comment.edited = True
    comment.save()

    # Return the updated comment using the appropriate serializer. The thread maps
    # are empty so the subtree is not walked; the frontend keeps its cached replies.
    return Response(
        _serialize_comment(
            request, comment, comment_children={}, comment_user_votes={}
        ),
        status=status.HTTP_200_OK,
    )
