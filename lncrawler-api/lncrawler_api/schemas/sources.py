"""Pydantic schemas for the sources/chapters endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``SourceDetail``, ``VolumeSummary``, ``ChapterContent``,
``ChapterTopComment``, ``GalleryImage``, ``SourceVoteSummary``,
``VoteOnSourceInputRequest``, ``ChapterCardSourceChaptersExtrasPage`` and
``GalleryImageSourceGalleryExtrasPage`` exactly (names, required sets,
nullability, ``readOnly``), so the generated frontend client is unchanged.
The chapter-card and reading-history shapes are the shared pass-through
stubs from ``schemas.reading_lists`` (still built by the DRF serializers
the novels/library domains keep using); the nested ``NovelDetail`` is a
pass-through stub here for the same reason -- the novels domain owns that
component and its typed schema replaces this stub at merge time. Bomb-proof
key order: stub fields are declared in the DRF serializers' profile order
and nested dicts pass through untouched, so the JSON stays byte-identical.

``VoteOnSourceInputRequest`` is guarded by ``drf_vote_body_shape``
replaying DRF's non-object-body rejection (the DRF view validated the
body before the novel/source lookup, which Ninja's own body parsing
still does).
"""

import copy
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, cast

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from rest_framework.exceptions import ValidationError as DrfValidationError

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas.auth import (
    _NovelCardStub,
    _registered_refs,
    _rewrite_refs,
)
from lncrawler_api.schemas.comments import VoteTypeEnum, _drf_vote_choice
from lncrawler_api.schemas.core import _wrap_ref_in_allof
from lncrawler_api.schemas.reading_lists import (
    ChapterCard,
    NovelSourceCard,
    ReadingHistoryDetail,
    ReadingListCard,
)

__all__ = [
    "ChapterCardSourceChaptersExtrasPage",
    "ChapterContent",
    "ChapterTopComment",
    "GalleryImage",
    "GalleryImageSourceGalleryExtrasPage",
    "NovelDetail",
    "NovelStatusEnum",
    "SourceChaptersExtras",
    "SourceDetail",
    "SourceGalleryExtras",
    "SourceVoteSummary",
    "TranslationTypeEnum",
    "VolumeSummary",
    "VoteOnSourceInputRequest",
    "WorkTypeEnum",
    "drf_vote_body_shape",
]


class WorkTypeEnum(StrEnum):
    """* `web_novel` - Web novel
    * `light_novel` - Light novel
    * `published_novel` - Published novel
    * `fanfic` - Fanfic
    * `unknown` - Unknown
    """

    WEB_NOVEL = "web_novel"
    LIGHT_NOVEL = "light_novel"
    PUBLISHED_NOVEL = "published_novel"
    FANFIC = "fanfic"
    UNKNOWN = "unknown"


class TranslationTypeEnum(StrEnum):
    """* `original` - Original
    * `fan_tl` - Fan translation
    * `official_tl` - Official translation
    * `mtl` - Machine translation
    * `unknown` - Unknown
    """

    ORIGINAL = "original"
    FAN_TL = "fan_tl"
    OFFICIAL_TL = "official_tl"
    MTL = "mtl"
    UNKNOWN = "unknown"


class NovelStatusEnum(StrEnum):
    """* `Ongoing` - Ongoing
    * `Completed` - Completed
    * `Unknown` - Unknown
    * `On Hiatus` - On Hiatus
    * `Cancelled` - Cancelled
    """

    ONGOING = "Ongoing"
    COMPLETED = "Completed"
    UNKNOWN = "Unknown"
    ON_HIATUS = "On Hiatus"
    CANCELLED = "Cancelled"


