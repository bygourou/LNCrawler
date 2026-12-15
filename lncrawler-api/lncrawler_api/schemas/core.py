"""Shared pydantic schemas used across Ninja domains.

Components that more than one domain's operations reference (e.g. the
compact user shape, the ``me`` payload) live here so every domain shares
one component definition in the merged OpenAPI schema -- just as the DRF
serializers were shared. Domain-specific schemas stay in
``lncrawler_api.schemas.<domain>``.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from ninja import Field, Schema
from pydantic import GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

__all__ = [
    "Job",
    "JobSearchResults",
    "JobStatusEnum",
    "JobTypeEnum",
    "SearchResultGroup",
    "SearchSource",
    "SelectedNovel",
    "UserCompact",
]


class UserCompact(Schema):
    """Serializes a user through one of three profiles.

    ``me`` is the owner's editable payload (default); ``compact`` is the tiny
    identity other payloads nest; ``public`` is the public profile header,
    whose section payloads (stats, genres, recent reads) are only included when
    the owner's privacy settings allow the requesting viewer.
    """

    id: int = Field(..., json_schema_extra={"readOnly": True})
    username: str = Field(
        ...,
        description="Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only.",
        pattern=r"^[\w.@+-]+$",
        max_length=150,
    )
    # default_factory (not "= None") keeps pydantic from emitting a
    # "default": null the spectacular original never had.
    profile_pic: str | None = Field(
        default_factory=lambda: None, json_schema_extra={"format": "uri"}
    )


def _force_required(schema: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    """Publish ``fields`` as required/non-nullable while staying omittable at runtime.

    The stored crawler snapshots (``selected_novel``, ``search_results``
    groups) are partial dicts: DRF omitted absent keys but spectacular
    still marked the read-only fields required. Pydantic fields here are
    therefore ``| None`` with defaults (absent -> omitted via the
    operation's ``exclude_unset``), and this hook restores the frozen
    component shape -- the same trick ``ChatMessage`` uses for ``user``.
    """
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name in fields:
            prop = properties.get(name)
            if not isinstance(prop, dict):
                continue
            branches = prop.pop("anyOf", None)
            if isinstance(branches, list):
                ref = next(
                    (
                        branch["$ref"]
                        for branch in branches
                        if isinstance(branch, dict) and "$ref" in branch
                    ),
                    None,
                )
                typed = next(
                    (
                        branch
                        for branch in branches
                        if isinstance(branch, dict) and "type" in branch
                    ),
                    None,
                )
                if ref is not None:
                    properties[name] = {"allOf": [{"$ref": ref}], **prop}
                elif typed is not None:
                    properties[name] = {**typed, **prop}
        required = schema.setdefault("required", [])
        for name in fields:
            if name not in required:
                required.append(name)
    return schema


def _wrap_ref_in_allof(schema: dict[str, Any], field: str) -> dict[str, Any]:
    """Spectacular wraps a referenced field in ``allOf`` when siblings
    (``readOnly``) sit beside it; pydantic emits a bare ``$ref``."""
    properties = schema.get("properties")
    if isinstance(properties, dict):
        prop = properties.get(field)
        if isinstance(prop, dict) and "$ref" in prop:
            ref = prop.pop("$ref")
            properties[field] = {"allOf": [{"$ref": ref}], **prop}
    return schema


class JobStatusEnum(StrEnum):
    """* `created` - Created
    * `searching` - Searching
    * `search_completed` - Search Completed
    * `downloading` - Downloading
    * `download_completed` - Download Completed
    * `failed` - Failed
    """

    CREATED = "created"
    SEARCHING = "searching"
    SEARCH_COMPLETED = "search_completed"
    DOWNLOADING = "downloading"
    DOWNLOAD_COMPLETED = "download_completed"
    FAILED = "failed"


class JobTypeEnum(StrEnum):
    """* `search` - Search
    * `download` - Download
    * `epub` - EPUB
    * `verify` - Verify
    """

    SEARCH = "search"
    DOWNLOAD = "download"
    EPUB = "epub"
    VERIFY = "verify"


class SearchSource(Schema):
    """One source entry of a search-results group (the crawler's stored snapshot)."""

    index: Annotated[int | None, Field(json_schema_extra={"readOnly": True})] = Field(
        default_factory=lambda: None
    )
    url: Annotated[str | None, Field(json_schema_extra={"readOnly": True})] = Field(
        default_factory=lambda: None
    )
    info: str = Field(default_factory=str)
    cover: str = Field(default_factory=str)
    added: bool = Field(default_factory=bool)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(handler(core_schema), ["index", "url"])


class SearchResultGroup(Schema):
    """One novel group of a search job's results, with its source entries."""

    index: Annotated[int | None, Field(json_schema_extra={"readOnly": True})] = Field(
        default_factory=lambda: None
    )
    title: Annotated[str | None, Field(json_schema_extra={"readOnly": True})] = Field(
        default_factory=lambda: None
    )
    sources: list[SearchSource] = Field(
        default_factory=list, json_schema_extra={"readOnly": True}
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(handler(core_schema), ["index", "sources", "title"])


class JobSearchResults(Schema):
    """The JSON snapshot stored on ``Job.search_results``.

    Its keys depend on the job type: a search snapshot carries ``results``
    (and ``partial`` while running) or ``direct_novel``/``novel_url`` for a
    direct URL; a verify sweep carries its verdict and scorecard path.
    Every field is therefore optional.
    """

    status: str = Field(default_factory=str)
    results: list[SearchResultGroup] = Field(default_factory=list)
    partial: bool = Field(default_factory=bool)
    direct_novel: bool = Field(default_factory=bool)
    novel_url: str = Field(default_factory=str)
    source_key: str = Field(default_factory=str)
    sweep_date: str = Field(default_factory=str)
    scorecard_path: str = Field(default_factory=str)
    verdict: str = Field(default_factory=str)


class SelectedNovel(Schema):
    """The novel a download job picked, as stored on ``Job.selected_novel``.

    ``folder`` is only added once the output path has been chosen, so it is
    optional; the rest are written together.
    """

    title: Annotated[str | None, Field(json_schema_extra={"readOnly": True})] = Field(
        default_factory=lambda: None
    )
    volumes: Annotated[int | None, Field(json_schema_extra={"readOnly": True})] = Field(
        default_factory=lambda: None
    )
    chapters: int | None = Field(
        default_factory=lambda: None, json_schema_extra={"readOnly": True}
    )
    url: Annotated[str | None, Field(json_schema_extra={"readOnly": True})] = Field(
        default_factory=lambda: None
    )
    folder: str = Field(default_factory=str)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(
            handler(core_schema), ["title", "volumes", "chapters", "url"]
        )


class Job(Schema):
    """A downloader job: the resource every job endpoint returns."""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    status: JobStatusEnum = Field(..., json_schema_extra={"readOnly": True})
    status_display: str = Field(..., json_schema_extra={"readOnly": True})
    job_type: JobTypeEnum = JobTypeEnum.SEARCH
    query: str | None = Field(default_factory=lambda: None, max_length=255)
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    updated_at: datetime = Field(..., json_schema_extra={"readOnly": True})
    progress: int = Field(..., json_schema_extra={"readOnly": True})
    total_items: int = Field(..., json_schema_extra={"readOnly": True})
    progress_unit: str = Field(..., json_schema_extra={"readOnly": True})
    progress_percentage: int = Field(..., json_schema_extra={"readOnly": True})
    search_results: JobSearchResults | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    selected_novel: SelectedNovel | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    output_path: str | None = Field(default_factory=lambda: None, max_length=512)
    output_files: (
        list[Annotated[str, Field(json_schema_extra={"readOnly": True})]] | None
    ) = Field(..., json_schema_extra={"readOnly": True})
    error_message: str | None = Field(default_factory=lambda: None)
    import_message: str | None = Field(default_factory=lambda: None)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "status")
