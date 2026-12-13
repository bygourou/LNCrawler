import uuid
from collections.abc import Iterable
from typing import Any, cast
from uuid import UUID

from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.serializer_helpers import ReturnDict

from auth_app.models import CustomUser
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.comments_models import Comment, CommentQuerySet, CommentVote
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.serializers.comments_serializers import (
    CommentSerializer,
    chapter_comment_context,
)
from lncrawler_api.utils import (
    get_client_ip,
    resolve_author,
    resolve_novel_slug,
    validate_message,
)
from lncrawler_api.utils.novel_resolution import get_chapter_or_404, get_source_or_404

# How many reply levels are loaded under a page's roots. Deeper replies are not shown.
MAX_REPLY_DEPTH = 50


def _load_replies(
    root_ids: Iterable[UUID],
    select_related: Iterable[str] = ("user",),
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

    Returns ``{comment_id: vote_type}`` keyed by the viewer's IP (votes are
    IP-keyed, not user-keyed), or ``{}`` when the request carries no client
    IP. Shared by the thread views and the profile comments tab.
    """
    client_ip = get_client_ip(request)
    if not client_ip:
        return {}
    return dict(
        CommentVote.objects.filter(
            comment_id__in=list(comment_ids), ip_address=client_ip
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


def _flag(value: object) -> bool:
    """Read a boolean flag from a JSON or form payload.

    JSON booleans are kept as they are. The strings "true" and "1" mean True,
    "false" and "0" mean False (any case). Anything else is False.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ("true", "1")
    return False


def _validated_comment_input(
    data: dict[str, Any], default_spoiler: bool = False
) -> tuple[str, bool]:
    """Return ``(message, contains_spoiler)`` from a comment payload.

    The message is stripped, then must be non-empty and at most
    ``MAX_MESSAGE_LENGTH`` characters. Raises ``ValidationError`` otherwise.
    """
    message = validate_message(data.get("message"))
    return message, _flag(data.get("contains_spoiler", default_spoiler))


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


def _threaded_comments_response(
    request: Request, comments: CommentQuerySet
) -> Response:
    """Serialize every top-level comment with its full reply tree, as a plain list.

    ``comments`` is the base queryset of the target (novel or chapter, replies
    included). Threads are small, so all the roots are loaded and ranked in the
    database without pagination. Their replies are loaded level by level and
    stitched into a ``parent_id -> [children]`` map so the recursive serializer
    never queries. The viewer's votes are fetched in one query for the roots and
    every reply loaded with them.

    Roots are ranked by vote score, highest first (then newest first). Replies
    are always newest first.
    """
    roots = list(
        comments.roots()
        .ranked()
        .select_related("user", "chapter__novel_from_source__external_source")
    )
    children, reply_ids = _load_replies([comment.id for comment in roots])

    user_votes = viewer_votes(request, [comment.id for comment in roots] + reply_ids)

    return Response(
        [
            _serialize_comment(
                request,
                comment,
                comment_children=children,
                comment_user_votes=user_votes,
            )
            for comment in roots
        ]
    )


@api_view(["GET"])
def novel_comments(request: Request, novel_slug: str) -> Response:
    """
    Get comments for a specific novel and its chapters
    """
    novel = resolve_novel_slug(novel_slug)
    return _threaded_comments_response(request, Comment.objects.for_novel(novel))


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
    data = cast(dict[str, Any], request.data)
    parent_id = data.get("parent_id")
    author_name = data.get("author_name")

    try:
        user_instance, author_name = resolve_author(request, author_name)
        message, contains_spoiler = _validated_comment_input(data)
    except ValidationError as exc:
        return Response({"error": exc.messages[0]}, status=status.HTTP_400_BAD_REQUEST)

    client_ip = get_client_ip(request)
    novel = resolve_novel_slug(novel_slug)

    chapter = None
    parent = None
    # If we are replying to a comment, the reply takes the parent's target
    if parent_id:
        try:
            parent_uuid = uuid.UUID(str(parent_id))
        except ValueError:
            return Response(
                {"error": "Invalid parent_id"}, status=status.HTTP_400_BAD_REQUEST
            )
        # The parent's chapter (and its source) is loaded with it so a chapter
        # reply can be serialized with the chapter labels, without extra queries.
        parent = get_object_or_404(
            Comment.objects.select_related(
                "chapter__novel_from_source__external_source"
            ),
            id=parent_uuid,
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


@api_view(["POST"])
def vote_comment(request: Request, comment_id: UUID) -> Response:
    """
    Vote on a comment (upvote or downvote).
    """
    comment = get_object_or_404(Comment, id=comment_id)
    vote_type = cast(dict[str, Any], request.data).get("vote_type")
    client_ip = get_client_ip(request)

    if vote_type not in ["up", "down"]:
        return Response(
            {"error": 'Invalid vote_type. Must be "up" or "down".'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if not client_ip:
        return Response(
            {"error": "Could not identify the voter."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    CommentVote.objects.update_or_create(
        comment=comment, ip_address=client_ip, defaults={"vote_type": vote_type}
    )

    # Re-fetch comment to get updated vote counts
    comment.refresh_from_db()

    return Response(
        {
            "id": str(comment.id),
            "upvotes": comment.upvotes,
            "downvotes": comment.downvotes,
            "vote_score": comment.vote_score,
        },
        status=status.HTTP_200_OK,
    )


@api_view(["PUT"])
def edit_comment(request: Request, comment_id: UUID) -> Response:
    """
    Edit a comment. Only the comment owner can edit it.
    """
    comment = get_object_or_404(
        Comment.objects.select_related("chapter__novel_from_source__external_source"),
        id=comment_id,
    )

    # Check if user is authenticated and is the comment owner
    if not request.user.is_authenticated:
        return Response(
            {"error": "You must be logged in to edit a comment"},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    if comment.user != request.user:
        return Response(
            {"error": "You can only edit your own comments"},
            status=status.HTTP_403_FORBIDDEN,
        )

    try:
        message, contains_spoiler = _validated_comment_input(
            cast(dict[str, Any], request.data), default_spoiler=comment.contains_spoiler
        )
    except ValidationError as exc:
        return Response({"error": exc.messages[0]}, status=status.HTTP_400_BAD_REQUEST)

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
