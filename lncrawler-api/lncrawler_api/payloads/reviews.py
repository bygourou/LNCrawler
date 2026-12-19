"""Review and review-reaction payloads (replacing ``ReviewSerializer`` and ``ReactionSerializer``)."""

from typing import Any, ClassVar

from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads._repr import datetime_iso, uuid_str
from lncrawler_api.payloads.users import UserPayload
from lncrawler_api.utils.ip_utils import get_client_ip


class ReactionPayload(ProfiledPayload[ReviewReaction]):
    default_profile = "default"
    profiles: ClassVar[dict[str, list[str]]] = {
        "default": ["id", "reaction"],
    }

    def get_id(self, obj: ReviewReaction) -> str | None:
        return uuid_str(obj.id)

    def get_reaction(self, obj: ReviewReaction) -> str:
        return obj.reaction


class ReviewPayload(ProfiledPayload[Review]):
    """``card`` is the home feed's review card; ``detail`` adds reactions and counts (default)."""

    default_profile = "detail"
    profiles: ClassVar[dict[str, list[str]]] = {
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

    def get_id(self, obj: Review) -> str | None:
        return uuid_str(obj.id)

    def get_novel_title(self, obj: Review) -> str | None:
        canonical = obj.novel.canonical_source
        if obj.novel.canonical_source_id and canonical is not None:
            return canonical.title
        return None

    def get_novel_slug(self, obj: Review) -> str:
        return obj.novel.slug

    def get_user(self, obj: Review) -> dict[str, Any]:
        return self.child(UserPayload, profile="compact").build(obj.user)

    def get_title(self, obj: Review) -> str:
        return str(obj.title)

    def get_content(self, obj: Review) -> str:
        return str(obj.content)

    def get_rating(self, obj: Review) -> int:
        return int(obj.rating)

    def get_created_at(self, obj: Review) -> str | None:
        return datetime_iso(obj.created_at)

    def get_updated_at(self, obj: Review) -> str | None:
        return datetime_iso(obj.updated_at)

    def get_reaction_count(self, obj: Review) -> int:
        return int(obj.get_reaction_count)

    def get_reactions(self, obj: Review) -> list[dict[str, Any]]:
        return self.child(ReactionPayload).build_many(obj.reactions.all())  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin

    def get_current_user_reaction(self, obj: Review) -> dict[str, Any] | None:
        """Get the current user's reaction to this review, if any"""
        request = self.context.get("request")
        if not request:
            return None

        # Use the prefetched reactions to avoid a query per review
        if request.user.is_authenticated:
            for reaction in obj.reactions.all():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
                if reaction.user_id == request.user.id:
                    return self.child(ReactionPayload).build(reaction)
            return None

        # For anonymous users, check by IP address
        ip_address = get_client_ip(request)
        for reaction in obj.reactions.all():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            if reaction.user_id is None and reaction.ip_address == ip_address:
                return self.child(ReactionPayload).build(reaction)

        return None
