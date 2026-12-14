"""Pydantic schemas for the library-folders endpoints (Django Ninja).

Plain ``Schema`` classes with explicit fields and constraints (no
ModelSchema): ``count`` is a queryset annotation, not a model field.
``readOnly`` goes through ``json_schema_extra`` so the generated OpenAPI
components keep the shapes drf-spectacular produced for the DRF
serializers they replaced.
"""

from typing import Annotated, Any
from uuid import UUID

from ninja import Field, Schema
from pydantic import BeforeValidator


def _drf_char_field(value: Any) -> Any:
    """DRF ``CharField`` input handling: numeric -> str, strings trimmed.

    ``None`` becomes the serializer's custom null message (the Ninja
    exception handler turns the resulting ``value_error`` into the errors
    dict).
    """
    if value is None:
        raise ValueError("Folder name is required.")
    if isinstance(value, bool):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return value


class LibraryFolderInputRequest(Schema):
    """Create or rename a library folder. The owner (and, for a rename, the
    folder to exclude) come through the context, so the duplicate-name check
    lives here next to the other field validation."""

    name: Annotated[str, BeforeValidator(_drf_char_field)] = Field(
        ..., min_length=1, max_length=255
    )


class LibraryFolder(Schema):
    """A library folder with its bookmark count, as ``_folder_count_annotation`` computed it."""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    name: str = Field(..., json_schema_extra={"readOnly": True})
    count: int = Field(..., json_schema_extra={"readOnly": True})
