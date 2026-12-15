"""Reviews and review reactions as Django Ninja operations.

Ported wholesale from DRF (``views/reviews_views.py``) so no part of the
resource is split across frameworks. Operation ids, tags, url names,
descriptions, response shapes and error bodies are pinned to the DRF
originals; see ``api_project.ninja_api`` for the shared auth/error glue
and ``lncrawler_api.pagination`` for the shared envelope. The
transitions themselves live in ``lncrawler_api.services.reviews``; the
DRF ``ReviewSerializer`` stays for the home domain that still renders
reviews through it (the public-profile tab reuses this router's mapper).

Auth: listing and reacting are optional-auth operations (DRF's
``AllowAny`` with the requesting user read opportunistically: the
payload's ``current_user_reaction`` and the reaction identity are
user-or-IP, a present-but-invalid token still 401s, session writes
still get the CSRF check); adding and the detail PUT/DELETE are
protected (the NinjaAPI default) plus the ownership check, exactly
like DRF's ``IsAuthenticated``.

``page``/``page_size`` are declared for the schema only (see
``paginate_items``): Ninja must not validate them, or pydantic would
rewrite the strict 400 texts the shared paginator owns.
"""

import json
from typing import cast
from uuid import UUID

from django.http import HttpRequest
from ninja import Router
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.models.reviews_models import Review as ReviewModel
from lncrawler_api.models.reviews_models import ReviewReaction as ReviewReactionModel
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.schemas.reviews import (
    RatingEnum,
    Reaction,
    ReactionCreateRequest,
    ReviewCreateRequest,
    ReviewDetail,
    ReviewDetailPage,
    ReviewReactionEnum,
)
from lncrawler_api.services.reviews import (
    add_reaction_row,
    checked_novel_for_add,
    create_review,
    delete_review,
    get_owned_review,
    list_reviews_queryset,
    remove_reaction_row,
    update_review,
)
from lncrawler_api.utils.ip_utils import get_client_ip
from lncrawler_api.utils.media_utils import absolute_media_url

router = Router()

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

_REVIEW_FIELDS = ("title", "content", "rating")


def _user(request: HttpRequest) -> CustomUser:
    # request_user reads Ninja's auth result (request.auth), not
    # request.user: with token auth, request.user stays anonymous.
    return cast(CustomUser, request_user(request))


def _current_user(request: HttpRequest) -> CustomUser | None:
    """The authenticated user, or None for an anonymous request."""
    return cast("CustomUser | None", request_user(request))


def _reject_non_object_body(request: HttpRequest) -> None:
    """DRF's Serializer ``invalid`` error for a non-object JSON body.

    ``ReviewCreateRequest`` is runtime-optional (the PUT applies it
    partially), so Ninja silently falls back to the defaults for
    ``[]``/``"x"``/``123``/``true``; DRF rejected them before saving.
    A blank body keeps the defaults (DRF parsed it as ``{}``).
    Malformed JSON never reaches here (Ninja parses it up front), and
    ``null`` is DRF's separate "No data provided" message.
    """
    raw = request.body or b""
    if not raw.strip():
        return
    try:
        parsed = json.loads(raw)
    except ValueError:
        return
    if isinstance(parsed, dict):
        return
    if parsed is None:
        message = "No data provided"
    else:
        message = (
            f"Invalid data. Expected a dictionary, but got {type(parsed).__name__}."
        )
    raise DrfValidationError({"non_field_errors": [message]}, code="invalid")


def _require_present_fields(payload: ReviewCreateRequest) -> None:
    """The POST half of DRF's required-field errors (the schema is
    runtime-optional for the PUT's sake, see ``schemas.reviews``)."""
    errors = {
        field: ["This field is required."]
        for field in _REVIEW_FIELDS
        if field not in payload.model_fields_set
    }
    if errors:
        raise DrfValidationError(errors)


def _present_fields(payload: ReviewCreateRequest) -> dict[str, object]:
    """The fields the client actually sent (the PUT's partial subset)."""
    return {
        field: getattr(payload, field)
        for field in _REVIEW_FIELDS
        if field in payload.model_fields_set
    }


def _user_compact(user: CustomUser, request: HttpRequest) -> UserCompact:
    pic = user.profile_pic
    return UserCompact(
        id=user.id,
        username=user.username,
        profile_pic=absolute_media_url(pic.url if pic else None, {"request": request}),
    )


def _reaction(reaction: ReviewReactionModel) -> Reaction:
    return Reaction(id=reaction.id, reaction=ReviewReactionEnum(reaction.reaction))


