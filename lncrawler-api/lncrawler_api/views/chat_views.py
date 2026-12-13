from typing import Any, cast
from uuid import UUID

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response

from lncrawler_api.models.chat_models import ChatMessage
from lncrawler_api.serializers.chat_serializers import ChatMessageSerializer
from lncrawler_api.utils import get_client_ip, resolve_author, validate_message
from lncrawler_api.utils.pagination import paginated_response


@api_view(["GET"])
def list_chat(request: Request) -> Response:
    """List chat messages, newest first. Envelope: {count, total_pages, current_page, results}."""
    messages = ChatMessage.objects.select_related("parent", "user")
    return paginated_response(
        request, messages, ChatMessageSerializer, default_size=100, max_size=100
    )


@api_view(["POST"])
def add_chat_message(request: Request) -> Response:
    """Post a chat message, optionally as a reply to an existing one."""
    data = cast(dict[str, Any], request.data)
    parent_id = data.get("parent_id")
    message = data.get("message")
    author_name = data.get("author_name")
    contains_spoiler = bool(data.get("contains_spoiler", False))

    try:
        user_instance, author_name = resolve_author(request, author_name)
    except ValidationError as exc:
        return Response({"error": exc.messages[0]}, status=status.HTTP_400_BAD_REQUEST)

    try:
        message = validate_message(message)
    except ValidationError as exc:
        return Response({"error": exc.messages[0]}, status=status.HTTP_400_BAD_REQUEST)

    parent = None
    if parent_id:
        try:
            parent = ChatMessage.objects.get(id=parent_id)
        except ChatMessage.DoesNotExist, ValidationError, ValueError:
            return Response(
                {"error": "Parent message not found"},
                status=status.HTTP_400_BAD_REQUEST,
            )

    chat_message = ChatMessage.objects.create(
        user=user_instance,
        author_name=author_name,
        message=message,
        contains_spoiler=contains_spoiler,
        ip_address=get_client_ip(request),
        parent=parent,
    )

    serializer = ChatMessageSerializer(chat_message, context={"request": request})
    return Response(serializer.data, status=status.HTTP_201_CREATED)


@api_view(["PUT"])
def edit_chat_message(request: Request, message_id: UUID) -> Response:
    """Edit the text of a chat message. Only the message's registered author can edit it."""
    if not request.user.is_authenticated:
        return Response(
            {"error": "You must be logged in to edit a message"},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    chat_message = get_object_or_404(ChatMessage, id=message_id)

    if chat_message.user_id is None or chat_message.user_id != request.user.pk:
        return Response(
            {"error": "You can only edit your own messages"},
            status=status.HTTP_403_FORBIDDEN,
        )

    try:
        message = validate_message(cast(dict[str, Any], request.data).get("message"))
    except ValidationError as exc:
        return Response({"error": exc.messages[0]}, status=status.HTTP_400_BAD_REQUEST)

    chat_message.message = message
    chat_message.edited = True
    chat_message.save(update_fields=["message", "edited"])

    serializer = ChatMessageSerializer(chat_message, context={"request": request})
    return Response(serializer.data, status=status.HTTP_200_OK)
