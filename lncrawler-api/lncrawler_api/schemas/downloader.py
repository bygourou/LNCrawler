"""Pydantic schemas for the downloader/jobs endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``StartSearchInputRequest``, ``StartDownloadInputRequest``,
``StartDirectDownloadInputRequest``, ``SearchStatus``, ``DownloadStatus``,
``SearchResults``, ``DownloadResults`` and ``JobPage`` exactly, so the
generated frontend client is unchanged. The shared ``Job`` shape lives in
``schemas.core`` (the EPUB prepare domain reuses it). Input coercion
mirrors DRF's ``CharField``/``IntegerField`` (no trimming here:
``trim_whitespace=False``) including its error texts -- the Ninja
validation handler turns a ``ValueError`` raised here into the field
message verbatim (see ``api_project.ninja_api``).
"""

import re
from typing import Annotated, Any, Literal

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas.core import (
    Job,
    JobStatusEnum,
    SearchResultGroup,
    SelectedNovel,
    _wrap_ref_in_allof,
)
from lncrawler_api.schemas.query import BLANK_IS_DEFAULT

__all__ = [
    "DownloadResults",
    "DownloadStatus",
    "JobListQuery",
    "JobPage",
    "SearchResults",
    "SearchStatus",
    "StartDirectDownloadInputRequest",
    "StartDownloadInputRequest",
    "StartSearchInputRequest",
]


def _drf_string(value: Any) -> Any:
    """DRF ``CharField`` (``trim_whitespace=False``): numbers become strings."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, bool):
        return value  # pydantic rejects it: DRF's "Not a valid string."
    if isinstance(value, (int, float)):
        value = str(value)
    if isinstance(value, str):
        # DRF CharField appends ProhibitNullCharactersValidator then
        # ProhibitSurrogateCharactersValidator (in that order).
        if "\x00" in value:
            raise ValueError("Null characters are not allowed.")
        for char in value:
            if 0xD800 <= ord(char) <= 0xDFFF:
                raise ValueError(
                    f"Surrogate characters are not allowed: U+{ord(char):X}."
                )
    return value


def _drf_query(value: Any) -> Any:
    """Start-search ``query``: blank is exact-empty; the >=3 check strips."""
    value = _drf_string(value)
    if isinstance(value, str):
        if value == "":
            raise ValueError("This field may not be blank.")
        if len(value.strip()) < 3:
            raise ValueError("Query must be at least 3 characters long")
    return value


def _drf_novel_url(value: Any) -> Any:
    """Start-direct ``novel_url``: must start with ``http`` (untrimmed)."""
    value = _drf_string(value)
    if isinstance(value, str):
        if value == "":
            raise ValueError("This field may not be blank.")
        if not value.startswith("http"):
            raise ValueError("Valid URL is required (must start with http)")
    return value


_DRF_DECIMAL_RE = re.compile(r"\.0*\s*$")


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


class JobListQuery(Schema):
    """The ``job_type`` and ``active`` query parameters of ``downloader/jobs/``.

    A blank ``job_type`` means no type filter; a blank ``active`` is false.
    """

    job_type: Annotated[
        Literal["search", "download", "epub", "verify"] | None, BLANK_IS_DEFAULT
    ] = None
    active: Annotated[bool, BLANK_IS_DEFAULT] = False


class StartSearchInputRequest(Schema):
    query: Annotated[str, BeforeValidator(_drf_query)] = Field(..., min_length=1)


class StartDownloadInputRequest(Schema):
    novel_index: Annotated[int, BeforeValidator(_drf_int)] = 0
    source_index: Annotated[int, BeforeValidator(_drf_int)] = 0
    # Blank is allowed (means "use the indices"); the length check lives
    # in the service. ``default_factory=str`` keeps the published schema
    # free of a default spectacular never emitted.
    novel_url: Annotated[str, BeforeValidator(_drf_string)] = Field(default_factory=str)


class StartDirectDownloadInputRequest(Schema):
    novel_url: Annotated[str, BeforeValidator(_drf_novel_url)] = Field(
        ..., min_length=1
    )


class SearchStatus(Schema):
    """Progress of a search job: the job shape plus its search counters."""

    status: JobStatusEnum = Field(..., json_schema_extra={"readOnly": True})
    status_display: str = Field(..., json_schema_extra={"readOnly": True})
    query: str | None = Field(default_factory=lambda: None, max_length=255)
    search_completed: bool = Field(..., json_schema_extra={"readOnly": True})
    progress: int = Field(..., json_schema_extra={"readOnly": True})
    total_items: int = Field(..., json_schema_extra={"readOnly": True})
    progress_percentage: int = Field(..., json_schema_extra={"readOnly": True})
    has_results: bool = Field(..., json_schema_extra={"readOnly": True})
    result_count: int = Field(..., json_schema_extra={"readOnly": True})
    error: str | None = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "status")


class DownloadStatus(Schema):
    """Progress of a download job: the job shape plus completion counters."""

    job_status: str = Field(..., json_schema_extra={"readOnly": True})
    status_display: str = Field(..., json_schema_extra={"readOnly": True})
    download_completed: bool = Field(..., json_schema_extra={"readOnly": True})
    progress: int = Field(..., json_schema_extra={"readOnly": True})
    total_chapters: int = Field(..., json_schema_extra={"readOnly": True})
    total_items: int = Field(..., json_schema_extra={"readOnly": True})
    progress_unit: str = Field(..., json_schema_extra={"readOnly": True})
    progress_percentage: int = Field(..., json_schema_extra={"readOnly": True})
    selected_novel: SelectedNovel | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )


class SearchResults(Schema):
    """Results of a search job; the groups are the crawler's stored JSON snapshot."""

    results: list[SearchResultGroup] = Field(..., json_schema_extra={"readOnly": True})
    is_partial: bool


class DownloadResults(Schema):
    """Outcome of a finished download, as built by ``DownloaderService.get_download_results``."""

    output_path: str | None
    output_files: (
        list[Annotated[str, Field(json_schema_extra={"readOnly": True})]] | None
    )
    selected_novel: SelectedNovel | None
    output_slug: str | None
    import_message: str | None = Field(default_factory=lambda: None)


JobPage = page_schema(Job)
