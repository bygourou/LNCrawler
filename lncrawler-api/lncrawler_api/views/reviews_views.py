from typing import cast
from uuid import UUID

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
from auth_app.models import CustomUser
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.pagination import PAGE_PARAMETERS, page_serializer, paginate
from lncrawler_api.serializers.reviews_serializers import (
    ReactionCreateSerializer,
    ReactionSerializer,
    ReviewCreateSerializer,
    ReviewSerializer,
)
from lncrawler_api.utils import resolve_novel_slug
from lncrawler_api.utils.ip_utils import get_client_ip


@extend_schema(
    parameters=PAGE_PARAMETERS,
    responses={200: page_serializer(ReviewSerializer)},
)
@api_view(["GET"])
def novel_reviews(request: Request, novel_slug: str) -> Response:
    """Get all reviews for a novel, in the shared paginated envelope."""
    novel = resolve_novel_slug(novel_slug)
    reviews = (
        Review.objects.filter(novel=novel)
        .select_related("user", "novel__canonical_source")
        .prefetch_related("reactions__user")
    )
    return paginate(request, reviews, ReviewSerializer, page_size=4, max_page_size=50)


@extend_schema(
    request=ReviewCreateSerializer,
    responses={201: ReviewSerializer},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def add_review(request: Request, novel_slug: str) -> Response:
    """Add a new review for a novel"""
    novel = resolve_novel_slug(novel_slug)

    # Check if user already reviewed this novel
    if Review.objects.filter(novel=novel, user=cast(CustomUser, request.user)).exists():
        raise ValidationError(
            "You have already reviewed this novel. Edit your existing review instead."
        )

    serializer = ReviewCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    review = serializer.save(novel=novel, user=cast(CustomUser, request.user))
    response_serializer = ReviewSerializer(review, context={"request": request})
    return Response(response_serializer.data, status=status.HTTP_201_CREATED)


@extend_schema(
    methods=["PUT"],
    request=ReviewCreateSerializer,
    responses={200: ReviewSerializer},
)
@extend_schema(methods=["DELETE"], responses={204: None})
@api_view(["PUT", "DELETE"])
@permission_classes([IsAuthenticated])
def review_detail(request: Request, review_id: UUID) -> Response:
    """Update or delete a specific review"""
    review = get_object_or_404(Review, id=review_id)

    # Only the review author can modify or delete
    if review.user != request.user:
        raise PermissionDenied("You can only modify your own reviews.")

    if request.method == "PUT":
        serializer = ReviewCreateSerializer(review, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        response_serializer = ReviewSerializer(review, context={"request": request})
        return Response(response_serializer.data)

    review.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    request=ReactionCreateSerializer,
    responses={
        201: ReactionSerializer,
        200: ReactionSerializer,
        204: None,
    },
)
@api_view(["POST"])
def add_reaction(request: Request, review_id: UUID) -> Response:
    """Add or update a reaction to a review"""
    review = get_object_or_404(Review, id=review_id)
    ip_address = get_client_ip(request)

    if not ip_address:
        raise ValidationError("Could not determine client IP address")

    serializer = ReactionCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    reaction_type = serializer.validated_data["reaction"]

    # Check for existing reaction
    if request.user.is_authenticated:
        existing_reaction = ReviewReaction.objects.filter(
            review=review, user=request.user
        ).first()
    else:
        existing_reaction = ReviewReaction.objects.filter(
            review=review, ip_address=ip_address, user__isnull=True
        ).first()

    if existing_reaction:
        if existing_reaction.reaction == reaction_type:
            # Same reaction - remove it
            existing_reaction.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        else:
            # Different reaction - update it
            existing_reaction.reaction = reaction_type
            existing_reaction.save()
            return Response(ReactionSerializer(existing_reaction).data)
    else:
        # New reaction
        reaction = ReviewReaction.objects.create(
            review=review,
            user=request.user if request.user.is_authenticated else None,
            ip_address=ip_address,
            reaction=reaction_type,
        )
        return Response(
            ReactionSerializer(reaction).data, status=status.HTTP_201_CREATED
        )


@extend_schema(responses={204: None})
@api_view(["DELETE"])
def remove_reaction(request: Request, review_id: UUID) -> Response:
    """Remove a reaction from a review"""
    review = get_object_or_404(Review, id=review_id)
    ip_address = get_client_ip(request)

    if request.user.is_authenticated:
        reaction = get_object_or_404(ReviewReaction, review=review, user=request.user)
    else:
        reaction = get_object_or_404(
            ReviewReaction, review=review, ip_address=ip_address, user__isnull=True
        )

    reaction.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
