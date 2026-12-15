"""Review and review-reaction transitions.

Shared by the reviews router (``/novels/<slug>/reviews/`` and
``/reviews/...``) and the public-profile reviews tab; the home domain
keeps rendering reviews through the DRF ``ReviewSerializer`` until its
own port.
Error bodies and status codes are the DRF originals': the duplicate
guard and the missing-IP guard are DRF validation errors and the
ownership guard is DRF ``PermissionDenied``, all rendered by the
handlers in ``api_project.ninja_api``.
"""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as DrfValidationError

from auth_app.models import CustomUser
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.utils import resolve_novel_slug

__all__ = [
    "add_reaction_row",
    "checked_novel_for_add",
    "create_review",
    "delete_review",
    "get_owned_review",
    "list_reviews_queryset",
    "remove_reaction_row",
    "update_review",
]

_DUPLICATE_MESSAGE = (
    "You have already reviewed this novel. Edit your existing review instead."
)
_OWNERSHIP_MESSAGE = "You can only modify your own reviews."


def list_reviews_queryset(novel_slug: str) -> QuerySet[Review]:
    """All reviews for a novel, with everything the payload reads loaded."""
    novel = resolve_novel_slug(novel_slug)
    return (
        Review.objects.filter(novel=novel)
        .select_related("user", "novel__canonical_source")
        .prefetch_related("reactions__user")
    )


def _load(review_id: UUID) -> Review:
    """One review reloaded with the relations its payload reads."""
    return (
        Review.objects.select_related("user", "novel__canonical_source")
        .prefetch_related("reactions__user")
        .get(id=review_id)
    )


def checked_novel_for_add(user: CustomUser, novel_slug: str) -> Novel:
    """Resolve the novel and apply the one-review-per-user guard.

    Kept as its own step (before body validation, as in the DRF view) so
    the router can slot the non-object/missing-field checks between the
    guard and the actual creation.
    """
    novel = resolve_novel_slug(novel_slug)
    if Review.objects.filter(novel=novel, user=user).exists():
        raise DrfValidationError(_DUPLICATE_MESSAGE)
    return novel


def create_review(
    user: CustomUser, novel: Novel, *, title: str, content: str, rating: int
) -> Review:
    """Create the review row and return it loaded for serialization."""
    review = Review.objects.create(
        novel=novel, user=user, title=title, content=content, rating=rating
    )
    return _load(review.id)


def get_owned_review(user: CustomUser, review_id: UUID) -> Review:
    """The review, once the caller is known to own it (404 then 403, as DRF)."""
    review = get_object_or_404(Review, id=review_id)
    if review.user_id != user.pk:
        raise PermissionDenied(_OWNERSHIP_MESSAGE)
    return review


def update_review(review: Review, fields: Mapping[str, Any]) -> Review:
    """Apply the present fields (possibly none) and save, as the DRF PUT did."""
    for name, value in fields.items():
        setattr(review, name, value)
    review.save()
    return _load(review.id)


def delete_review(user: CustomUser, review_id: UUID) -> None:
    """Delete the caller's own review."""
    get_owned_review(user, review_id).delete()


def _existing_reaction(
    review: Review, user: CustomUser | None, ip_address: str | None
) -> ReviewReaction | None:
    """The caller's current reaction on the review, by user or by IP."""
    if user is not None:
        return ReviewReaction.objects.filter(review=review, user=user).first()
    return ReviewReaction.objects.filter(
        review=review, ip_address=ip_address, user__isnull=True
    ).first()


def add_reaction_row(
    user: CustomUser | None,
    ip_address: str | None,
    review_id: UUID,
    reaction_type: str,
) -> tuple[ReviewReaction | None, int]:
    """Toggle the caller's reaction: same removes (204), different
    updates (200), none creates (201). Returns the row (``None`` on the
    toggle-off path) and the HTTP status."""
    review = get_object_or_404(Review, id=review_id)
    if not ip_address:
        raise DrfValidationError("Could not determine client IP address")

    existing = _existing_reaction(review, user, ip_address)
    if existing is not None:
        if existing.reaction == reaction_type:
            existing.delete()
            return None, 204
        existing.reaction = reaction_type
        existing.save()
        return existing, 200

    reaction = ReviewReaction.objects.create(
        review=review,
        user=user,
        ip_address=ip_address,
        reaction=reaction_type,
    )
    return reaction, 201


def remove_reaction_row(
    user: CustomUser | None, ip_address: str | None, review_id: UUID
) -> None:
    """Delete the caller's reaction (404 when they have none)."""
    review = get_object_or_404(Review, id=review_id)
    if user is not None:
        reaction = get_object_or_404(ReviewReaction, review=review, user=user)
    else:
        reaction = get_object_or_404(
            ReviewReaction, review=review, ip_address=ip_address, user__isnull=True
        )
    reaction.delete()
