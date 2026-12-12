from typing import Any

from rest_framework import serializers

from ..models.chat_models import ChatMessage
from .users_serializers import UserSerializer

PARENT_PREVIEW_LENGTH = 200


class ChatMessageSerializer(serializers.ModelSerializer[ChatMessage]):
    """Serializes a chat message, with a short preview of the message it replies to."""

    user = UserSerializer(read_only=True, profile="compact")
    parent: Any = serializers.SerializerMethodField()  # ty: ignore[invalid-assignment] -- DRF declared SerializerMethodField; ty reads the inherited Field.parent attribute instead

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ChatMessage
        fields = (
            "id",
            "author_name",
            "message",
            "contains_spoiler",
            "created_at",
            "edited",
            "user",
            "parent",
        )
        read_only_fields = ("id", "created_at", "edited")

    def get_parent(self, obj: ChatMessage) -> dict[str, str] | None:
        parent = obj.parent
        if not parent:
            return None
        return {
            "id": str(parent.id),
            "author_name": parent.author_name,
            "message": parent.message[:PARENT_PREVIEW_LENGTH],
        }
