"""Pydantic schemas for the reading-lists endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``ReadingListCard``, ``ReadingListDetail``, ``ReadingListItem``,
``ReadingListPreviewItem``, ``ReadingListCollaborator``,
``ReadingListRoleEnum``, ``ReadingListCardPage`` and the ``*Request``
inputs exactly (names, required sets, nullability, ``readOnly``), so
the generated frontend client is unchanged. Input coercion mirrors
DRF's ``CharField`` / ``IntegerField`` / ``ChoiceField`` /
``UUIDField`` including its error texts: the Ninja validation handler
turns a ``ValueError`` raised here into the field message verbatim
(see ``api_project.ninja_api``).

Two shapes need manual replay instead of pydantic constraints:

- ``ReadingListCardRequest`` and ``AddNovelToListInputRequest`` are
  runtime-optional (the PUT applies the card partially; the router
  tells present fields from absent ones via ``model_fields_set`` and
  the create endpoints reject missing required fields themselves).
  The published schema still marks the required fields required, as
  spectacular did.
- The reorder body is a top-level array: ``_drf_reorder_body``
  replays DRF's ``ListSerializer(many=True)`` validation (non-list
  body, per-item errors keyed by index) and raises the DRF-shaped
  ``ValidationError`` so the shared handler renders the exact texts.
"""

import enum
import re
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from rest_framework.exceptions import ValidationError as DrfValidationError

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas.auth import _NovelCardStub, _spectacular_def
from lncrawler_api.schemas.core import (
    UserCompact,
    _force_required,
    _strip_null,
    _wrap_ref_in_allof,
)

__all__ = [
    "AddCollaboratorInputRequest",
    "AddNovelToListInputRequest",
    "NovelPreview",
    "NovelSourcePreview",
    "ReadingListCard",
    "ReadingListCardPage",
    "ReadingListCardRequest",
    "ReadingListCollaborator",
    "ReadingListDetail",
    "ReadingListItem",
    "ReadingListPreviewItem",
    "ReadingListRoleEnum",
    "ReorderListItemsInputRequest",
    "UpdateCollaboratorInputRequest",
    "UpdateListItemInputRequest",
    "drf_reorder_body",
]

_DRF_DECIMAL_RE = re.compile(r"\.0*\s*$")
_TRUE_VALUES = {"1", "true", "t", "y", "yes", "on"}
_FALSE_VALUES = {"0", "false", "f", "n", "no", "off"}


def _check_char_validators(value: str) -> str:
    # DRF CharField appends ProhibitNullCharactersValidator then
    # ProhibitSurrogateCharactersValidator (in that order).
    if "\x00" in value:
        raise ValueError("Null characters are not allowed.")
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            raise ValueError(f"Surrogate characters are not allowed: U+{ord(char):X}.")
    return value


def _drf_title(value: Any) -> Any:
    """DRF ``CharField`` (trimmed, non-blank) for the list title."""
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
    return _check_char_validators(value)


def _drf_allow_blank_nullable(value: Any) -> Any:
    """DRF ``CharField`` (trimmed, blank/null allowed): description, note."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    return _check_char_validators(value.strip())


def _drf_username(value: Any) -> Any:
    """DRF ``CharField`` with ``trim_whitespace=False`` for collaborator usernames."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    if not value:
        raise ValueError("This field may not be blank.")
    return _check_char_validators(value)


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


def _drf_bool(value: Any) -> Any:
    """DRF ``BooleanField`` string vocabularies (compared lower-cased)."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool):
        return value
    lowered = value.lower() if isinstance(value, str) else value
    try:
        if lowered == 1 or lowered in _TRUE_VALUES:
            return True
        if lowered == 0 or lowered in _FALSE_VALUES:
            return False
    except TypeError:
        pass
    return value  # pydantic rejects it: DRF's "Must be a valid boolean."


def _drf_uuid(value: Any) -> Any:
    """DRF ``UUIDField``: UUID, int (bool included) or hex string."""
    if value is None:
        raise ValueError("This field may not be null.")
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


class ReadingListRoleEnum(str, enum.Enum):
    """* `editor` - Editor
    * `reader` - Reader
    """

    EDITOR = "editor"
    READER = "reader"


def _drf_role(value: Any) -> Any:
    """DRF ``ChoiceField`` input handling for ``role``."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, ReadingListRoleEnum):
        return value
    if isinstance(value, str) and value in ("editor", "reader"):
        return value
    raise ValueError(f'"{value}" is not a valid choice.')


