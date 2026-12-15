"""Pydantic schemas for the reviews endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``ReviewDetail``, ``ReviewCreateRequest``, ``Reaction``,
``ReactionCreateRequest``, ``RatingEnum``, ``ReviewReactionEnum`` and
``ReviewDetailPage`` exactly (names, required sets, nullability,
``readOnly``), so the generated frontend client is unchanged.
Input coercion mirrors DRF's ``CharField`` /
``IntegerField`` / ``ChoiceField`` including its error texts: the Ninja
validation handler turns a ``ValueError`` raised here into the field
message verbatim (see ``api_project.ninja_api``).
"""

import enum
import re
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas._drf_compat import DRF_INT_MAX
from lncrawler_api.schemas.core import UserCompact, _force_required, _wrap_ref_in_allof

__all__ = [
    "RatingEnum",
    "Reaction",
    "ReactionCreateRequest",
    "ReviewCreateRequest",
    "ReviewDetail",
    "ReviewDetailPage",
    "ReviewReactionEnum",
]


class RatingEnum(int, enum.Enum):
    """* `1` - 1 Star
    * `2` - 2 Stars
    * `3` - 3 Stars
    * `4` - 4 Stars
    * `5` - 5 Stars
    """

    ONE = 1
    TWO = 2
    THREE = 3
    FOUR = 4
    FIVE = 5


class ReviewReactionEnum(str, enum.Enum):
    """* `sparkle` - ✨ Nice
    * `heart` - ❤️ Love it
    * `laugh` - 😂 Funny
    * `eyebrow` - 🤨 Confusing
    * `lightbulb` - 💡 Informative
    * `write` - 📝 Well written
    * `paint` - 🎨 Creative
    * `sick` - 🤢 Disgusting
    """

    SPARKLE = "sparkle"
    HEART = "heart"
    LAUGH = "laugh"
    EYEBROW = "eyebrow"
    LIGHTBULB = "lightbulb"
    WRITE = "write"
    PAINT = "paint"
    SICK = "sick"


_REACTION_VALUES = {reaction.value for reaction in ReviewReactionEnum}
_DRF_DECIMAL_RE = re.compile(r"\.0*\s*$")


def _drf_string(value: Any) -> Any:
    """DRF ``CharField`` (trim_whitespace): numbers become strings, blank fails."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    value = value.strip()
    if not value:
        raise ValueError("This field may not be blank.")
    # DRF CharField appends ProhibitNullCharactersValidator then
    # ProhibitSurrogateCharactersValidator (in that order).
    if "\x00" in value:
        raise ValueError("Null characters are not allowed.")
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            raise ValueError(f"Surrogate characters are not allowed: U+{ord(char):X}.")
    return value


def _drf_int(value: Any) -> Any:
    """DRF ``IntegerField``: ``int()`` on the string with trailing ".0" stripped."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        # A sentinel string: pydantic's int error maps to DRF's text.
        return "invalid integer"
    try:
        return int(_DRF_DECIMAL_RE.sub("", str(value)))
    except ValueError, TypeError, OverflowError:
        return "invalid integer"


def _drf_choice(value: Any) -> Any:
    """DRF ``ChoiceField`` input handling for ``reaction``.

    Anything that is not one of the choices is stringified the way
    DRF's ``ChoiceField`` does (``str(data)``) and rejected with its
    ``"<value>" is not a valid choice.`` message; ``None`` keeps the
    field's own null message.
    """
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, ReviewReactionEnum):
        return value
    if isinstance(value, str) and value in _REACTION_VALUES:
        return value
    raise ValueError(f'"{value}" is not a valid choice.')


# Runtime-optional so the PUT endpoint can apply it partially (as DRF
# did with ``ReviewCreateSerializer(..., partial=True)``): the router
# tells missing fields (not in ``model_fields_set``) from present ones,
# and the POST endpoint rejects missing fields itself. The published
# schema still marks every field required, exactly as spectacular did
# (it never knew about ``partial=True``).
class ReviewCreateRequest(Schema):
    """Serializer for creating and updating reviews"""

    title: Annotated[str | None, BeforeValidator(_drf_string)] = Field(
        default_factory=lambda: None, min_length=1, max_length=200
    )
    content: Annotated[str | None, BeforeValidator(_drf_string)] = Field(
        default_factory=lambda: None, min_length=1
    )
    rating: Annotated[int | None, BeforeValidator(_drf_int)] = Field(
        default_factory=lambda: None, ge=1, le=5
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(handler(core_schema), ["title", "content", "rating"])


class ReactionCreateRequest(Schema):
    """Serializer for adding reactions to reviews"""

    reaction: Annotated[ReviewReactionEnum, BeforeValidator(_drf_choice)]


class Reaction(Schema):
    """Simplified serializer for reactions shown in review listings"""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    reaction: ReviewReactionEnum


class ReviewDetail(Schema):
    """Serializes a review through one of two profiles.

    ``detail`` includes reactions and counts (default); ``card`` is the core
    review card the home feed renders.
    """

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    novel_title: str | None = Field(..., json_schema_extra={"readOnly": True})
    novel_slug: str = Field(..., json_schema_extra={"readOnly": True})
    user: UserCompact = Field(..., json_schema_extra={"readOnly": True})
    title: str = Field(..., max_length=200)
    content: str
    rating: RatingEnum = Field(
        ..., json_schema_extra={"minimum": -2147483648, "maximum": DRF_INT_MAX}
    )
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    updated_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    reaction_count: int = Field(..., json_schema_extra={"readOnly": True})
    reactions: list[Reaction] = Field(..., json_schema_extra={"readOnly": True})
    current_user_reaction: Reaction | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )

    # spectacular froze the nested references under ``allOf`` (a
    # serializer field with readOnly), while pydantic emits a bare
    # ``$ref`` with a ``readOnly`` sibling. Keep the published shape
    # byte-identical for the generated schema.
    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        for field_name in ("user", "rating"):
            schema = _wrap_ref_in_allof(schema, field_name)
        return schema


ReviewDetailPage = page_schema(ReviewDetail)
