"""Comments (threaded lists, add, vote, edit) as Django Ninja operations.

Ported wholesale from DRF (``views/comments_views.py``) so no part of
the resource is split across frameworks. Operation ids, tags, url
names, descriptions, response shapes and error bodies are pinned to
the DRF originals; see ``api_project.ninja_api`` for the shared
auth/error glue and ``lncrawler_api.pagination`` for the shared
envelope. The reply-tree loading and the vote transaction live in
``lncrawler_api.services.comments`` (the profile comments tab reads
the same loaders); the routers only shape payloads.

Auth: the lists, adds and votes are optional-auth operations
(anonymous proceeds, a present-but-invalid token still 401s, session
writes still get the CSRF check -- exactly DRF's AllowAny-with-
authenticators behaviour); adding resolves the author against the
optional user (anonymous must give a name and may not impersonate a
registered username, authenticated comments are attributed to the
account), voting is keyed by user or client IP, and editing is
protected (the NinjaAPI default) plus the ownership check below, as
DRF's ``IsAuthenticated`` was.
"""

from typing import Any, cast
from uuid import UUID

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Router
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.comments_models import Comment as CommentModel
from lncrawler_api.models.comments_models import CommentQuerySet
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.comments import (
    AddCommentInputRequest,
    Comment,
    CommentChapter,
    CommentNovel,
    CommentThread,
    CommentThreadPage,
    CommentVoteSummary,
    EditCommentInputRequest,
    VoteOnCommentInputRequest,
)
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.services.author_resolution import (
    AuthorResolutionError,
    resolve_author,
)
from lncrawler_api.services.comments import (
    ThreadRoots,
    create_comment,
    load_reply_parent,
    vote_on_comment,
)
from lncrawler_api.utils import get_client_ip, resolve_novel_slug
from lncrawler_api.utils.media_utils import absolute_media_url
from lncrawler_api.utils.novel_resolution import get_chapter_or_404, get_source_or_404

router = Router()

# page/page_size are declared for the schema only (see paginate_items):
# Ninja must not validate them, or pydantic would rewrite the strict
# 400 texts the shared paginator owns. Types/descriptions match the
# old spectacular PAGE_PARAMETERS exactly.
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


def _user_compact(user: CustomUser, request: HttpRequest) -> UserCompact:
    pic = user.profile_pic
    return UserCompact(
        id=user.id,
        username=user.username,
        profile_pic=absolute_media_url(pic.url if pic else None, {"request": request}),
    )


def _chapter_labels(
    comment: CommentModel,
) -> tuple[str | None, int | None, str | None, str | None]:
    """The ``chapter`` profile labels of a comment, or all-null off-chapter.

    Derived off the comment's own chapter, which every queryset here
    loads with ``select_related`` -- shaping never queries.
    """
    if not comment.chapter_id:
        return None, None, None, None
    chapter = comment.chapter
    if chapter is None:
        return None, None, None, None
    source = chapter.novel_from_source
    return (
        chapter.display_title,
        chapter.chapter_id,
        source.external_source.source_name,
        source.source_slug,
    )


def _thread_comment(
    comment: CommentModel,
    request: HttpRequest,
    children: dict[UUID | None, list[CommentModel]],
    user_votes: dict[UUID, str],
) -> CommentThread:
    """Shape one comment of a thread listing, replies nested recursively."""
    user = comment.user
    title, chapter_id, source_name, source_slug = _chapter_labels(comment)
    return CommentThread(
        id=comment.id,
        author_name=comment.author_name,
        message=comment.message,
        contains_spoiler=comment.contains_spoiler,
        created_at=comment.created_at,
        upvotes=comment.upvotes,
        downvotes=comment.downvotes,
        vote_score=comment.vote_score,
        user=_user_compact(user, request) if user is not None else None,
        replies=[
            _thread_comment(reply, request, children, user_votes)
            for reply in children.get(comment.id, [])
        ],
        user_vote=user_votes.get(comment.id),
        type="chapter" if comment.chapter_id else "novel",
        chapter_display_title=title,
        chapter_id=chapter_id,
        source_name=source_name,
        source_slug=source_slug,
        edited=comment.edited,
    )


