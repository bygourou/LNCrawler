from typing import Any, ClassVar

from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.serializers.mixins import ProfileFieldsMixin
from lncrawler_api.serializers.users_serializers import UserSerializer
from lncrawler_api.utils.ip_utils import get_client_ip


class ReactionSerializer(serializers.ModelSerializer[ReviewReaction]):
    """Simplified serializer for reactions shown in review listings"""

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReviewReaction
        fields = ("id", "reaction")
        read_only_fields = ("id",)


class ReviewSerializer(ProfileFieldsMixin, serializers.ModelSerializer[Review]):
    """
    Serializes a review through one of two profiles.

    ``detail`` includes reactions and counts (default); ``card`` is the core
    review card the home feed renders.
    """

    user = UserSerializer(read_only=True, profile="compact")
    reactions = ReactionSerializer(many=True, read_only=True)
    novel_title = serializers.SerializerMethodField()
    novel_slug = serializers.CharField(source="novel.slug", read_only=True)
    reaction_count = serializers.IntegerField(
        source="get_reaction_count", read_only=True
    )
    current_user_reaction = serializers.SerializerMethodField()

    default_profile = "detail"
    field_profiles: ClassVar[dict[str, list[str]]] = {
        "card": [
            "id",
            "novel_title",
            "novel_slug",
            "user",
            "title",
            "content",
            "rating",
            "created_at",
        ],
        "detail": [
            "id",
            "novel_title",
            "novel_slug",
            "user",
            "title",
            "content",
            "rating",
            "created_at",
            "updated_at",
            "reaction_count",
            "reactions",
            "current_user_reaction",
        ],
    }

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Review
        read_only_fields = ("id", "created_at", "updated_at", "reaction_count")

    def get_novel_title(self, obj: Review) -> str | None:
        canonical = obj.novel.canonical_source
        if obj.novel.canonical_source_id and canonical is not None:
            return canonical.title
        return None

    def get_current_user_reaction(self, obj: Review) -> ReturnDict[str, Any] | None:
        """Get the current user's reaction to this review, if any"""
        request = self.context.get("request")
        if not request:
            return None

        # Use the prefetched reactions to avoid a query per review
        if request.user.is_authenticated:
            for reaction in obj.reactions.all():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
                if reaction.user_id == request.user.id:
                    return ReactionSerializer(reaction).data
            return None

        # For anonymous users, check by IP address
        ip_address = get_client_ip(request)
        for reaction in obj.reactions.all():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            if reaction.user_id is None and reaction.ip_address == ip_address:
                return ReactionSerializer(reaction).data

        return None


class ReviewCreateSerializer(serializers.ModelSerializer[Review]):
    """Serializer for creating and updating reviews"""

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Review
        fields = ("title", "content", "rating")

    def validate_rating(self, value: int) -> int:
        if value < 1 or value > 5:
            raise serializers.ValidationError("Rating must be between 1 and 5.")
        return value


class ReactionCreateSerializer(serializers.ModelSerializer[ReviewReaction]):
    """Serializer for adding reactions to reviews"""

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReviewReaction
        fields = ("reaction",)

    def validate_reaction(self, value: str) -> str:
        valid_reactions = [choice[0] for choice in ReviewReaction.REACTION_CHOICES]
        if value not in valid_reactions:
            raise serializers.ValidationError(
                f"Invalid reaction. Must be one of: {valid_reactions}"
            )
        return value
