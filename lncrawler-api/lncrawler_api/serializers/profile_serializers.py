from typing import Any, cast

from rest_framework import serializers

from lncrawler_api.models.comments_models import Comment
from lncrawler_api.models.users_models import Friendship, ProfilePinnedNovel
from lncrawler_api.serializers.comments_serializers import CommentSerializer
from lncrawler_api.serializers.users_serializers import UserSerializer


class FriendshipSerializer(serializers.ModelSerializer[Friendship]):
    requester = UserSerializer(read_only=True, profile="compact")
    addressee = UserSerializer(read_only=True, profile="compact")

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Friendship
        fields = ("id", "requester", "addressee", "status", "created_at")
        read_only_fields = fields


class ProfilePinnedNovelSerializer(serializers.ModelSerializer[ProfilePinnedNovel]):
    """One novel pinned on a public profile, as returned by the pin endpoint."""

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ProfilePinnedNovel
        fields = ("id", "novel", "position", "created_at")
        read_only_fields = fields


class ProfileCommentSerializer(CommentSerializer):
    """A profile-tab comment, for use through ``paginate``.

    The view resolves each page's reply trees and the viewer's votes in bulk
    and attaches them to the comment objects (``_profile_replies`` /
    ``_profile_user_vote``) before the paginator hands them over, so the
    nested serialization stays query-free without a serializer context.
    """

    default_profile = "profile"

    def get_replies(self, obj: Comment) -> list[Any]:
        replies = getattr(obj, "_profile_replies", None)
        if replies is None:
            return super().get_replies(obj)
        return [
            ProfileCommentSerializer(reply, context=self.context).data
            for reply in replies
        ]

    def get_user_vote(self, obj: Comment) -> str | None:
        if hasattr(obj, "_profile_user_vote"):
            return cast("str | None", obj._profile_user_vote)
        return super().get_user_vote(obj)
