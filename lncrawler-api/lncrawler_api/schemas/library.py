"""Pydantic schemas for the library endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``NovelBookmark``, ``NovelLibrary``, ``NovelLibraryLibraryExtrasPage``,
``LibraryExtras`` (as envelope extras), ``ReaderSettingsSlot``,
``ReaderSettingsSlotSummary``, ``ReaderSettingsWriteRequest``,
``UpdateLibraryItemInputRequest``,
``PatchedUpdateLibraryItemInputRequest``,
``ReorderLibraryItemInputRequest``, ``SaveReadingPositionInputRequest``,
``ReadingHistoryListItemCard`` and ``ReadingHistoryListItemCardPage``
exactly (names, required sets, nullability, ``readOnly``), so the
generated frontend client is unchanged.

The novel payloads still come from the DRF ``NovelSerializer``
(library/card profiles, which the unported catalogue and profile
domains keep using): ``NovelLibrary`` and ``ReadingHistoryListItemCard``
are pass-through stubs in the ``schemas.auth`` style, carrying the
DRF-built dicts unchanged with the exact spectacular definitions
injected. ``NovelSourceLibrary``/``ReadingHistoryLibrary`` did not
exist as stubs yet, so their definitions are injected here the same
way; the ``ChapterCard``/``NovelCard``/``ReadingHistoryDetail`` pieces
are reused from ``schemas.auth``.

Two input shapes need manual replay instead of pydantic constraints:

- The item-update and reader-settings bodies are runtime-lenient
  (``Any`` fields): the routers run the DRF serializers' exact
  pipelines in the services after their 404 checks, which pydantic
  validation (inherently first) could not preserve. Absent stays
  absent (``model_fields_set``); the published shapes are injected.
- ``SaveReadingPositionInputRequest`` is runtime-optional for the
  same non-object-body reason as in ``schemas.reviews``; the router
  replays the required-field check itself.
- The reorder body is a top-level array: ``drf_reorder_body``
  replays DRF's ``ListSerializer(many=True)`` validation and raises
  the DRF-shaped ``ValidationError`` so the shared handler renders
  the exact texts. The validated ``{}`` default means an absent
  body reads as ``{}`` (DRF's JSON parser result), as in
  ``schemas.reading_lists``.
"""