def _single_comment(
    comment: CommentModel, request: HttpRequest
) -> CommentNovel | CommentChapter:
    """Shape a freshly created/edited comment for its own target.

    A new (or edited) comment carries no replies in the response and
    never reports a vote: the thread maps are empty, exactly as the
    DRF view serialized it, so its ``user_vote`` is always null here.
    """
    user = comment.user
    common: dict[str, Any] = {
        "id": comment.id,
        "author_name": comment.author_name,
        "message": comment.message,
        "contains_spoiler": comment.contains_spoiler,
        "created_at": comment.created_at,
        "upvotes": comment.upvotes,
        "downvotes": comment.downvotes,
        "vote_score": comment.vote_score,
        "user": _user_compact(user, request) if user is not None else None,
        "replies": [],
        "user_vote": None,
    }
    if comment.chapter_id:
        title, chapter_id, source_name, source_slug = _chapter_labels(comment)
        return CommentChapter(
            **common,
            type="chapter",
            chapter_display_title=title,
            chapter_id=chapter_id,
            source_name=source_name,
            source_slug=source_slug,
            edited=comment.edited,
        )
    return CommentNovel(
        **common,
        type="novel",
        edited=comment.edited,
    )


def _polymorphic(instance: CommentNovel | CommentChapter) -> Comment:
    """Wrap a shaped comment in the polymorphic ``Comment`` payload."""
    return Comment(**instance.model_dump())


def _threaded_page(
    request: HttpRequest, comments: CommentQuerySet
) -> Page[CommentThread]:
    """Paginate the top-level comments, each with its full reply tree.

    ``comments`` is the base queryset of the target (novel or chapter,
    replies included). Roots are ranked by vote score, highest first
    (then newest first); replies are always newest first. Only the
    page's roots are loaded, with their replies level by level (see
    ``ThreadRoots``).
    """
    roots = (
        comments.roots()
        .ranked()
        .select_related("user", "chapter__novel_from_source__external_source")
    )
    children: dict[UUID | None, list[CommentModel]] = {}
    user_votes: dict[UUID, str] = {}
    page = paginate_items(
        request,
        ThreadRoots(roots, request_user(request), children, user_votes),
        page_size=20,
        max_page_size=100,
    )
    return page.to_page(
        CommentThreadPage,
        results=[
            _thread_comment(comment, request, children, user_votes)
            for comment in page.items
        ],
    )


def _add_comment(
    request: HttpRequest,
    payload: AddCommentInputRequest,
    novel_slug: str,
    source_slug: str | None = None,
    chapter_number: int | None = None,
) -> Comment:
    """Add a comment to a novel or a chapter.
    If source_slug and chapter_number are provided, it's a chapter comment.
    Otherwise, it's a novel comment. A ``parent_id`` makes it a reply, which
    must belong to the same novel.
    """
    try:
        resolved = resolve_author(request_user(request), payload.author_name)
    except AuthorResolutionError as exc:
        raise DrfValidationError({"author_name": [exc.message]}) from None

    novel = resolve_novel_slug(novel_slug)

    chapter: Chapter | None = None
    parent: CommentModel | None = None
    # If we are replying to a comment, the reply takes the parent's target
    if payload.parent_id is not None:
        on_chapter_route = bool(source_slug and chapter_number)
        parent, chapter = load_reply_parent(
            novel,
            payload.parent_id,
            chapter_number=chapter_number if on_chapter_route else None,
        )
    elif source_slug and chapter_number:
        source = get_source_or_404(novel, source_slug)
        chapter = get_chapter_or_404(source, chapter_number)

    comment = create_comment(
        novel,
        user=cast("CustomUser | None", resolved.user),
        author_name=resolved.author_name,
        message=payload.message,
        contains_spoiler=payload.contains_spoiler,
        ip_address=get_client_ip(request),
        chapter=chapter,
        parent=parent,
    )
    return _polymorphic(_single_comment(comment, request))