def _parse_drf_uuid(value: Any) -> UUID | None:
    """The UUID a DRF ``UUIDField`` would accept, or None when it would not."""
    if isinstance(value, UUID):
        return value
    try:
        if isinstance(value, int):
            return UUID(int=value)
        if isinstance(value, str):
            return UUID(hex=value)
    except ValueError:
        return None
    return None


def _parse_drf_int(value: Any) -> int | None:
    """The int a DRF ``IntegerField`` would accept, or None when it would not."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(_DRF_DECIMAL_RE.sub("", str(value)))
    except ValueError, TypeError, OverflowError:
        return None


def _without_maximum(schema: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    """Drop a runtime-only ``maximum`` from the published properties.

    Spectacular published only ``minimum`` for the plain DRF input
    serializers (the int4 cap arrived via the model field / database),
    so the ``le`` bound stays validation-only and the component shape
    stays exactly spectacular's.
    """
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name in fields:
            prop = properties.get(name)
            if not isinstance(prop, dict):
                continue
            prop.pop("maximum", None)
            for key in ("anyOf", "allOf"):
                branches = prop.get(key)
                if isinstance(branches, list):
                    for branch in branches:
                        if isinstance(branch, dict):
                            branch.pop("maximum", None)
    return schema


def drf_reorder_body(value: Any) -> Any:
    """Replay DRF's ``ListSerializer(many=True)`` validation of the reorder body.

    Raises the DRF ``ValidationError`` itself (non-list body, null body,
    per-item errors keyed by index) so the shared handler renders the
    exact DRF bodies; a valid body comes back normalized to
    ``{"id": UUID, "position": int}`` dicts for the item schema.
    """
    if value is None:
        raise DrfValidationError("No data provided")
    if not isinstance(value, list):
        raise DrfValidationError(
            f'Expected a list of items but got type "{type(value).__name__}".'
        )
    errors: dict[int, dict[str, list[str]]] = {}
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            errors[index] = {
                "non_field_errors": [
                    f"Invalid data. Expected a dictionary, but got {type(item).__name__}."
                ]
            }
            continue
        item_errors: dict[str, list[str]] = {}
        parsed_id: UUID | None = None
        if "id" not in item:
            item_errors["id"] = ["This field is required."]
        elif item["id"] is None:
            item_errors["id"] = ["This field may not be null."]
        else:
            parsed_id = _parse_drf_uuid(item["id"])
            if parsed_id is None:
                item_errors["id"] = ["Must be a valid UUID."]
        parsed_position: int | None = None
        if "position" not in item:
            item_errors["position"] = ["This field is required."]
        elif item["position"] is None:
            item_errors["position"] = ["This field may not be null."]
        else:
            parsed_position = _parse_drf_int(item["position"])
            if parsed_position is None:
                item_errors["position"] = ["A valid integer is required."]
            elif parsed_position < 0:
                item_errors["position"] = [
                    "Ensure this value is greater than or equal to 0."
                ]
            elif parsed_position > 2147483647:
                item_errors["position"] = [
                    "Ensure this value is less than or equal to 2147483647."
                ]
        if item_errors:
            errors[index] = item_errors
        else:
            normalized.append({"id": parsed_id, "position": parsed_position})
    if errors:
        raise DrfValidationError(errors)
    return normalized


class ReadingListCardRequest(Schema):
    """Serializes a ReadingList through one of two profiles.

    ``card`` is the lightweight list (default, also the writable shape);
    ``detail`` swaps the summary fields (items_count / first_item /
    items_ids) for the full ``items`` payload.
    """

    title: Annotated[str | None, BeforeValidator(_drf_title)] = Field(
        default_factory=lambda: None, min_length=1, max_length=255
    )
    description: Annotated[str | None, BeforeValidator(_drf_allow_blank_nullable)] = (
        Field(default_factory=lambda: None)
    )
    is_public: Annotated[bool | None, BeforeValidator(_drf_bool)] = Field(
        default_factory=lambda: None
    )

    # Runtime-optional for the partial PUT (see module docstring); the
    # published schema still requires title and keeps is_public
    # non-nullable, exactly as spectacular emitted them.
    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = _strip_null(handler(core_schema), ["title", "is_public"])
        return _force_required(schema, ["title"])


class AddNovelToListInputRequest(Schema):
    # Runtime-optional novel_id (see module docstring): the router
    # replies the required-field error itself after the shape check.
    novel_id: Annotated[UUID | None, BeforeValidator(_drf_uuid)] = Field(
        default_factory=lambda: None
    )
    note: Annotated[str | None, BeforeValidator(_drf_allow_blank_nullable)] = Field(
        default_factory=lambda: None
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(handler(core_schema), ["novel_id"])


class UpdateListItemInputRequest(Schema):
    note: Annotated[str | None, BeforeValidator(_drf_allow_blank_nullable)] = Field(
        default_factory=lambda: None
    )
    position: Annotated[int | None, BeforeValidator(_drf_int)] = Field(
        default_factory=lambda: None, ge=0, le=2147483647
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _without_maximum(
            _strip_null(handler(core_schema), ["position"]), ["position"]
        )


class ReorderListItemsInputRequest(Schema):
    id: Annotated[UUID, BeforeValidator(_drf_uuid)]
    position: Annotated[int, BeforeValidator(_drf_int)] = Field(ge=0, le=2147483647)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _without_maximum(handler(core_schema), ["position"])


class AddCollaboratorInputRequest(Schema):
    user_id: Annotated[int | None, BeforeValidator(_drf_int)] = Field(
        default_factory=lambda: None, le=2147483647
    )
    username: Annotated[str | None, BeforeValidator(_drf_username)] = Field(
        default_factory=lambda: None, min_length=1
    )
    role: Annotated[ReadingListRoleEnum, BeforeValidator(_drf_role)] = (
        ReadingListRoleEnum.EDITOR
    )

    # Spectacular published user_id/username non-nullable (their fields
    # never allowed null) and the role under allOf with its default.
    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = _strip_null(handler(core_schema), ["user_id", "username"])
        schema = _without_maximum(schema, ["user_id"])
        return _wrap_ref_in_allof(schema, "role")


class UpdateCollaboratorInputRequest(Schema):
    role: Annotated[ReadingListRoleEnum, BeforeValidator(_drf_role)]


class NovelSourcePreview(Schema):
    """Serializes a novel source through one of four profiles.

    ``card`` is the trimmed payload novel cards read (default), which lets
    ``sources_queryset('card')`` skip the matching prefetches and
    annotations; ``library`` is the few columns a library item shows (and the
    source page's preview of it); ``summary`` is the lighter per-source payload
    the source page's "other sources" list and the novel detail's nested sources
    read; ``detail`` is everything the current source's page needs.
    """

    id: int = Field(..., json_schema_extra={"readOnly": True})
    title: str = Field(..., max_length=500)
    cover_min_url: str | None = Field(..., json_schema_extra={"readOnly": True})


class NovelPreview(Schema):
    """Serializes a novel through one of three profiles.

    ``card`` is the lightweight card (default), ``detail`` adds the nested
    sources / viewer rating / similar novels / reading lists, and ``library``
    is the bookmark row a library item shows: the bookmark's folder, note and
    rating plus the progress the viewer may see. Only the fields a profile
    emits are built, so detail-only work never runs for card rows.
    """

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    suggested_source: NovelSourcePreview | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    is_adult: bool = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "suggested_source")


class ReadingListCollaborator(Schema):
    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    user: UserCompact = Field(..., json_schema_extra={"readOnly": True})
    # Not in spectacular's required set (the model field has a
    # default); default_factory keeps the field out of "required"
    # without publishing a default spectacular never emitted.
    role: ReadingListRoleEnum = Field(
        default_factory=lambda: ReadingListRoleEnum.EDITOR
    )
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        # Spectacular published the bare enum ``$ref`` for role (no
        # allOf); pydantic wraps the default_factory enum in allOf.
        schema = _wrap_ref_in_allof(handler(core_schema), "user")
        properties = schema.get("properties")
        if isinstance(properties, dict):
            role = properties.get("role")
            if (
                isinstance(role, dict)
                and set(role) == {"allOf"}
                and len(role["allOf"]) == 1
                and "$ref" in role["allOf"][0]
            ):
                properties["role"] = {"$ref": role["allOf"][0]["$ref"]}
        return schema


# ``NovelCard`` payloads still come from the DRF ``NovelSerializer``
# (see ``routers.reading_lists``). These stubs carry them through
# unchanged like the ones in ``schemas.auth``, but declare every card
# field (``Any``-typed, in the DRF serializer's order) so the JSON key
# order stays byte-identical to DRF's; the published definitions are
# the exact spectacular ones via the auth stub hooks.
class ChapterCard(_NovelCardStub):
    id: Any
    chapter_id: Any
    number: Any
    title: Any
    display_title: Any
    url: Any
    volume: Any
    volume_title: Any
    has_content: Any

    __get_pydantic_json_schema__ = _spectacular_def("ChapterCard")


class NovelSourceCard(_NovelCardStub):
    id: Any
    title: Any
    source_slug: Any
    novel_slug: Any
    novel_id: Any
    cover_min_url: Any
    authors: Any
    tags: Any
    chapters_count: Any
    available_chapters_count: Any
    last_chapter_update: Any
    latest_available_chapter: ChapterCard | None
    is_adult: Any
    edition: Any

    __get_pydantic_json_schema__ = _spectacular_def("NovelSourceCard")


class ReadingResume(_NovelCardStub):
    chapter: ChapterCard
    progress: Any

    __get_pydantic_json_schema__ = _spectacular_def("ReadingResume")


class ReadingHistoryDetail(_NovelCardStub):
    id: Any
    novel_slug: Any
    source_slug: Any
    source_name: Any
    current_chapter: ChapterCard
    position: Any
    last_read_at: Any
    resume: ReadingResume | None
    unread_chapters: Any
    source_latest_chapter: ChapterCard | None

    __get_pydantic_json_schema__ = _spectacular_def("ReadingHistoryDetail")


class NovelCard(_NovelCardStub):
    id: Any
    slug: Any
    avg_rating: Any
    rating_count: Any
    total_views: Any
    weekly_views: Any
    suggested_source: NovelSourceCard | None
    languages: Any
    is_adult: Any
    is_bookmarked: Any
    comment_count: Any
    reading_history: ReadingHistoryDetail | None
    reading_source: NovelSourceCard | None
    is_dmca: Any
    created_at: Any

    __get_pydantic_json_schema__ = _spectacular_def("NovelCard")


class ReadingListItem(Schema):
    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    novel: NovelCard = Field(..., json_schema_extra={"readOnly": True})
    # Not in spectacular's required set: both model fields carry defaults.
    note: str | None = Field(default_factory=lambda: None)
    position: int = Field(default_factory=lambda: 0, ge=0, le=2147483647)
    added_at: datetime = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "novel")


class ReadingListPreviewItem(Schema):
    """First item of a list card: a cover thumbnail, not a full novel card."""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    novel: NovelPreview = Field(..., json_schema_extra={"readOnly": True})
    note: str | None = Field(..., json_schema_extra={"readOnly": True})
    position: int = Field(..., json_schema_extra={"readOnly": True})
    added_at: datetime = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "novel")


class ReadingListCard(Schema):
    """Serializes a ReadingList through one of two profiles.

    ``card`` is the lightweight list (default, also the writable shape);
    ``detail`` swaps the summary fields (items_count / first_item /
    items_ids) for the full ``items`` payload.
    """

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    title: str = Field(..., max_length=255)
    description: str | None = Field(default_factory=lambda: None)
    is_public: bool = Field(default_factory=lambda: True)
    user: UserCompact = Field(..., json_schema_extra={"readOnly": True})
    user_role: str | None = Field(..., json_schema_extra={"readOnly": True})
    collaborators: list[ReadingListCollaborator] = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    items_count: int = Field(..., json_schema_extra={"readOnly": True})
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    updated_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    first_item: ReadingListPreviewItem | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    items_ids: list[str] = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        for field_name in ("user", "first_item"):
            schema = _wrap_ref_in_allof(schema, field_name)
        return schema


class ReadingListDetail(Schema):
    """Serializes a ReadingList through one of two profiles.

    ``card`` is the lightweight list (default, also the writable shape);
    ``detail`` swaps the summary fields (items_count / first_item /
    items_ids) for the full ``items`` payload.
    """

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    title: str = Field(..., max_length=255)
    description: str | None = Field(default_factory=lambda: None)
    is_public: bool = Field(default_factory=lambda: True)
    user: UserCompact = Field(..., json_schema_extra={"readOnly": True})
    user_role: str | None = Field(..., json_schema_extra={"readOnly": True})
    collaborators: list[ReadingListCollaborator] = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    items: list[ReadingListItem] = Field(..., json_schema_extra={"readOnly": True})
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    updated_at: datetime = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "user")


ReadingListCardPage = page_schema(ReadingListCard)
