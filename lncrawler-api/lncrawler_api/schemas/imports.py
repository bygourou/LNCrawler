"""Pydantic schemas for the NovelUpdates import endpoints (Django Ninja).

Plain ``Schema`` classes publishing the components
``ParseNovelUpdatesImportInputRequest``,
``ApplyNovelUpdatesImportEntryRequest``,
``ApplyNovelUpdatesImportInputRequest``, ``NuImportEntryOutput``,
``NuImportParseOutput`` and ``NuImportApplyOutput`` exactly, so the
generated frontend client is unchanged. Input coercion follows the API's
file, UUID, text, integer and list rules, including its error texts: the
Ninja validation handler turns a ``ValueError`` raised here into the field
message verbatim (see ``api_project.ninja_api``), and the router replays the
upload checks itself where pydantic cannot (missing file, not-a-file, empty
and oversized uploads).

The parse operation takes a native Ninja ``File`` parameter (so the
upload streams through Django's upload handlers instead of being
read into memory by Ninja's body check, which would trip
``DATA_UPLOAD_MAX_MEMORY_SIZE`` on files over 2.5 MB); its published
request body is the named ``ParseNovelUpdatesImportInputRequest``
component below, multipart-only, via the view-function marker
``__ninja_multipart_schema__`` honoured in ``api_project.ninja_api``.
The router replays the other body parsers (form, JSON) by hand.

``NuImportEntryOutput.novel``/``candidates`` reuse the ``NovelCard``
pass-through stub from ``schemas.auth``: the payloads are built by
``NovelPayload`` (which the catalogue domains share), and its published
component is injected verbatim there, so the JSON stays byte-identical.
"""

import re
from typing import Annotated, Any
from uuid import UUID

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler, ValidationError
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.schemas._int_bounds import INT4_MAX
from lncrawler_api.schemas.auth import NovelCard
from lncrawler_api.schemas.core import _force_required

__all__ = [
    "ApplyNovelUpdatesImportEntryRequest",
    "ApplyNovelUpdatesImportInputRequest",
    "NuImportApplyOutput",
    "NuImportEntryOutput",
    "NuImportParseOutput",
    "ParseNovelUpdatesImportInputRequest",
]


def _uuid_input(value: Any) -> Any:
    """UUID field: ints become ``UUID(int=...)``, strings are stripped."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, UUID):
        return value
    if isinstance(value, int):
        try:
            return UUID(int=value)
        except ValueError, OverflowError:
            raise ValueError("Must be a valid UUID.") from None
    if isinstance(value, str):
        try:
            return UUID(value.strip())
        except ValueError:
            raise ValueError("Must be a valid UUID.") from None
    raise ValueError("Must be a valid UUID.")


def _folder_text(value: Any) -> Any:
    """Text field (trim, blank allowed): numbers become strings."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool):
        return value  # pydantic rejects it with the "Not a valid string." text.
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return value  # pydantic rejects it with the "Not a valid string." text.
    value = value.strip()
    # Null characters are rejected first, then surrogate characters
    # (in that order).
    if "\x00" in value:
        raise ValueError("Null characters are not allowed.")
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            raise ValueError(f"Surrogate characters are not allowed: U+{ord(char):X}.")
    return value


_ZERO_FRACTION_RE = re.compile(r"\.0*\s*$")