import copy
import enum
import math
import re
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from ninja import Field, Schema
from pydantic import (
    AfterValidator,
    BeforeValidator,
    GetJsonSchemaHandler,
    WithJsonSchema,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import PydanticUseDefault

from lncrawler_api.api_errors import ValidationError
from lncrawler_api.languages import SUPPORTED_LANGUAGES_SET, normalize_language
from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas._drf_compat import DRF_INT_MAX, _without_maximum
from lncrawler_api.schemas.auth import (
    ChapterCard,
    NovelCard,
    NovelSourceCard,
    ReadingHistoryDetail,
    ReadingResume,
    _NovelCardStub,
    _registered_refs,
    _rewrite_refs,
)
from lncrawler_api.schemas.core import _force_required, _wrap_ref_in_allof
from lncrawler_api.schemas.library_folders import LibraryFolder
from lncrawler_api.schemas.query import (
    BLANK_IS_DEFAULT,
    TrimmedText,
    char_error,
)

__all__ = [
    "LibraryExtras",
    "LibraryQuery",
    "LibrarySort",
    "NovelBookmark",
    "NovelLibrary",
    "NovelLibraryPage",
    "PatchedUpdateLibraryItemInputRequest",
    "ReaderSettingsSlot",
    "ReaderSettingsSlotSummary",
    "ReaderSettingsWriteRequest",
    "ReadingHistoryListItemCard",
    "ReadingHistoryListItemCardPage",
    "ReorderLibraryItemInputRequest",
    "SaveReadingPositionInputRequest",
    "SlotEnum",
    "UpdateLibraryItemInputRequest",
    "drf_reorder_body",
]


# --- Injected spectacular definitions for the pass-through stubs ------

_NOVEL_LIBRARY_DESCRIPTION = (
    "Serializes a novel through one of three profiles.\n"
    "\n"
    "``card`` is the lightweight card (default), ``detail`` adds the nested\n"
    "sources / viewer rating / similar novels / reading lists, and ``library``\n"
    "is the bookmark row a library item shows: the bookmark's folder, note and\n"
    "rating plus the progress the viewer may see. Only the fields a profile\n"
    "emits are built, so detail-only work never runs for card rows."
)
_SOURCE_DESCRIPTION = (
    "Serializes a novel source through one of four profiles.\n"
    "\n"
    "``card`` is the trimmed payload novel cards read (default), which lets\n"
    "``sources_queryset('card')`` skip the matching prefetches and\n"
    "annotations; ``library`` is the few columns a library item shows (and the\n"
    "source page's preview of it); ``summary`` is the lighter per-source payload\n"
    "the source page's \"other sources\" list and the novel detail's nested sources\n"
    "read; ``detail`` is everything the current source's page needs."
)
_HISTORY_DESCRIPTION = (
    "Serializes the ReadingHistory model: where the user is in a novel.\n"
    "\n"
    "``card`` is the pointer (default): the current chapter and the position in it. ``library`` is the progress\n"
    "a library item shows (source name and slug, unread count, latest chapter, and what Continue opens);\n"
    "``detail`` adds the novel and source slugs."
)
_REQUIRED_ONE_OF_CHAPTER = {
    "allOf": [{"$ref": "#/$defs/ChapterCard"}],
    "readOnly": True,
    "nullable": True,
}

_LIBRARY_DEFS: dict[str, Any] = {
    "NovelSourceLibrary": {
        "type": "object",
        "description": _SOURCE_DESCRIPTION,
        "properties": {
            "title": {"type": "string", "maxLength": 500},
            "source_slug": {"type": "string", "readOnly": True},
            "novel_slug": {"type": "string", "readOnly": True},
            "novel_id": {"type": "string", "readOnly": True},
            "cover_min_url": {
                "type": "string",
                "nullable": True,
                "readOnly": True,
            },
            "available_chapters_count": {
                "type": "integer",
                "maximum": DRF_INT_MAX,
                "minimum": 0,
            },
            "latest_available_chapter": copy.deepcopy(_REQUIRED_ONE_OF_CHAPTER),
            "is_adult": {"type": "boolean", "readOnly": True},
        },
        "required": [
            "cover_min_url",
            "is_adult",
            "latest_available_chapter",
            "novel_id",
            "novel_slug",
            "source_slug",
            "title",
        ],
    },
    "ReadingHistoryLibrary": {
        "type": "object",
        "description": _HISTORY_DESCRIPTION,
        "properties": {
            "source_slug": {"type": "string", "readOnly": True},
            "source_name": {"type": "string", "readOnly": True},
            "current_chapter": {
                "allOf": [{"$ref": "#/$defs/ChapterCard"}],
                "readOnly": True,
            },
            "position": {"type": "number", "format": "double", "readOnly": True},
            "unread_chapters": {
                "type": "integer",
                "nullable": True,
                "description": "How many available (has_content) chapters follow the current one.\n"
                "\n"
                "Counting ``latest - current`` ids would include gaps left by failed\n"
                "downloads, so the unread badge must count only chapters with content.\n"
                "Prefetched histories carry ``annotated_unread_chapters`` (one query for\n"
                "the whole page); the annotation vs a per-row COUNT is detected via\n"
                "``__dict__`` like the other queryset-annotated fields.",
                "readOnly": True,
            },
            "source_latest_chapter": copy.deepcopy(_REQUIRED_ONE_OF_CHAPTER),
            "resume": {
                "allOf": [{"$ref": "#/$defs/ReadingResume"}],
                "readOnly": True,
                "nullable": True,
            },
        },
        "required": [
            "current_chapter",
            "position",
            "resume",
            "source_latest_chapter",
            "source_name",
            "source_slug",
            "unread_chapters",
        ],
    },
    "NovelLibrary": {
        "type": "object",
        "description": _NOVEL_LIBRARY_DESCRIPTION,
        "properties": {
            "id": {"type": "string", "format": "uuid", "readOnly": True},
            "slug": {
                "type": "string",
                "maxLength": 255,
                "pattern": "^[-a-zA-Z0-9_]+$",
            },
            "is_adult": {"type": "boolean", "readOnly": True},
            "is_dmca": {"type": "boolean"},
            "is_bookmarked": {
                "type": "boolean",
                "nullable": True,
                "readOnly": True,
            },
            "bookmark_id": {
                "type": "string",
                "nullable": True,
                "readOnly": True,
            },
            "note": {"type": "string", "nullable": True, "readOnly": True},
            "folder": {"type": "string", "nullable": True, "readOnly": True},
            "folder_name": {"type": "string", "nullable": True, "readOnly": True},
            "user_rating": {
                "type": "integer",
                "nullable": True,
                "readOnly": True,
            },
            "suggested_source": {
                "allOf": [{"$ref": "#/$defs/NovelSourceLibrary"}],
                "readOnly": True,
                "nullable": True,
            },
            "reading_source": {
                "allOf": [{"$ref": "#/$defs/NovelSourceLibrary"}],
                "readOnly": True,
                "nullable": True,
            },
            "reading_history": {
                "allOf": [{"$ref": "#/$defs/ReadingHistoryLibrary"}],
                "readOnly": True,
                "nullable": True,
            },
        },
        "required": [
            "bookmark_id",
            "folder",
            "folder_name",
            "id",
            "is_adult",
            "is_bookmarked",
            "note",
            "reading_history",
            "reading_source",
            "slug",
            "suggested_source",
            "user_rating",
        ],
    },
    "ReadingHistoryListItemCard": {
        "type": "object",
        "description": "One reading-history list entry: the novel card with ``kind`` and ``at``\n"
        "(last read) merged in. The view prefetches the card-ready novel onto\n"
        "``history_card_novel`` so a page still loads in bulk.\n"
        "\n"
        "Subclassing ``NovelSerializer`` (card profile plus ``kind``/``at``) is\n"
        "what lets the schema describe the merged payload; the representation\n"
        "itself is still built by hand below, never from the history row.",
        "properties": {
            "id": {"type": "string", "format": "uuid", "readOnly": True},
            "slug": {
                "type": "string",
                "maxLength": 255,
                "pattern": "^[-a-zA-Z0-9_]+$",
            },
            "avg_rating": {
                "type": "number",
                "format": "double",
                "nullable": True,
                "readOnly": True,
            },
            "rating_count": {"type": "integer", "readOnly": True},
            "total_views": {"type": "integer", "readOnly": True},
            "weekly_views": {"type": "integer", "readOnly": True},
            "suggested_source": {
                "allOf": [{"$ref": "#/$defs/NovelSourceCard"}],
                "readOnly": True,
                "nullable": True,
            },
            "languages": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Returns a list of languages for the sources of the novel.",
                "readOnly": True,
            },
            "is_adult": {"type": "boolean", "readOnly": True},
            "is_bookmarked": {
                "type": "boolean",
                "nullable": True,
                "readOnly": True,
            },
            "comment_count": {
                "type": "integer",
                "maximum": DRF_INT_MAX,
                "minimum": 0,
            },
            "reading_history": {
                "allOf": [{"$ref": "#/$defs/ReadingHistoryDetail"}],
                "readOnly": True,
                "nullable": True,
            },
            "reading_source": {
                "allOf": [{"$ref": "#/$defs/NovelSourceCard"}],
                "readOnly": True,
                "nullable": True,
            },
            "is_dmca": {"type": "boolean"},
            "created_at": {
                "type": "string",
                "format": "date-time",
                "readOnly": True,
            },
            "kind": {"type": "string", "readOnly": True},
            "at": {"type": "string", "format": "date-time"},
        },
        "required": [
            "at",
            "avg_rating",
            "created_at",
            "id",
            "is_adult",
            "is_bookmarked",
            "kind",
            "languages",
            "rating_count",
            "reading_history",
            "reading_source",
            "slug",
            "suggested_source",
            "total_views",
            "weekly_views",
        ],
    },
}


