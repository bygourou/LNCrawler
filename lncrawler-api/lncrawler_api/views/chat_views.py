from uuid import UUID

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
from lncrawler_api.models.chat_models import ChatMessage
from lncrawler_api.pagination import PAGE_PARAMETERS, page_serializer, paginate
from lncrawler_api.serializers.chat_serializers import (
    AddChatMessageInputSerializer,
    ChatMessageSerializer,
    EditChatMessageInputSerializer,
)
from lncrawler_api.utils import InvalidAuthoring, get_client_ip


@extend_schema(
    parameters=PAGE_PARAMETERS,
    responses={200: page_serializer(ChatMessageSerializer)},
)
@api_view(["GET"])
def list_chat(request: Request) -> Response:
    """List chat messages, newest first, in the shared paginated envelope."""
    messages = ChatMessage.objects.select_related("parent", "user")
    return paginate(
        request, messages, ChatMessageSerializer, page_size=100, max_page_size=100
    )


@extend_schema(
    request=AddChatMessageInputSerializer,
    responses={201: ChatMessageSerializer},
)
@api_view(["POST"])
def add_chat_message(request: Request) -> Response:
    """Post a chat message, optionally as a reply to an existing one."""
    input_serializer = AddChatMessageInputSerializer(
        data=request.data, context={"request": request}
    )
    input_serializer.is_valid(raise_exception=True)
    validated = input_serializer.validated_data
    parent_id = validated.get("parent_id")

    parent = None
    if parent_id:
        try:
            parent = ChatMessage.objects.get(id=parent_id)
        except ChatMessage.DoesNotExist:
            raise InvalidAuthoring("Parent message not found") from None

    user_instance = validated.get("user")
    chat_message = ChatMessage.objects.create(
        user=user_instance,
        author_name=validated["author_name"],
        message=validated["message"],
        contains_spoiler=validated.get("contains_spoiler", False),
        ip_address=get_client_ip(request),
        parent=parent,
    )

    serializer = ChatMessageSerializer(chat_message, context={"request": request})
    return Response(serializer.data, status=status.HTTP_201_CREATED)


@extend_schema(
    request=EditChatMessageInputSerializer,
    responses={200: ChatMessageSerializer},
)
@api_view(["PUT"])
@permission_classes([IsAuthenticated])
def edit_chat_message(request: Request, message_id: UUID) -> Response:
    """Edit the text of a chat message. Only the message's registered author can edit it."""
    chat_message = get_object_or_404(ChatMessage, id=message_id)

    if chat_message.user_id is None or chat_message.user_id != request.user.pk:
        raise PermissionDenied("You can only edit your own messages")

    input_serializer = EditChatMessageInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)

    chat_message.message = input_serializer.validated_data["message"]
    chat_message.edited = True
    chat_message.save(update_fields=["message", "edited"])

    serializer = ChatMessageSerializer(chat_message, context={"request": request})
    return Response(serializer.data, status=status.HTTP_200_OK)