@router.get(
    "novels/{slug:novel_slug}/comments/",
    response=CommentThreadPage,
    operation_id="novels_comments_retrieve",
    url_name="novel_comments",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def novel_comments(request: HttpRequest, novel_slug: str) -> Page[CommentThread]:
    """Get comments for a specific novel and its chapters"""
    novel = resolve_novel_slug(novel_slug)
    return _threaded_page(request, CommentModel.objects.for_novel(novel))


@router.post(
    "novels/{slug:novel_slug}/comments/add/",
    response={201: Comment},
    operation_id="novels_comments_add_create",
    url_name="add_novel_comment",
    tags=["novels"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def add_novel_comment(
    request: HttpRequest, novel_slug: str, payload: AddCommentInputRequest
) -> tuple[int, Comment]:
    """Add a comment to a novel or a chapter.
    If source_slug and chapter_number are provided, it's a chapter comment.
    Otherwise, it's a novel comment. A ``parent_id`` makes it a reply, which
    must belong to the same novel.
    """
    return 201, _add_comment(request, payload, novel_slug)


@router.get(
    "novels/{slug:novel_slug}/{slug:source_slug}/chapter/{int:chapter_number}/comments/",
    response=CommentThreadPage,
    operation_id="novels_chapter_comments_retrieve",
    url_name="chapter_comments",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def chapter_comments(
    request: HttpRequest, novel_slug: str, source_slug: str, chapter_number: int
) -> Page[CommentThread]:
    """Get comments for a specific chapter across all sources of the novel"""
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    get_chapter_or_404(source, chapter_number)

    # Every source of the novel carries its own copy of this chapter number;
    # the commented chapter is shared across them, so one query covers them all.
    return _threaded_page(
        request, CommentModel.objects.for_chapter_number(novel.id, chapter_number)
    )


@router.post(
    "novels/{slug:novel_slug}/{slug:source_slug}/chapter/{int:chapter_number}/comments/add/",
    response={201: Comment},
    operation_id="novels_chapter_comments_add_create",
    url_name="add_chapter_comment",
    tags=["novels"],
    auth=OptionalAuth(),
    exclude_unset=True,
)
def add_chapter_comment(
    request: HttpRequest,
    novel_slug: str,
    source_slug: str,
    chapter_number: int,
    payload: AddCommentInputRequest,
) -> tuple[int, Comment]:
    """Add a comment to a novel or a chapter.
    If source_slug and chapter_number are provided, it's a chapter comment.
    Otherwise, it's a novel comment. A ``parent_id`` makes it a reply, which
    must belong to the same novel.
    """
    return 201, _add_comment(request, payload, novel_slug, source_slug, chapter_number)


@router.post(
    "comments/{uuid:comment_id}/vote/",
    response=CommentVoteSummary,
    operation_id="comments_vote_create",
    url_name="vote_comment",
    tags=["comments"],
    auth=OptionalAuth(),
)
def vote_comment(
    request: HttpRequest, comment_id: UUID, payload: VoteOnCommentInputRequest
) -> CommentVoteSummary:
    """Vote on a comment (upvote or downvote)."""
    client_ip = get_client_ip(request)
    # An authenticated vote is keyed by its user and stores no IP; a guest vote
    # stays IP-keyed (its row carries no user, so no account ever reads it
    # back as its own).
    user = cast("CustomUser | None", request_user(request))
    if user is None and not client_ip:
        raise DrfValidationError("Could not identify the voter.")

    comment, user_vote = vote_on_comment(
        comment_id, payload.vote_type.value, user=user, client_ip=client_ip
    )
    return CommentVoteSummary(
        upvotes=comment.upvotes,
        downvotes=comment.downvotes,
        vote_score=comment.vote_score,
        id=comment.id,
        user_vote=user_vote,
    )


@router.put(
    "comments/{uuid:comment_id}/edit/",
    response=Comment,
    operation_id="comments_edit_update",
    url_name="edit_comment",
    tags=["comments"],
    exclude_unset=True,
)
def edit_comment(
    request: HttpRequest, comment_id: UUID, payload: EditCommentInputRequest
) -> Comment:
    """Edit a comment. Only the comment owner can edit it."""
    # Protected by the NinjaAPI default auth; request_user unwraps it.
    user = cast(CustomUser, request_user(request))
    comment = get_object_or_404(
        CommentModel.objects.select_related(
            "chapter__novel_from_source__external_source"
        ),
        id=comment_id,
    )

    # Only the comment owner can edit it (authentication is enforced by auth=).
    if comment.user != user:
        raise PermissionDenied("You can only edit your own comments")

    # Update comment fields. An absent flag keeps the current value (a
    # present null never reaches here: the payload schema rejects it).
    comment.message = payload.message
    if payload.contains_spoiler is not None:
        comment.contains_spoiler = payload.contains_spoiler
    comment.edited = True
    comment.save()

    # Return the updated comment using the appropriate serializer. The thread
    # maps are empty so the subtree is not walked; the frontend keeps its
    # cached replies.
    return _polymorphic(_single_comment(comment, request))