def _library_def(name: str) -> Any:
    """Inject the exact spectacular definition for a pass-through stub."""

    def hook(
        cls: Any, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        generated = handler(core_schema["schema"])
        refs = _registered_refs(cls, generated)
        return cast(
            "dict[str, Any]",
            _rewrite_refs(copy.deepcopy(_LIBRARY_DEFS[name]), refs),
        )

    return classmethod(hook)


class NovelSourceLibrary(_NovelCardStub):
    # Every library-profile field in DRF order: pydantic emits declared
    # fields first, so declaring only the nested ones put
    # ``latest_available_chapter`` ahead of ``title`` in the JSON.
    title: Any
    source_slug: Any
    novel_slug: Any
    novel_id: Any
    cover_min_url: Any
    available_chapters_count: Any
    latest_available_chapter: ChapterCard | None
    is_adult: Any

    __get_pydantic_json_schema__ = _library_def("NovelSourceLibrary")


class ReadingHistoryLibrary(_NovelCardStub):
    # Every library-profile field, in DRF order (see NovelSourceLibrary).
    source_slug: Any
    source_name: Any
    current_chapter: ChapterCard | None
    position: Any
    unread_chapters: Any
    source_latest_chapter: ChapterCard | None
    resume: ReadingResume | None

    __get_pydantic_json_schema__ = _library_def("ReadingHistoryLibrary")


class NovelLibrary(_NovelCardStub):
    id: Any
    slug: Any
    is_adult: Any
    is_dmca: Any
    is_bookmarked: Any
    bookmark_id: Any
    note: Any
    folder: Any
    folder_name: Any
    user_rating: Any
    suggested_source: NovelSourceLibrary | None
    reading_source: NovelSourceLibrary | None
    reading_history: ReadingHistoryLibrary | None

    __get_pydantic_json_schema__ = _library_def("NovelLibrary")


class ReadingHistoryListItemCard(_NovelCardStub):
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
    kind: Any
    at: Any

    __get_pydantic_json_schema__ = _library_def("ReadingHistoryListItemCard")


class LibraryExtras(Schema):
    """The library payload's extra keys, next to the paginated ``results``:
    the folders, the effective sort, and (only on the owner's own list)
    recommendations."""

    folders: list[LibraryFolder] = Field(..., json_schema_extra={"readOnly": True})
    sort: str = Field(..., json_schema_extra={"readOnly": True})
    recommendations: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})


