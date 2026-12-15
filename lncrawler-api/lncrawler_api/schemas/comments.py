"""Pydantic schemas for the comments endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``AddCommentInputRequest``, ``EditCommentInputRequest``,
``VoteOnCommentInputRequest``, ``VoteTypeEnum``, ``CommentVoteSummary``,
the polymorphic ``Comment`` (``CommentNovel`` | ``CommentChapter``,
discriminated on ``type``), the recursive ``CommentThread`` and
``CommentThreadPage`` exactly (names, required sets, nullability,
``readOnly``), so the generated frontend client is unchanged. Input
coercion mirrors DRF's ``CharField`` / ``BooleanField`` / ``UUIDField``
/ ``ChoiceField`` including its error texts: the Ninja validation
handler turns a ``ValueError`` raised here into the field message
verbatim (see ``api_project.ninja_api``).
"""

import copy
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, cast
from uuid import UUID

from ninja import Field, Schema
from pydantic import BaseModel, BeforeValidator, ConfigDict, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.utils.authoring import MAX_MESSAGE_LENGTH

__all__ = [
    "AddCommentInputRequest",
    "Comment",
    "CommentChapter",
    "CommentNovel",
    "CommentThread",
    "CommentThreadPage",
    "CommentVoteSummary",
    "EditCommentInputRequest",
    "VoteOnCommentInputRequest",
    "VoteTypeEnum",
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


def _drf_vote_choice(value: Any) -> Any:
    """DRF ``ChoiceField`` input handling for ``vote_type``.

    Anything that is not one of the choices is stringified the way
    DRF's ``ChoiceField`` does (``str(data)``) and rejected with its
    ``"<value>" is not a valid choice.`` message; ``None`` keeps the
    field's own null message.
    """
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, VoteTypeEnum):
        return value
    if isinstance(value, str) and value in ("up", "down"):
        return value
    raise ValueError(f'"{value}" is not a valid choice.')


MessageField = Annotated[str, BeforeValidator(_drf_message)]


class AddCommentInputRequest(Schema):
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
    contains_spoiler: Annotated[bool, BeforeValidator(_drf_bool)] = False
    # default_factory keeps the JSON schema free of a "default": null
    # spectacular never emitted for these nullable-optional fields.
    author_name: Annotated[str | None, BeforeValidator(_drf_author_name)] = Field(
        default_factory=lambda: None
    )
    parent_id: Annotated[UUID | None, BeforeValidator(_drf_uuid)] = Field(
        default_factory=lambda: None
    )