def _review(
    review: ReviewModel,
    request: HttpRequest,
    viewer: CustomUser | None,
    ip_address: str | None,
) -> ReviewDetail:
    # Both querysets that feed this mapper prefetch the reactions, so
    # these reads are cache hits; the viewer's reaction is the same
    # user-or-IP lookup the DRF serializer's method field did.
    reaction_rows = list(review.reactions.all())  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    reactions = [_reaction(row) for row in reaction_rows]
    current: Reaction | None = None
    for row, shaped in zip(reaction_rows, reactions, strict=True):
        if viewer is not None:
            if row.user_id == viewer.id:
                current = shaped
                break
        elif row.user_id is None and row.ip_address == ip_address:
            current = shaped
            break
    novel = review.novel
    canonical = novel.canonical_source if novel.canonical_source_id else None
    return ReviewDetail(
        id=review.id,
        novel_title=canonical.title if canonical is not None else None,
        novel_slug=novel.slug,
        user=_user_compact(review.user, request),
        title=review.title,
        content=review.content,
        rating=RatingEnum(review.rating),
        created_at=review.created_at,
        updated_at=review.updated_at,
        reaction_count=len(reactions),
        reactions=reactions,
        current_user_reaction=current,
    )


@router.get(
    "novels/{slug:novel_slug}/reviews/",
    response=ReviewDetailPage,
    operation_id="novels_reviews_retrieve",
    url_name="novel_reviews",
    tags=["novels"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def list_novel_reviews(request: HttpRequest, novel_slug: str) -> Page[ReviewDetail]:
    """Get all reviews for a novel, in the shared paginated envelope."""
    viewer = _current_user(request)
    ip_address = get_client_ip(request)
    reviews = list_reviews_queryset(novel_slug)
    page = paginate_items(request, reviews, page_size=4, max_page_size=50)
    return page.to_page(
        ReviewDetailPage,
        results=[_review(review, request, viewer, ip_address) for review in page.items],
    )


@router.post(
    "novels/{slug:novel_slug}/reviews/add/",
    response={201: ReviewDetail},
    operation_id="novels_reviews_add_create",
    url_name="add_review",
    tags=["novels"],
)
def add_review(
    request: HttpRequest, novel_slug: str, payload: ReviewCreateRequest
) -> tuple[int, ReviewDetail]:
    """Add a new review for a novel"""
    user = _user(request)
    # DRF order: novel lookup, duplicate guard, then body parsing.
    novel = checked_novel_for_add(user, novel_slug)
    _reject_non_object_body(request)
    _require_present_fields(payload)
    fields = _present_fields(payload)
    review = create_review(
        user,
        novel,
        title=cast(str, fields["title"]),
        content=cast(str, fields["content"]),
        rating=cast(int, fields["rating"]),
    )
    return 201, _review(review, request, user, get_client_ip(request))


@router.put(
    "reviews/{uuid:review_id}/",
    response=ReviewDetail,
    operation_id="reviews_update",
    url_name="review_detail",
    tags=["reviews"],
)
def update_review_view(
    request: HttpRequest, review_id: UUID, payload: ReviewCreateRequest
) -> ReviewDetail:
    """Update or delete a specific review"""
    user = _user(request)
    # DRF order: lookup, ownership, then body parsing; the PUT is a
    # partial update (only the sent fields change).
    review = get_owned_review(user, review_id)
    _reject_non_object_body(request)
    updated = update_review(review, _present_fields(payload))
    return _review(updated, request, user, get_client_ip(request))


@router.delete(
    "reviews/{uuid:review_id}/",
    response={204: None},
    operation_id="reviews_destroy",
    url_name="review_detail",
    tags=["reviews"],
)
def delete_review_view(request: HttpRequest, review_id: UUID) -> tuple[int, None]:
    """Update or delete a specific review"""
    delete_review(_user(request), review_id)
    return 204, None


@router.post(
    "reviews/{uuid:review_id}/reactions/add/",
    response={201: Reaction, 200: Reaction, 204: None},
    operation_id="reviews_reactions_add_create",
    url_name="add_reaction",
    tags=["reviews"],
    auth=OptionalAuth(),
)
def add_reaction(
    request: HttpRequest, review_id: UUID, payload: ReactionCreateRequest
) -> tuple[int, Reaction | None]:
    """Add or update a reaction to a review"""
    reaction, status = add_reaction_row(
        _current_user(request),
        get_client_ip(request),
        review_id,
        payload.reaction.value,
    )
    return status, _reaction(reaction) if reaction is not None else None


@router.delete(
    "reviews/{uuid:review_id}/reactions/remove/",
    response={204: None},
    operation_id="reviews_reactions_remove_destroy",
    url_name="remove_reaction",
    tags=["reviews"],
    auth=OptionalAuth(),
)
def remove_reaction_view(request: HttpRequest, review_id: UUID) -> tuple[int, None]:
    """Remove a reaction from a review"""
    remove_reaction_row(_current_user(request), get_client_ip(request), review_id)
    return 204, None