NovelLibraryPage = page_schema(NovelLibrary, extras=LibraryExtras)
ReadingHistoryListItemCardPage = page_schema(ReadingHistoryListItemCard)


class NovelBookmark(Schema):
    """One library bookmark row, as returned by the bookmark endpoints."""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    novel: UUID = Field(..., json_schema_extra={"readOnly": True})
    folder: UUID | None = Field(..., json_schema_extra={"readOnly": True})
    note: str | None = Field(..., json_schema_extra={"readOnly": True})
    position: int = Field(..., json_schema_extra={"readOnly": True})
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})


class SlotEnum(str, enum.Enum):
    """* `mobile` - Mobile
    * `desktop` - Desktop
    """

    MOBILE = "mobile"
    DESKTOP = "desktop"


class ReaderSettingsSlot(Schema):
    """A saved reader-settings slot, settings included."""

    slot: SlotEnum = Field(..., json_schema_extra={"readOnly": True})
    data: Any = Field(..., json_schema_extra={"readOnly": True})
    schema_version: int = Field(..., json_schema_extra={"readOnly": True})
    revision: int = Field(..., json_schema_extra={"readOnly": True})
    updated_at: datetime = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = _wrap_ref_in_allof(handler(core_schema), "slot")
        # The merge's title stripper only drops titles from typed
        # schemas; the untyped ``data`` property would keep pydantic's.
        properties = schema.get("properties")
        if isinstance(properties, dict):
            data = properties.get("data")
            if isinstance(data, dict):
                data.pop("title", None)
        return schema


class ReaderSettingsSlotSummary(Schema):
    """A saved reader-settings slot without the settings themselves."""

    slot: SlotEnum = Field(..., json_schema_extra={"readOnly": True})
    revision: int = Field(..., json_schema_extra={"readOnly": True})
    updated_at: datetime = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "slot")


