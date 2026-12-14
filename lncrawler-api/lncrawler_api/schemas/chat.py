"""Pydantic schemas for the chat endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``ChatMessage``, ``ChatParentPreview``, ``AddChatMessageInputRequest``,
``EditChatMessageInputRequest`` and ``ChatMessagePage`` exactly (names,
required sets, nullability, ``readOnly``), so the generated frontend
client is unchanged. Input coercion mirrors DRF's ``CharField`` /
``BooleanField`` / ``UUIDField`` including its error texts: the Ninja
validation handler turns a ``ValueError`` raised here into the field
message verbatim (see ``api_project.ninja_api``).
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.utils.authoring import MAX_MESSAGE_LENGTH

__all__ = [
    "AddChatMessageInputRequest",
    "ChatMessage",
    "ChatMessagePage",
    "ChatParentPreview",
    "EditChatMessageInputRequest",
]


def _drf_message(value: Any) -> Any:
    """DRF ``CharField`` (trim, max_length checked by pydantic) for message."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("This field may not be blank.")
        return trimmed
    return value


def _drf_author_name(value: Any) -> Any:
    """DRF ``CharField`` for author_name: nullable, blank allowed here.

    Blank is not an error at field level: author resolution treats it
    as missing (autofill for members, a 400 for anonymous requests).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return value


def _drf_bool(value: Any) -> Any:
    if value is None:
        raise ValueError("This field may not be null.")
    return value


def _drf_uuid(value: Any) -> Any:
    """DRF ``UUIDField``: UUID, int (bool included) or hex string."""
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        if isinstance(value, int):
            return UUID(int=value)
        if isinstance(value, str):
            return UUID(hex=value)
    except ValueError:
        pass
    raise ValueError("Must be a valid UUID.")


MessageField = Annotated[str, BeforeValidator(_drf_message)]


class AddChatMessageInputRequest(Schema):
    """Resolves ``author_name`` against the requesting user from the context.

    The semantics of the former ``utils.authoring.resolve_author``:
    authenticated requests are attributed to the logged-in user (a blank
    name falls back to their username); anonymous requests must supply a
    non-empty name within the length limit and may not use a registered
    username (anti-impersonation). The resolved name lands in
    ``validated_data["author_name"]`` and the attributed user (or
    ``None``) in ``validated_data["user"]``.
    """

    message: MessageField = Field(..., min_length=1, max_length=MAX_MESSAGE_LENGTH)
    # default_factory keeps the JSON schema free of a "default": null
    # spectacular never emitted for these nullable-optional fields.
    author_name: Annotated[str | None, BeforeValidator(_drf_author_name)] = Field(
        default_factory=lambda: None
    )
    contains_spoiler: Annotated[bool, BeforeValidator(_drf_bool)] = False
    parent_id: Annotated[UUID | None, BeforeValidator(_drf_uuid)] = Field(
        default_factory=lambda: None
    )


class EditChatMessageInputRequest(Schema):
    message: MessageField = Field(..., min_length=1, max_length=MAX_MESSAGE_LENGTH)


class ChatParentPreview(Schema):
    """Shape of the ``parent`` preview embedded in a chat message."""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    author_name: str = Field(..., json_schema_extra={"readOnly": True})
    message: str = Field(..., json_schema_extra={"readOnly": True})


class ChatMessage(Schema):
    """Serializes a chat message, with a short preview of the message it replies to."""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    author_name: str = Field(..., max_length=100)
    message: str
    contains_spoiler: bool = Field(default_factory=lambda: False)
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    edited: bool = Field(..., json_schema_extra={"readOnly": True})
    user: UserCompact | None = Field(..., json_schema_extra={"readOnly": True})
    parent: ChatParentPreview | None = Field(..., json_schema_extra={"readOnly": True})

    # spectacular froze ``user`` as non-nullable (a nested serializer
    # without allow_null) although anonymous messages serialize it as
    # null. Keep the published shape byte-identical for the generated
    # client while the runtime type stays Optional.
    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            user = properties.get("user")
            if isinstance(user, dict):
                ref = next(
                    (
                        branch["$ref"]
                        for branch in user.get("anyOf") or []
                        if isinstance(branch, dict) and "$ref" in branch
                    ),
                    None,
                )
                if ref is not None:
                    properties["user"] = {
                        "allOf": [{"$ref": ref}],
                        "readOnly": True,
                    }
        return schema


ChatMessagePage = page_schema(ChatMessage)
