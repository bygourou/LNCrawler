"""Pydantic schemas for the friends endpoints (Django Ninja).

Plain ``Schema`` classes publishing the components
``Friendship``, ``FriendshipPage``, ``UserCompactPage``,
``FriendshipStatusEnum``, ``ActionEnum`` and
``RespondFriendRequestInputRequest`` exactly (names, required sets,
nullability, ``readOnly``), so the generated frontend client is
unchanged. Input coercion follows the API's choice rules, including its
error texts: the Ninja validation handler turns a ``ValueError``
raised here into the field message verbatim (see
``api_project.ninja_api``).
"""

import enum
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.schemas.query import BLANK_IS_DEFAULT

__all__ = [
    "ActionEnum",
    "FriendRequestsQuery",
    "Friendship",
    "FriendshipPage",
    "FriendshipStatusEnum",
    "RespondFriendRequestInputRequest",
    "UserCompactPage",
]


class FriendRequestsQuery(Schema):
    """The ``type`` query parameter of ``friends/requests/``.

    ``incoming`` (default) or ``outgoing``; a blank value is the default.
    """

    type: Annotated[Literal["incoming", "outgoing"], BLANK_IS_DEFAULT] = "incoming"


class FriendshipStatusEnum(str, enum.Enum):
    """* `pending` - Pending
    * `accepted` - Accepted
    """

    PENDING = "pending"
    ACCEPTED = "accepted"


class ActionEnum(str, enum.Enum):
    """* `accept` - accept
    * `decline` - decline
    """

    ACCEPT = "accept"
    DECLINE = "decline"


def _choice_input(value: Any) -> Any:
    """Choice input handling for ``action``.

    Anything that is not one of the choices is stringified (``str(data)``)
    and rejected with the ``"<value>" is not a valid choice.`` message;
    ``None`` keeps the
    field's own null message.
    """
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, ActionEnum):
        return value
    if isinstance(value, str) and value in ("accept", "decline"):
        return value
    raise ValueError(f'"{value}" is not a valid choice.')


class RespondFriendRequestInputRequest(Schema):
    """Body of a friend-request response: accept or decline it."""

    action: Annotated[ActionEnum, BeforeValidator(_choice_input)]


class Friendship(Schema):
    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    requester: UserCompact = Field(..., json_schema_extra={"readOnly": True})
    addressee: UserCompact = Field(..., json_schema_extra={"readOnly": True})
    status: FriendshipStatusEnum = Field(..., json_schema_extra={"readOnly": True})
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})

    # The published schema has the nested references under ``allOf`` (a
    # read-only field), while pydantic emits a bare
    # ``$ref`` with a ``readOnly`` sibling. Keep the published shape
    # byte-identical for the generated schema.
    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for field_name in ("requester", "addressee", "status"):
                prop = properties.get(field_name)
                if isinstance(prop, dict) and "$ref" in prop:
                    ref = prop.pop("$ref")
                    properties[field_name] = {"allOf": [{"$ref": ref}], **prop}
        return schema


FriendshipPage = page_schema(Friendship)
UserCompactPage = page_schema(UserCompact)