# --- Request bodies -------------------------------------------------------

_DRF_DECIMAL_RE = re.compile(r"\.0*\s*$")


def _drf_int(value: Any) -> Any:
    """DRF ``IntegerField``: ``int()`` on the string with trailing ".0" stripped."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return "invalid integer"
    try:
        return int(_DRF_DECIMAL_RE.sub("", str(value)))
    except ValueError, TypeError, OverflowError:
        return "invalid integer"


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
            return UUID(hex=value.strip())
    except ValueError, OverflowError:
        pass
    raise ValueError("Must be a valid UUID.")


def _parse_drf_uuid(value: Any) -> UUID | None:
    """The UUID a DRF ``UUIDField`` would accept, or None when it would not."""
    if isinstance(value, UUID):
        return value
    try:
        if isinstance(value, int):
            return UUID(int=value)
        if isinstance(value, str):
            return UUID(hex=value.strip())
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


def drf_reorder_body(value: Any) -> Any:
    """Replay DRF's ``ListSerializer(many=True)`` validation of the reorder body.

    Raises the DRF ``ValidationError`` itself (non-list body, null body,
    per-item errors keyed by index) so the shared handler renders the
    exact DRF bodies; a valid body comes back normalized to
    ``{"id": UUID, "position": int}`` dicts for the item schema.
    """
    if value is None:
        raise ValidationError("No data provided")
    if not isinstance(value, list):
        raise ValidationError(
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
            elif parsed_position > DRF_INT_MAX:
                item_errors["position"] = [
                    f"Ensure this value is less than or equal to {DRF_INT_MAX}."
                ]
        if item_errors:
            errors[index] = item_errors
        else:
            normalized.append({"id": parsed_id, "position": parsed_position})
    if errors:
        raise ValidationError(errors)
    return normalized


class ReorderLibraryItemInputRequest(Schema):
    """One entry of the library reorder body: a bookmark id and its position."""

    id: Annotated[UUID, BeforeValidator(_drf_uuid)]
    position: Annotated[int, BeforeValidator(_drf_int)] = Field(ge=0, le=DRF_INT_MAX)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _without_maximum(handler(core_schema), ["position"])


_LIBRARY_ITEM_INPUT_DEF: dict[str, Any] = {
    "type": "object",
    "description": "Patch one library item: note and/or folder, each optional. A folder of\n"
    'null, ``""`` or ``"null"`` clears it, as the old hand parsing accepted;\n'
    "``folder`` validates to ``UUID | None``.",
    "properties": {
        "note": {"type": "string", "nullable": True},
        "folder": {"type": "string", "nullable": True},
    },
}


def _library_item_input_def(
    cls: Any, core_schema: Any, handler: GetJsonSchemaHandler
) -> JsonSchemaValue:
    return copy.deepcopy(_LIBRARY_ITEM_INPUT_DEF)


class UpdateLibraryItemInputRequest(Schema):
    """Patch one library item: note and/or folder, each optional. A folder of
    null, ``""`` or ``"null"`` clears it, as the old hand parsing accepted;
    ``folder`` validates to ``UUID | None``.

    Runtime-lenient (``Any`` fields): the router loads the bookmark
    first (404 wins over a bad body, as under DRF), then the service
    replays this serializer's exact validation.
    """

    note: Any = Field(default_factory=lambda: None)
    folder: Any = Field(default_factory=lambda: None)

    __get_pydantic_json_schema__ = classmethod(_library_item_input_def)


class PatchedUpdateLibraryItemInputRequest(Schema):
    """Patch one library item: note and/or folder, each optional. A folder of
    null, ``""`` or ``"null"`` clears it, as the old hand parsing accepted;
    ``folder`` validates to ``UUID | None``.
    """

    note: Any = Field(default_factory=lambda: None)
    folder: Any = Field(default_factory=lambda: None)

    __get_pydantic_json_schema__ = classmethod(_library_item_input_def)


_READER_SETTINGS_WRITE_DEF: dict[str, Any] = {
    "type": "object",
    "description": "A save of one device type's reader settings. `base_revision` is the revision the client\n"
    "started from, or null when it has never seen a copy. The keys inside `data` are not checked:\n"
    "the client cleans them on load.",
    "properties": {
        "data": {},
        "schema_version": {"type": "integer", "minimum": 1},
        "base_revision": {"type": "integer", "minimum": 1, "nullable": True},
    },
    "required": ["base_revision", "data", "schema_version"],
}


class ReaderSettingsWriteRequest(Schema):
    """
    A save of one device type's reader settings. `base_revision` is the revision the client
    started from, or null when it has never seen a copy. The keys inside `data` are not checked:
    the client cleans them on load.

    Runtime-lenient: the unknown-slot 404 precedes body validation
    under DRF, so the service replays this serializer after it.
    """

    data: Any = Field(default_factory=lambda: None)
    schema_version: Any = Field(default_factory=lambda: None)
    base_revision: Any = Field(default_factory=lambda: None)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return copy.deepcopy(_READER_SETTINGS_WRITE_DEF)


def _drf_progress(value: Any) -> Any:
    """DRF ``_ProgressField``: a JSON number strictly, and finite."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        # A sentinel string: pydantic's float error maps to DRF's text.
        return "invalid number"
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("A valid number is required.")
    # In the validator (not Field(ge/le), whose "1.0" rendering would
    # leak into the message) so the texts stay DRF's.
    if number < 0:
        raise ValueError("Ensure this value is greater than or equal to 0.")
    if number > 1:
        raise ValueError("Ensure this value is less than or equal to 1.")
    return number