def _coerce_int(value: Any) -> Any:
    """Integer field: ``int()`` on the string with trailing ".0" stripped."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        # A sentinel string: pydantic's int error maps to the API's text.
        return "invalid integer"
    try:
        return int(_ZERO_FRACTION_RE.sub("", str(value)))
    except ValueError, TypeError, OverflowError:
        return "invalid integer"


def _entry_object(value: Any) -> Any:
    """Error shape for one ``entries`` item.

    A non-object item nested under ``non_field_errors`` (as the list field
    always flattened it); ``None`` keeps the field's own null
    message at the item itself.
    """
    if value is None:
        raise ValueError("This field may not be null.")
    if not isinstance(value, dict):
        message = (
            f"Invalid data. Expected a dictionary, but got {type(value).__name__}."
        )
        raise ValidationError.from_exception_data(
            title="ApplyNovelUpdatesImportEntryRequest",
            line_errors=[
                {
                    "type": "value_error",
                    "loc": ("non_field_errors",),
                    "input": value,
                    "ctx": {"error": ValueError(message)},
                }
            ],
        )
    return value


def _entry_list(value: Any) -> Any:
    """List field: ``None`` is the null message, non-lists name their type."""
    if value is None:
        raise ValueError("This field may not be null.")
    if not isinstance(value, list):
        raise ValueError(  # noqa: TRY004 -- the field-error text is part of the contract
            f'Expected a list of items but got type "{type(value).__name__}".'
        )
    return value


class ParseNovelUpdatesImportInputRequest(Schema):
    # The published component only: the runtime upload arrives via
    # the operation's ``File`` parameter and is validated by the
    # router (the upload's messages). The field is published
    # required binary, as the published schema always had it.
    file: Any = Field(default_factory=lambda: None)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            properties["file"] = {"type": "string", "format": "binary"}
        required = schema.setdefault("required", [])
        if "file" not in required:
            required.append("file")
        return schema


class ApplyNovelUpdatesImportEntryRequest(Schema):
    novel_id: Annotated[UUID, BeforeValidator(_uuid_input)]
    folder: Annotated[str, BeforeValidator(_folder_text)] = Field(
        default="", max_length=255
    )
    volume: Annotated[int, BeforeValidator(_coerce_int)] = Field(
        default=0, ge=0, le=INT4_MAX
    )
    chapter: Annotated[int, BeforeValidator(_coerce_int)] = Field(
        default=0, ge=0, le=INT4_MAX
    )


class ApplyNovelUpdatesImportInputRequest(Schema):
    # Runtime-optional so the router can replay the top-level
    # messages for a missing field and for non-object bodies (see
    # ``routers/imports.py``); the published schema still marks
    # ``entries`` required and non-nullable, as it always was.
    entries: Annotated[
        list[
            Annotated[
                ApplyNovelUpdatesImportEntryRequest, BeforeValidator(_entry_object)
            ]
        ]
        | None,
        BeforeValidator(_entry_list),
    ] = Field(default_factory=lambda: None)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(handler(core_schema), ["entries"])


class NuImportEntryOutput(Schema):
    """One parsed NU entry with its matched novel and/or fuzzy candidates.

    A novel shared by several entries (as matched novel or candidate) is
    serialized once: the view passes a ``novel_data_cache`` dict in the
    context and later occurrences reuse the first payload.
    """

    index: int = Field(..., json_schema_extra={"readOnly": True})
    title: str = Field(..., json_schema_extra={"readOnly": True})
    list_name: str = Field(..., json_schema_extra={"readOnly": True})
    folder: str = Field(..., json_schema_extra={"readOnly": True})
    volume: int = Field(..., json_schema_extra={"readOnly": True})
    chapter: int = Field(..., json_schema_extra={"readOnly": True})
    status: str = Field(..., json_schema_extra={"readOnly": True})
    novel: NovelCard | None = Field(..., json_schema_extra={"readOnly": True})
    candidates: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})


class NuImportParseOutput(Schema):
    count: int = Field(..., json_schema_extra={"readOnly": True})
    entries: list[NuImportEntryOutput] = Field(
        ..., json_schema_extra={"readOnly": True}
    )


class NuImportApplyOutput(Schema):
    """Counters for an applied NU import."""

    bookmarked: int = Field(..., json_schema_extra={"readOnly": True})
    already_bookmarked: int = Field(..., json_schema_extra={"readOnly": True})
    skipped: int = Field(..., json_schema_extra={"readOnly": True})
    progress_set: int = Field(..., json_schema_extra={"readOnly": True})
    folders_created: int = Field(..., json_schema_extra={"readOnly": True})
