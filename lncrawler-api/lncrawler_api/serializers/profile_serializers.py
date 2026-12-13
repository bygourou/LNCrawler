from rest_framework import serializers

from lncrawler_api.models.users_models import Friendship
from lncrawler_api.serializers.users_serializers import UserSerializer


class FriendshipSerializer(serializers.ModelSerializer[Friendship]):
    requester = UserSerializer(read_only=True, profile="compact")
    addressee = UserSerializer(read_only=True, profile="compact")

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Friendship
        fields = ("id", "requester", "addressee", "status", "created_at")
        read_only_fields = fields