class SaveReadingPositionInputRequest(Schema):
    """Body of a reading-position save: ``progress`` from 0 (top) to 1 (end)."""

    # Runtime-optional (see module docstring): the router replays the
    # required-field error itself; the published schema still
    # requires progress, as spectacular emitted it.
    progress: Annotated[float | None, BeforeValidator(_drf_progress)] = Field(
        default_factory=lambda: None,
        ge=0,
        le=1,
        json_schema_extra={"format": "double"},
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(handler(core_schema), ["progress"])


# --- Library list query (``Query[LibraryQuery]``) ---------------------

LibrarySort = Literal["custom", "title", "date_added", "rating"]


def _library_folder(value: Any) -> Any:
    """The ``folder`` parameter: ``all``, ``unfiled`` or a folder id (a UUID)."""
    if value == "":
        raise PydanticUseDefault()
    if not isinstance(value, str):
        return value
    trimmed = value.strip()
    if not trimmed:
        raise ValueError("This field may not be blank.")
    message = char_error(trimmed)
    if message is not None:
        raise ValueError(message)
    if trimmed in ("all", "unfiled"):
        return trimmed
    try:
        return UUID(trimmed)
    except ValueError:
        raise ValueError("folder must be 'all', 'unfiled' or a folder id.") from None


def _library_languages(values: list[str]) -> list[str]:
    """Comma-split, normalized, de-duplicated supported codes; the first error wins.

    Not ``query._normalize_languages``: that one runs on ``TrimmedText`` items, so
    NUL errors come per item; here the list is checked as raw values and the first
    error (NUL on the normalized code, then unsupported) raised ends the whole list.
    """
    languages: list[str] = []
    for value in values:
        for part in value.split(","):
            code = normalize_language(part)
            if not code:
                continue
            message = char_error(code)
            if message is not None:
                raise ValueError(message)
            if code not in SUPPORTED_LANGUAGES_SET:
                raise ValueError(f"Unsupported language: {code}.")
            if code not in languages:
                languages.append(code)
    return languages


class LibraryQuery(Schema):
    """Query parameters of the library lists (the owner's and the public profile's)."""

    search: TrimmedText = ""
    folder: Annotated[
        str | UUID,
        BeforeValidator(_library_folder),
        WithJsonSchema({"type": "string"}),
    ] = "all"
    sort: Annotated[LibrarySort, BLANK_IS_DEFAULT] = "custom"
    languages: Annotated[list[str], AfterValidator(_library_languages)] = Field(
        default_factory=list
    )