class EditCommentInputRequest(Schema):
    message: MessageField = Field(..., min_length=1, max_length=MAX_MESSAGE_LENGTH)
    # Optional at runtime (absent keeps the comment's current value), but
    # spectacular published it as a plain non-nullable boolean.
    contains_spoiler: Annotated[bool | None, BeforeValidator(_drf_bool)] = Field(
        default_factory=lambda: None
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            prop = properties.get("contains_spoiler")
            if isinstance(prop, dict) and isinstance(prop.get("anyOf"), list):
                typed = next(
                    (
                        branch
                        for branch in prop["anyOf"]
                        if isinstance(branch, dict) and "type" in branch
                    ),
                    None,
                )
                if typed is not None:
                    siblings = {
                        key: value for key, value in prop.items() if key != "anyOf"
                    }
                    properties["contains_spoiler"] = {**typed, **siblings}
        return schema


class VoteTypeEnum(StrEnum):
    """* `up` - Upvote
    * `down` - Downvote
    """

    UP = "up"
    DOWN = "down"


class VoteOnCommentInputRequest(Schema):
    vote_type: Annotated[VoteTypeEnum, BeforeValidator(_drf_vote_choice)] = Field(...)


class CommentNovel(Schema):
    """Serializes a comment through one of several profiles.

    ``novel`` is the default comment thread; ``chapter`` adds the target
    labels carried in the serializer context; ``profile`` adds the target a
    comment was posted on (for the profile comments tab).
    """

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    author_name: str = Field(..., max_length=100)
    message: str
    # default_factory (not "= False") keeps the published shape free of
    # a "default" spectacular never emitted, and the field out of
    # "required", matching the model field's own default.
    contains_spoiler: bool = Field(default_factory=lambda: False)
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    upvotes: int = Field(..., json_schema_extra={"readOnly": True})
    downvotes: int = Field(..., json_schema_extra={"readOnly": True})
    vote_score: int = Field(..., json_schema_extra={"readOnly": True})
    user: UserCompact | None = Field(..., json_schema_extra={"readOnly": True})
    replies: list[CommentNovel] = Field(..., json_schema_extra={"readOnly": True})
    user_vote: str | None = Field(..., json_schema_extra={"readOnly": True})
    type: str | None = Field(..., json_schema_extra={"readOnly": True})
    edited: bool = Field(..., json_schema_extra={"readOnly": True})


CommentNovel.model_rebuild()


class CommentChapter(Schema):
    """Serializes a comment through one of several profiles.

    ``novel`` is the default comment thread; ``chapter`` adds the target
    labels carried in the serializer context; ``profile`` adds the target a
    comment was posted on (for the profile comments tab).
    """

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    author_name: str = Field(..., max_length=100)
    message: str
    contains_spoiler: bool = Field(default_factory=lambda: False)
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    upvotes: int = Field(..., json_schema_extra={"readOnly": True})
    downvotes: int = Field(..., json_schema_extra={"readOnly": True})
    vote_score: int = Field(..., json_schema_extra={"readOnly": True})
    user: UserCompact | None = Field(..., json_schema_extra={"readOnly": True})
    replies: list[CommentChapter] = Field(..., json_schema_extra={"readOnly": True})
    user_vote: str | None = Field(..., json_schema_extra={"readOnly": True})
    type: str | None = Field(..., json_schema_extra={"readOnly": True})
    chapter_display_title: str | None = Field(..., json_schema_extra={"readOnly": True})
    chapter_id: int | None = Field(..., json_schema_extra={"readOnly": True})
    source_name: str | None = Field(..., json_schema_extra={"readOnly": True})
    source_slug: str | None = Field(..., json_schema_extra={"readOnly": True})
    edited: bool = Field(..., json_schema_extra={"readOnly": True})


CommentChapter.model_rebuild()


class CommentThread(Schema):
    """Serializes a comment through one of several profiles.

    ``novel`` is the default comment thread; ``chapter`` adds the target
    labels carried in the serializer context; ``profile`` adds the target a
    comment was posted on (for the profile comments tab).
    """

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    author_name: str = Field(..., max_length=100)
    message: str
    contains_spoiler: bool = Field(default_factory=lambda: False)
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    upvotes: int = Field(..., json_schema_extra={"readOnly": True})
    downvotes: int = Field(..., json_schema_extra={"readOnly": True})
    vote_score: int = Field(..., json_schema_extra={"readOnly": True})
    user: UserCompact | None = Field(..., json_schema_extra={"readOnly": True})
    replies: list[CommentThread] = Field(..., json_schema_extra={"readOnly": True})
    user_vote: str | None = Field(..., json_schema_extra={"readOnly": True})
    type: str | None = Field(..., json_schema_extra={"readOnly": True})
    chapter_display_title: str | None = Field(..., json_schema_extra={"readOnly": True})
    chapter_id: int | None = Field(..., json_schema_extra={"readOnly": True})
    source_name: str | None = Field(..., json_schema_extra={"readOnly": True})
    source_slug: str | None = Field(..., json_schema_extra={"readOnly": True})
    edited: bool = Field(..., json_schema_extra={"readOnly": True})


CommentThread.model_rebuild()


def _first_ref(node: Any) -> str | None:
    if isinstance(node, dict):
        if "$ref" in node:
            return str(node["$ref"])
        for value in node.values():
            found = _first_ref(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _first_ref(value)
            if found:
                return found
    return None


def _registered_refs(cls: type[BaseModel], generated: dict[str, Any]) -> dict[str, str]:
    """Map member class names to the refs pydantic registered for them.

    The generated schema for the stub's declared fields carries the
    real (long, mode-suffixed) ``$ref`` strings; the published
    definition uses short ``#/$defs/<Name>`` refs, which are rewritten
    to the registered strings so ref resolution finds them.
    """
    from typing import get_args

    refs: dict[str, str] = {}
    properties = generated.get("properties") or {}

    def classes_of(annotation: Any) -> list[type[Any]]:
        found = [arg for arg in get_args(annotation) if isinstance(arg, type)]
        if isinstance(annotation, type):
            found.append(annotation)
        return found

    for field_name, field in cls.model_fields.items():
        for stub in classes_of(field.annotation):
            ref = _first_ref(properties.get(field_name))
            if ref:
                refs[stub.__name__] = ref
    return refs


def _rewrite_refs(node: Any, refs: dict[str, str]) -> Any:
    if isinstance(node, dict):
        return {key: _rewrite_refs(value, refs) for key, value in node.items()}
    if isinstance(node, list):
        return [_rewrite_refs(value, refs) for value in node]
    if isinstance(node, str):
        for name, ref in refs.items():
            node = node.replace(f"#/$defs/{name}", ref)
    return node


# The exact spectacular shape of the PolymorphicProxySerializer the DRF
# views declared: oneOf CommentNovel | CommentChapter, discriminated on
# the ``type`` field.
_PUBLISHED_COMMENT_DEF: dict[str, Any] = {
    "oneOf": [
        {"$ref": "#/$defs/CommentNovel"},
        {"$ref": "#/$defs/CommentChapter"},
    ],
    "discriminator": {
        "propertyName": "type",
        "mapping": {
            "novel": "#/$defs/CommentNovel",
            "chapter": "#/$defs/CommentChapter",
        },
    },
}


def _comment_def(
    cls: Any, core_schema: Any, handler: GetJsonSchemaHandler
) -> JsonSchemaValue:
    # Traverse the inner schema first so the member definitions are
    # registered for ref resolution (traversing the model schema itself
    # would just return its own ``$ref``), rewrite the published
    # definition's refs to the registered strings, then publish the
    # exact spectacular definition.
    generated = handler(core_schema["schema"])
    refs = _registered_refs(cls, generated)
    return cast(
        "dict[str, Any]",
        _rewrite_refs(copy.deepcopy(_PUBLISHED_COMMENT_DEF), refs),
    )


class Comment(BaseModel):
    """Pass-through container for the polymorphic comment payload.

    Plain ``BaseModel``, not Ninja ``Schema``: the add/edit operations
    build it from the ``CommentNovel``/``CommentChapter`` instance they
    shape, carrying that instance's fields through as extras unchanged
    (the operations run with ``exclude_unset=True``, so the two member
    fields below -- declared only so their refs register for the
    published definition -- never appear in a response).
    """

    model_config = ConfigDict(extra="allow")

    novel_member: CommentNovel | None = None
    chapter_member: CommentChapter | None = None

    __get_pydantic_json_schema__ = classmethod(_comment_def)


class CommentVoteSummary(Schema):
    """A comment vote's summary: the counts, the comment's id, and the
    voter's resulting vote (null when voting the same type again removed it)."""

    upvotes: int = Field(..., json_schema_extra={"readOnly": True})
    downvotes: int = Field(..., json_schema_extra={"readOnly": True})
    vote_score: int = Field(..., json_schema_extra={"readOnly": True})
    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    user_vote: str | None = Field(..., json_schema_extra={"readOnly": True})


CommentThreadPage = page_schema(CommentThread)
