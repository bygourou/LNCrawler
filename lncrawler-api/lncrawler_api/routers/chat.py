"""Chat messages (list, post, edit) as Django Ninja operations.

Ported wholesale from DRF (``views/chat_views.py``) so no part of the
resource is split across frameworks. Operation ids, tags, url names,
descriptions, response shapes and error bodies are pinned to the DRF
originals; see ``api_project.ninja_api`` for the shared auth/error glue
and ``lncrawler_api.pagination`` for the shared envelope.

Auth: listing and posting are optional-auth operations (anonymous
proceeds, a present-but-invalid token still 401s, session writes still
get the CSRF check -- exactly DRF's AllowAny-with-authenticators
behaviour); editing is protected (the NinjaAPI default) plus the
ownership check in the view, as DRF's ``IsAuthenticated`` was.
"""

from typing import cast
from uuid import UUID

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Router
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.models.chat_models import ChatMessage as ChatMessageModel
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.chat import (
    AddChatMessageInputRequest,
    ChatMessage,
    ChatMessagePage,
    ChatParentPreview,
    EditChatMessageInputRequest,
)
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.services.author_resolution import (
    AuthorResolutionError,
    resolve_author,
)
from lncrawler_api.utils import InvalidAuthoring
from lncrawler_api.utils.ip_utils import get_client_ip
from lncrawler_api.utils.media_utils import absolute_media_url

router = Router()

PARENT_PREVIEW_LENGTH = 200

# page/page_size are declared for the schema only (see paginate_items):
# Ninja must not validate them, or pydantic would rewrite the strict
# 400 texts the shared paginator owns. Types/descriptions match the
# old spectacular PAGE_PARAMETERS exactly.
_PAGE_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "page",
            "schema": {"type": "integer"},
            "description": "1-based page number.",
        },
        {
            "in": "query",
            "name": "page_size",
            "schema": {"type": "integer"},
            "description": "Items per page (endpoint max).",
        },
    ]
}


def _user_compact(user: CustomUser, request: HttpRequest) -> UserCompact:
    pic = user.profile_pic
    return UserCompact(
        id=user.id,
        username=user.username,
        profile_pic=absolute_media_url(pic.url if pic else None, {"request": request}),
    )


def _chat_message(message: ChatMessageModel, request: HttpRequest) -> ChatMessage:
    user = message.user
    parent = message.parent
    return ChatMessage(
        id=message.id,
        author_name=message.author_name,
        message=message.message,
        contains_spoiler=message.contains_spoiler,
        created_at=message.created_at,
        edited=message.edited,
        user=_user_compact(user, request) if user is not None else None,
        parent=ChatParentPreview(
            id=parent.id,
            author_name=parent.author_name,
            message=parent.message[:PARENT_PREVIEW_LENGTH],
        )
        if parent is not None
        else None,
    )


@router.get(
    "chat/",
    response=ChatMessagePage,
    operation_id="chat_retrieve",
    url_name="list_chat",
    tags=["chat"],
    auth=OptionalAuth(),
    openapi_extra=_PAGE_PARAMETERS,
)
def list_chat(request: HttpRequest) -> Page[ChatMessage]:
    """List chat messages, newest first, in the shared paginated envelope."""
    messages = ChatMessageModel.objects.select_related("parent", "user")
    page = paginate_items(request, messages, page_size=100, max_page_size=100)
    return page.to_page(
        ChatMessagePage,
        results=[_chat_message(message, request) for message in page.items],
    )


@router.post(
    "chat/add/",
    response={201: ChatMessage},
    operation_id="chat_add_create",
    url_name="add_chat_message",
    tags=["chat"],
    auth=OptionalAuth(),
)
def add_chat_message(
    request: HttpRequest, payload: AddChatMessageInputRequest
) -> tuple[int, ChatMessage]:
    """Post a chat message, optionally as a reply to an existing one."""
    user = request_user(request)
    try:
        resolved = resolve_author(user, payload.author_name)
    except AuthorResolutionError as exc:
        raise DrfValidationError({"author_name": [exc.message]}) from None

    parent = None
    if payload.parent_id:
        try:
            parent = ChatMessageModel.objects.get(id=payload.parent_id)
        except ChatMessageModel.DoesNotExist:
            raise InvalidAuthoring("Parent message not found") from None

    message = ChatMessageModel.objects.create(
        user=resolved.user,
        author_name=resolved.author_name,
        message=payload.message,
        contains_spoiler=payload.contains_spoiler,
        ip_address=get_client_ip(request),
        parent=parent,
    )
    return 201, _chat_message(message, request)


@router.put(
    "chat/{uuid:message_id}/edit/",
    response=ChatMessage,
    operation_id="chat_edit_update",
    url_name="edit_chat_message",
    tags=["chat"],
)
def edit_chat_message(
    request: HttpRequest, message_id: UUID, payload: EditChatMessageInputRequest
) -> ChatMessage:
    """Edit the text of a chat message. Only the message's registered author can edit it."""
    # Protected by the NinjaAPI default auth; request_user unwraps it.
    user = cast(CustomUser, request_user(request))
    message = get_object_or_404(
        ChatMessageModel.objects.select_related("parent", "user"), id=message_id
    )
    if message.user_id is None or message.user_id != user.pk:
        raise PermissionDenied("You can only edit your own messages")

    message.message = payload.message
    message.edited = True
    message.save(update_fields=["message", "edited"])

    return _chat_message(message, request)