class VolumeSummary(Schema):
    """One volume row of a source's volume listing (id, title, chapter span)."""

    volume_id: int = Field(..., json_schema_extra={"readOnly": True})
    title: str = Field(..., json_schema_extra={"readOnly": True})
    start_chapter: int | None = Field(..., json_schema_extra={"readOnly": True})
    final_chapter: int | None = Field(..., json_schema_extra={"readOnly": True})
    chapter_count: int = Field(..., json_schema_extra={"readOnly": True})


# The exact spectacular definitions of ``NovelDetail`` and the nested
# shapes it references (``NovelSourceSummary``, ``SimilarNovelCard``): the
# payloads are still built by the DRF serializers, carried through the
# Any-typed stubs below (fields declared in the DRF profile order, nested
# stubs likewise, so key order stays byte-identical). ``ChapterCard``,
# ``NovelSourceCard``, ``ReadingHistoryDetail`` and the typed
# ``ReadingListCard`` are the shared stubs/schemas from
# ``schemas.reading_lists``.
_NOVEL_DETAIL_DEF: dict[str, Any] = {
    "type": "object",
    "description": "Serializes a novel through one of three profiles.\n"
    "\n"
    "``card`` is the lightweight card (default), ``detail`` adds the "
    "nested\n"
    "sources / viewer rating / similar novels / reading lists, and "
    "``library``\n"
    "is the bookmark row a library item shows: the bookmark's folder, note "
    "and\n"
    "rating plus the progress the viewer may see. Only the fields a "
    "profile\n"
    "emits are built, so detail-only work never runs for card rows.",
    "properties": {
        "id": {"type": "string", "format": "uuid", "readOnly": True},
        "slug": {"type": "string", "maxLength": 255, "pattern": "^[-a-zA-Z0-9_]+$"},
        "sources": {
            "type": "array",
            "items": {"$ref": "#/$defs/NovelSourceSummary"},
            "readOnly": True,
        },
        "avg_rating": {
            "type": "number",
            "format": "double",
            "nullable": True,
            "readOnly": True,
        },
        "rating_count": {"type": "integer", "readOnly": True},
        "user_rating": {"type": "integer", "nullable": True, "readOnly": True},
        "total_views": {"type": "integer", "readOnly": True},
        "weekly_views": {"type": "integer", "readOnly": True},
        "suggested_source": {
            "allOf": [{"$ref": "#/$defs/NovelSourceSummary"}],
            "readOnly": True,
            "nullable": True,
        },
        "is_adult": {"type": "boolean", "readOnly": True},
        "is_bookmarked": {"type": "boolean", "nullable": True, "readOnly": True},
        "comment_count": {"type": "integer", "maximum": 2147483647, "minimum": 0},
        "reading_history": {
            "allOf": [{"$ref": "#/$defs/ReadingHistoryDetail"}],
            "readOnly": True,
            "nullable": True,
        },
        "reading_source": {
            "allOf": [{"$ref": "#/$defs/NovelSourceSummary"}],
            "readOnly": True,
            "nullable": True,
        },
        "similar_novels": {
            "type": "array",
            "items": {"$ref": "#/$defs/SimilarNovelCard"},
            "readOnly": True,
        },
        "reading_lists": {
            "type": "array",
            "items": {"$ref": "#/$defs/ReadingListCard"},
            "readOnly": True,
        },
        "is_dmca": {"type": "boolean"},
    },
    "required": [
        "avg_rating",
        "id",
        "is_adult",
        "is_bookmarked",
        "rating_count",
        "reading_history",
        "reading_lists",
        "reading_source",
        "similar_novels",
        "slug",
        "sources",
        "suggested_source",
        "total_views",
        "user_rating",
        "weekly_views",
    ],
}

