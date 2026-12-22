"""Pydantic schemas for the chat endpoints (Django Ninja).

Plain ``Schema`` classes publishing the components ``ChatMessage``,
``ChatParentPreview``, ``AddChatMessageInputRequest``,
``EditChatMessageInputRequest`` and ``ChatMessagePage`` exactly (names,
required sets, nullability, ``readOnly``), so the generated frontend
client is unchanged. Input coercion follows the API's text, boolean and
UUID rules, including its error texts: the Ninja validation handler turns
a ``ValueError`` raised here into the field message verbatim (see
``api_project.ninja_api``).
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


def _message_text(value: Any) -> Any:
    """Text field for message (trimmed; max_length checked by pydantic)."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool):
        return value  # pydantic rejects it with the "Not a valid string." text.
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("This field may not be blank.")
        return trimmed
    return value


def _author_name_text(value: Any) -> Any:
    """Text field for author_name: nullable, blank allowed here.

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


def _non_null_bool(value: Any) -> Any:
    if value is None:
        raise ValueError("This field may not be null.")
    return value


def _nullable_uuid(value: Any) -> Any:
    """UUID field: UUID, int (bool included) or hex string."""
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


MessageField = Annotated[str, BeforeValidator(_message_text)]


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
    # the published schema has no default for these nullable-optional fields.
    author_name: Annotated[str | None, BeforeValidator(_author_name_text)] = Field(
        default_factory=lambda: None
    )
    contains_spoiler: Annotated[bool, BeforeValidator(_non_null_bool)] = False
    parent_id: Annotated[UUID | None, BeforeValidator(_nullable_uuid)] = Field(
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

    # The published schema has ``user`` as non-nullable (a nested object
    # without null allowed) although anonymous messages serialize it as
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
