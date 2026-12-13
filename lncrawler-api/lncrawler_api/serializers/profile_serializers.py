from typing import Any

from rest_framework import serializers

from lncrawler_api.models.users_models import Friendship, ProfilePinnedNovel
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


class ProfileCommentsPageSerializer(serializers.Serializer[Any]):
    """The paginated envelope of ``user_comments``. ``results`` carries the
    comment page the view already serialized in bulk (with its replies and
    the viewer's votes resolved), so the envelope stays a plain wrapper."""

    count = serializers.IntegerField(read_only=True)
    total_pages = serializers.IntegerField(read_only=True)
    current_page = serializers.IntegerField(read_only=True)
    results = serializers.SerializerMethodField()

    def get_results(self, obj: dict[str, Any]) -> Any:
        return obj["results"]