_NOVEL_SOURCE_SUMMARY_DEF: dict[str, Any] = {
    "type": "object",
    "description": "Serializes a novel source through one of four profiles.\n"
    "\n"
    "``card`` is the trimmed payload novel cards read (default), which "
    "lets\n"
    "``sources_queryset('card')`` skip the matching prefetches and\n"
    "annotations; ``library`` is the few columns a library item shows (and "
    "the\n"
    "source page's preview of it); ``summary`` is the lighter per-source "
    "payload\n"
    "the source page's \"other sources\" list and the novel detail's "
    "nested sources\n"
    "read; ``detail`` is everything the current source's page needs.",
    "properties": {
        "id": {"type": "integer", "readOnly": True},
        "title": {"type": "string", "maxLength": 500},
        "source_slug": {"type": "string", "readOnly": True},
        "novel_slug": {"type": "string", "readOnly": True},
        "source_name": {"type": "string", "readOnly": True},
        "edition": {"type": "string", "nullable": True, "readOnly": True},
        "cover_min_url": {"type": "string", "nullable": True, "readOnly": True},
        "language": {"type": "string", "maxLength": 100},
        "chapters_count": {"type": "integer", "maximum": 2147483647, "minimum": 0},
        "available_chapters_count": {
            "type": "integer",
            "maximum": 2147483647,
            "minimum": 0,
        },
        "latest_available_chapter": {
            "allOf": [{"$ref": "#/$defs/ChapterCard"}],
            "readOnly": True,
            "nullable": True,
        },
        "last_chapter_update": {
            "type": "string",
            "format": "date-time",
            "nullable": True,
        },
        "vote_score": {"type": "integer", "readOnly": True},
        "user_vote": {"type": "string", "nullable": True, "readOnly": True},
        "is_disabled": {"type": "boolean", "readOnly": True},
    },
    "required": [
        "cover_min_url",
        "edition",
        "id",
        "is_disabled",
        "latest_available_chapter",
        "novel_slug",
        "source_name",
        "source_slug",
        "title",
        "user_vote",
        "vote_score",
    ],
}

_SIMILAR_NOVEL_CARD_DEF: dict[str, Any] = {
    "type": "object",
    "description": "A novel card carrying its similarity to the novel it was picked for.\n"
    "\n"
    "The score is not on the novel: the caller passes it in the context "
    "as\n"
    "``similarity``.",
    "properties": {
        "id": {"type": "string", "format": "uuid", "readOnly": True},
        "slug": {"type": "string", "maxLength": 255, "pattern": "^[-a-zA-Z0-9_]+$"},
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
        "is_bookmarked": {"type": "boolean", "nullable": True, "readOnly": True},
        "comment_count": {"type": "integer", "maximum": 2147483647, "minimum": 0},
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
        "created_at": {"type": "string", "format": "date-time", "readOnly": True},
        "similarity": {"type": "number", "format": "double", "readOnly": True},
    },
    "required": [
        "avg_rating",
        "created_at",
        "id",
        "is_adult",
        "is_bookmarked",
        "languages",
        "rating_count",
        "reading_history",
        "reading_source",
        "similarity",
        "slug",
        "suggested_source",
        "total_views",
        "weekly_views",
    ],
}


