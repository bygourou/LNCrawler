from typing import Any

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from lncrawler_api.models.chat_models import ChatMessage
from lncrawler_api.serializers.fields import AuthorResolutionSerializer
from lncrawler_api.serializers.users_serializers import UserSerializer
from lncrawler_api.utils.authoring import MAX_MESSAGE_LENGTH

PARENT_PREVIEW_LENGTH = 200


class ChatParentPreviewSerializer(serializers.Serializer[Any]):
    """Shape of the ``parent`` preview embedded in a chat message."""

    id = serializers.UUIDField(read_only=True)
    author_name = serializers.CharField(read_only=True)
    message = serializers.CharField(read_only=True)


class ChatMessageSerializer(serializers.ModelSerializer[ChatMessage]):
    """Serializes a chat message, with a short preview of the message it replies to."""

    user = UserSerializer(read_only=True, profile="compact")
    parent: Any = serializers.SerializerMethodField(allow_null=True)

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

    @extend_schema_field(ChatParentPreviewSerializer)
    def get_parent(self, obj: ChatMessage) -> dict[str, str] | None:
        parent = obj.parent
        if not parent:
            return None
        return {
            "id": str(parent.id),
            "author_name": parent.author_name,
            "message": parent.message[:PARENT_PREVIEW_LENGTH],
        }


class AddChatMessageInputSerializer(AuthorResolutionSerializer):
    message = serializers.CharField(max_length=MAX_MESSAGE_LENGTH)
    author_name = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        trim_whitespace=True,
    )
    contains_spoiler = serializers.BooleanField(required=False, default=False)
    parent_id = serializers.UUIDField(required=False, allow_null=True)


class EditChatMessageInputSerializer(serializers.Serializer[Any]):
    message = serializers.CharField(max_length=MAX_MESSAGE_LENGTH)