def _self_spectacular_def(definition: dict[str, Any]) -> Any:
    """Hook factory publishing a verbatim spectacular definition.

    Mirrors ``schemas.auth._spectacular_def``: traverse the generated
    schema first so the nested stub definitions register, then rewrite
    the published definition's ``#/$defs/`` refs to the registered
    strings -- the merge step dedupes them against spectacular's
    identical components (and against the novels domain's typed schemas
    once that port lands).
    """

    def hook(
        cls: Any, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        generated = handler(core_schema["schema"])
        refs = _registered_refs(cls, generated)
        return cast(
            "dict[str, Any]",
            _rewrite_refs(copy.deepcopy(definition), refs),
        )

    return classmethod(hook)


class NovelSourceSummary(_NovelCardStub):
    id: Any
    title: Any
    source_slug: Any
    novel_slug: Any
    source_name: Any
    edition: Any
    cover_min_url: Any
    language: Any
    chapters_count: Any
    available_chapters_count: Any
    latest_available_chapter: ChapterCard | None
    last_chapter_update: Any
    vote_score: Any
    user_vote: Any
    is_disabled: Any

    __get_pydantic_json_schema__ = _self_spectacular_def(_NOVEL_SOURCE_SUMMARY_DEF)


class SimilarNovelCard(_NovelCardStub):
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
    similarity: Any

    __get_pydantic_json_schema__ = _self_spectacular_def(_SIMILAR_NOVEL_CARD_DEF)


class NovelDetail(_NovelCardStub):
    """Serializes a novel through one of three profiles.

    ``card`` is the lightweight card (default), ``detail`` adds the nested
    sources / viewer rating / similar novels / reading lists, and ``library``
    is the bookmark row a library item shows: the bookmark's folder, note and
    rating plus the progress the viewer may see. Only the fields a profile
    emits are built, so detail-only work never runs for card rows.
    """

    id: Any
    slug: Any
    sources: list[NovelSourceSummary]
    avg_rating: Any
    rating_count: Any
    user_rating: Any
    total_views: Any
    weekly_views: Any
    suggested_source: NovelSourceSummary | None
    is_adult: Any
    is_bookmarked: Any
    comment_count: Any
    reading_history: ReadingHistoryDetail | None
    reading_source: NovelSourceSummary | None
    similar_novels: list[SimilarNovelCard]
    reading_lists: list[ReadingListCard]
    is_dmca: Any

    __get_pydantic_json_schema__ = _self_spectacular_def(_NOVEL_DETAIL_DEF)


class SourceDetail(Schema):
    """The source page payload: the source detail profile plus its novel.

    The nested novel is the detail-profile novel the view fetched with
    ``novel_queryset`` (the source's own novel relation lacks those
    annotations); the view passes it in the context as ``novel``.
    """

    id: int = Field(..., json_schema_extra={"readOnly": True})
    title: str = Field(..., max_length=500)
    source_url: str = Field(..., max_length=500)
    source_name: str = Field(..., json_schema_extra={"readOnly": True})
    source_slug: str = Field(..., json_schema_extra={"readOnly": True})
    edition: str | None = Field(..., json_schema_extra={"readOnly": True})
    authors: list[str] = Field(..., json_schema_extra={"readOnly": True})
    tags: list[str] = Field(..., json_schema_extra={"readOnly": True})
    genres: list[str] = Field(..., json_schema_extra={"readOnly": True})
    # Not in spectacular's required set (the model fields carry defaults).
    work_type: WorkTypeEnum = Field(default_factory=lambda: WorkTypeEnum.UNKNOWN)
    translation_type: TranslationTypeEnum = Field(
        default_factory=lambda: TranslationTypeEnum.UNKNOWN
    )
    language: str = Field(default_factory=lambda: "", max_length=100)
    synopsis: str | None = Field(..., json_schema_extra={"readOnly": True})
    has_crawler: bool | None = Field(..., json_schema_extra={"readOnly": True})
    chapters_count: int = Field(default_factory=lambda: 0, ge=0, le=2147483647)
    available_chapters_count: int = Field(
        default_factory=lambda: 0, ge=0, le=2147483647
    )
    volumes: list[VolumeSummary] | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    last_chapter_update: datetime | None = Field(default_factory=lambda: None)
    upvotes: int = Field(default_factory=lambda: 0, ge=-2147483648, le=2147483647)
    downvotes: int = Field(default_factory=lambda: 0, ge=-2147483648, le=2147483647)
    vote_score: int = Field(..., json_schema_extra={"readOnly": True})
    user_vote: str | None = Field(..., json_schema_extra={"readOnly": True})
    novel_id: str = Field(..., json_schema_extra={"readOnly": True})
    novel_slug: str = Field(..., json_schema_extra={"readOnly": True})
    novel_title: str = Field(..., json_schema_extra={"readOnly": True})
    cover_url: str | None = Field(..., json_schema_extra={"readOnly": True})
    latest_available_chapter: ChapterCard | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    first_available_chapter: ChapterCard | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    reading_history: ReadingHistoryDetail | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    overview_url: str | None = Field(..., json_schema_extra={"readOnly": True})
    novelupdates_url: str | None = Field(default_factory=lambda: None)
    status: NovelStatusEnum = Field(default_factory=lambda: NovelStatusEnum.UNKNOWN)
    editors: list[str] = Field(..., json_schema_extra={"readOnly": True})
    translators: list[str] = Field(..., json_schema_extra={"readOnly": True})
    alternative_titles: list[str] = Field(..., json_schema_extra={"readOnly": True})
    original_publisher: str | None = Field(default_factory=lambda: None, max_length=500)
    english_publisher: str | None = Field(default_factory=lambda: None, max_length=500)
    is_adult: bool = Field(..., json_schema_extra={"readOnly": True})
    adult_tags: list[str] = Field(..., json_schema_extra={"readOnly": True})
    novel: NovelDetail = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = _wrap_ref_in_allof(handler(core_schema), "novel")
        # Spectacular published the three defaulted enum fields as bare
        # $refs; pydantic wraps a defaulted ref in a single-item allOf.
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for field_name in ("work_type", "translation_type", "status"):
                prop = properties.get(field_name)
                if (
                    isinstance(prop, dict)
                    and set(prop) == {"allOf"}
                    and len(prop["allOf"]) == 1
                    and "$ref" in prop["allOf"][0]
                ):
                    properties[field_name] = {"$ref": prop["allOf"][0]["$ref"]}
        properties = schema.get("properties")
        if isinstance(properties, dict):
            # Spectacular published the URLField's blank-string arm
            # beside the uri arm under oneOf; restore it verbatim.
            properties["novelupdates_url"] = {
                "nullable": True,
                "oneOf": [
                    {"type": "string", "format": "uri", "maxLength": 500},
                    {"type": "string", "maxLength": 0},
                ],
            }
        return schema


class ChapterTopComment(Schema):
    """The highest-voted root comment on a chapter, as summarized for the reader."""

    id: str = Field(..., json_schema_extra={"readOnly": True})
    author_name: str = Field(..., json_schema_extra={"readOnly": True})
    message: str | None = Field(..., json_schema_extra={"readOnly": True})
    contains_spoiler: bool = Field(..., json_schema_extra={"readOnly": True})
    vote_score: int = Field(..., json_schema_extra={"readOnly": True})


class ChapterContent(Schema):
    """Serializes chapter information.

    ``card`` is the lightweight chapter row (default); ``content`` adds the
    chapter body, navigation and the comment summary of the chapter.
    """

    id: int = Field(..., json_schema_extra={"readOnly": True})
    chapter_id: int = Field(..., ge=-2147483648, le=2147483647)
    number: int | float = Field(
        ...,
        description="The number readers see: the parsed/site number, else the position.",
        json_schema_extra={"readOnly": True},
    )
    title: str = Field(..., max_length=500)
    display_title: str = Field(..., json_schema_extra={"readOnly": True})
    url: str = Field(..., max_length=500, json_schema_extra={"format": "uri"})
    novel_title: str = Field(..., json_schema_extra={"readOnly": True})
    novel_id: str = Field(..., json_schema_extra={"readOnly": True})
    novel_slug: str = Field(..., json_schema_extra={"readOnly": True})
    source_id: str = Field(..., json_schema_extra={"readOnly": True})
    source_name: str = Field(..., json_schema_extra={"readOnly": True})
    source_slug: str = Field(..., json_schema_extra={"readOnly": True})
    language: str = Field(..., json_schema_extra={"readOnly": True})
    body: str | None = Field(..., json_schema_extra={"readOnly": True})
    prev_chapter: int | None = Field(..., json_schema_extra={"readOnly": True})
    next_chapter: int | None = Field(..., json_schema_extra={"readOnly": True})
    next_chapter_number: int | float | None = Field(
        ...,
        description="The number readers see for the next available chapter "
        "(``display_number``), else None.\n"
        "\n"
        "The reader's end-of-chapter block labels the link with the number the chapter list\n"
        "shows, not the chapter's position, which differ on a v3 source.",
        json_schema_extra={"readOnly": True},
    )
    prev_chapter_id: int | None = Field(..., json_schema_extra={"readOnly": True})
    next_chapter_id: int | None = Field(..., json_schema_extra={"readOnly": True})
    images_path: str | None = Field(..., json_schema_extra={"readOnly": True})
    source_overview_image_url: str | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    comment_count: int = Field(..., json_schema_extra={"readOnly": True})
    top_comment: ChapterTopComment | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        # Spectacular published the display numbers as a oneOf of the
        # integer and double arms; pydantic emits anyOf without the
        # double format. Restore the published shapes verbatim.
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            number_union = {
                "oneOf": [
                    {"type": "integer"},
                    {"type": "number", "format": "double"},
                ]
            }
            number = properties.get("number")
            if isinstance(number, dict):
                number.pop("anyOf", None)
                number.update(number_union)
            next_number = properties.get("next_chapter_number")
            if isinstance(next_number, dict):
                next_number.pop("anyOf", None)
                next_number.update(number_union)
                next_number["nullable"] = True
        return schema


class GalleryImage(Schema):
    """Serializes image information for the gallery"""

    chapter_id: int
    chapter_display_title: str
    image_url: str
    image_name: str


class SourceVoteSummary(Schema):
    """A source vote's summary: the counts plus the vote just cast."""

    upvotes: int = Field(..., json_schema_extra={"readOnly": True})
    downvotes: int = Field(..., json_schema_extra={"readOnly": True})
    vote_score: int = Field(..., json_schema_extra={"readOnly": True})
    user_vote: str = Field(..., json_schema_extra={"readOnly": True})


def drf_vote_body_shape(value: Any) -> Any:
    """DRF's Serializer ``invalid`` error for a non-object JSON body.

    Applied as a ``BeforeValidator`` on the vote operation's payload (the
    reorder precedent in ``schemas.reading_lists``): it receives the raw
    JSON value and raises the DRF ``ValidationError`` itself, so the
    shared handler renders ``non_field_errors`` flattening to the detail
    exactly as DRF did. Anything else passes through to the model.
    """
    if isinstance(value, (dict, VoteOnSourceInputRequest)):
        return value
    if value is None:
        message = "No data provided"
    else:
        message = (
            f"Invalid data. Expected a dictionary, but got {type(value).__name__}."
        )
    raise DrfValidationError({"non_field_errors": [message]}, code="invalid")


class VoteOnSourceInputRequest(Schema):
    vote_type: Annotated[VoteTypeEnum, BeforeValidator(_drf_vote_choice)] = Field(...)


class SourceChaptersExtras(Schema):
    """The source a chapter page belongs to, next to the paginated chapters.

    ``page`` is the page this response serves (the ``around`` page when the
    client sent none), so clients never parse next/previous links for it.
    """

    page: int
    novel_id: str
    novel_title: str
    novel_slug: str
    source_id: str
    source_name: str
    source_slug: str
    is_dmca: bool
    has_volumes: bool
    source_overview_image_url: str | None


class SourceGalleryExtras(Schema):
    """The source a gallery page belongs to, next to the paginated images."""

    novel_id: str
    novel_title: str
    novel_slug: str
    source_id: str
    source_name: str
    source_slug: str


ChapterCardSourceChaptersExtrasPage = page_schema(
    ChapterCard, extras=SourceChaptersExtras
)
GalleryImageSourceGalleryExtrasPage = page_schema(
    GalleryImage, extras=SourceGalleryExtras
)
