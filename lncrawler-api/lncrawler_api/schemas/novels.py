"""Pydantic schemas for the novels endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``RateNovelInputRequest``, ``RatingSummary``, ``AutocompleteSuggestion``,
``SearchNovelsFilters``, ``SearchNovelsExtras``, ``HomePage``,
``NovelCardPage`` and ``NovelCardSearchNovelsExtrasPage`` exactly
(names, required sets, nullability, ``readOnly``), so the generated
frontend client is unchanged. Input coercion mirrors DRF's
``IntegerField`` including its error texts: the Ninja validation
handler turns a ``ValueError`` raised here into the field message
verbatim (see ``api_project.ninja_api``).

The novel profile payloads (``NovelDetail``, ``SimilarNovelCard``,
``NovelSourceSummary``, ``ReviewCard``) are built by the payload classes
(``NovelPayload``, ``SimilarNovelPayload``, ``NovelSourcePayload``,
``ReviewPayload``), so they travel through pass-through stubs declared in
the payload's field order (keeping the JSON key order byte-identical), with their published definitions
injected verbatim below -- the same mechanism ``schemas.auth`` uses
for ``NovelCard``. ``NovelCard``/``NovelSourceCard``/``ChapterCard``/
``ReadingHistoryDetail`` stubs are reused from
``schemas.reading_lists`` rather than copied a third time.
"""

import copy
import re
from typing import Annotated, Any, Literal, cast

from ninja import Field, Schema
from pydantic import BeforeValidator, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.pagination import page_schema
from lncrawler_api.schemas.auth import (
    _NovelCardStub,
    _registered_refs,
    _rewrite_refs,
)
from lncrawler_api.schemas.core import UserCompact, _force_required
from lncrawler_api.schemas.query import (
    BLANK_IS_DEFAULT,
    DRF_FLOAT,
    DRF_INTEGER,
    CheckedText,
    Languages,
    TrimmedText,
)
from lncrawler_api.schemas.reading_lists import (
    ChapterCard,
    NovelCard,
    NovelSourceCard,
    ReadingHistoryDetail,
    ReadingListCard,
)
from lncrawler_api.schemas.reviews import RatingEnum

__all__ = [
    "AutocompleteQuery",
    "AutocompleteSuggestion",
    "HomePage",
    "LanguagesQuery",
    "NovelCardPage",
    "NovelCardSearchNovelsExtrasPage",
    "NovelDetail",
    "NovelSort",
    "NovelSourceSummary",
    "NovelStatusFilter",
    "RateNovelInputRequest",
    "RatingSummary",
    "ReviewCard",
    "SearchNovelsExtras",
    "SearchNovelsFilters",
    "SearchNovelsQuery",
    "SimilarNovelCard",
]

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


# The exact spectacular definitions for the profile payloads whose
# nested shapes no ported domain has typed yet (see module docstring).
# ``$ref`` targets use the ``#/$defs/`` spelling the hook below rewrites
# to the refs pydantic registers for the stub classes.
_SPECTACULAR_DEFS: dict[str, Any] = {
    "NovelDetail": {
        "type": "object",
        "description": "Serializes a novel through one of three profiles.\n"
        "\n"
        "``card`` is the lightweight card (default), ``detail`` adds the nested\n"
        "sources / viewer rating / similar novels / reading lists, and ``library``\n"
        "is the bookmark row a library item shows: the bookmark's folder, note and\n"
        "rating plus the progress the viewer may see. Only the fields a profile\n"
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
            "user_rating": {
                "type": "integer",
                "nullable": True,
                "readOnly": True,
            },
            "total_views": {"type": "integer", "readOnly": True},
            "weekly_views": {"type": "integer", "readOnly": True},
            "suggested_source": {
                "allOf": [{"$ref": "#/$defs/NovelSourceSummary"}],
                "readOnly": True,
                "nullable": True,
            },
            "is_adult": {"type": "boolean", "readOnly": True},
            "is_bookmarked": {
                "type": "boolean",
                "nullable": True,
                "readOnly": True,
            },
            "comment_count": {
                "type": "integer",
                "maximum": 2147483647,
                "minimum": 0,
            },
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
    },
    "NovelSourceSummary": {
        "type": "object",
        "description": "Serializes a novel source through one of four profiles.\n"
        "\n"
        "``card`` is the trimmed payload novel cards read (default), which lets\n"
        "``sources_queryset('card')`` skip the matching prefetches and\n"
        "annotations; ``library`` is the few columns a library item shows (and the\n"
        "source page's preview of it); ``summary`` is the lighter per-source payload\n"
        "the source page's \"other sources\" list and the novel detail's nested sources\n"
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
            "chapters_count": {
                "type": "integer",
                "maximum": 2147483647,
                "minimum": 0,
            },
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
    },
    "SimilarNovelCard": {
        "type": "object",
        "description": "A novel card carrying its similarity to the novel it was picked for.\n"
        "\n"
        "The score is not on the novel: the caller passes it in the context as\n"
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
            "is_bookmarked": {
                "type": "boolean",
                "nullable": True,
                "readOnly": True,
            },
            "comment_count": {
                "type": "integer",
                "maximum": 2147483647,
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
    },
    "ReviewCard": {
        "type": "object",
        "description": "Serializes a review through one of two profiles.\n"
        "\n"
        "``detail`` includes reactions and counts (default); ``card`` is the core\n"
        "review card the home feed renders.",
        "properties": {
            "id": {"type": "string", "format": "uuid", "readOnly": True},
            "novel_title": {"type": "string", "nullable": True, "readOnly": True},
            "novel_slug": {"type": "string", "readOnly": True},
            "user": {
                "allOf": [{"$ref": "#/$defs/UserCompact"}],
                "readOnly": True,
            },
            "title": {"type": "string", "maxLength": 200},
            "content": {"type": "string"},
            "rating": {
                "allOf": [{"$ref": "#/$defs/RatingEnum"}],
                "minimum": -2147483648,
                "maximum": 2147483647,
            },
            "created_at": {"type": "string", "format": "date-time", "readOnly": True},
        },
        "required": [
            "content",
            "created_at",
            "id",
            "novel_slug",
            "novel_title",
            "rating",
            "title",
            "user",
        ],
    },
}


def _spectacular_def(name: str) -> Any:
    def hook(
        cls: Any, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        generated = handler(core_schema["schema"])
        refs = _registered_refs(cls, generated)
        return cast(
            "dict[str, Any]",
            _rewrite_refs(copy.deepcopy(_SPECTACULAR_DEFS[name]), refs),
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

    __get_pydantic_json_schema__ = _spectacular_def("NovelSourceSummary")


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

    __get_pydantic_json_schema__ = _spectacular_def("SimilarNovelCard")


class NovelDetail(_NovelCardStub):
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

    __get_pydantic_json_schema__ = _spectacular_def("NovelDetail")


class ReviewCard(_NovelCardStub):
    id: Any
    novel_title: Any
    novel_slug: Any
    user: UserCompact
    title: Any
    content: Any
    rating: RatingEnum
    created_at: Any

    __get_pydantic_json_schema__ = _spectacular_def("ReviewCard")


class RateNovelInputRequest(Schema):
    # Runtime-optional so the router can replay DRF's required-field
    # and non-object-body errors itself (see ``routers.novels``); the
    # published schema still marks ``rating`` required and
    # non-nullable, exactly as spectacular did.
    rating: Annotated[int | None, BeforeValidator(_drf_int)] = Field(
        default_factory=lambda: None, ge=1, le=5
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _force_required(handler(core_schema), ["rating"])


class RatingSummary(Schema):
    """A novel's rating after the viewer rates it."""

    avg_rating: float | None = Field(..., json_schema_extra={"format": "double"})
    rating_count: int = Field(...)
    user_rating: int = Field(...)


class AutocompleteSuggestion(Schema):
    """One autocomplete entry; ``alias`` is the matched name when it is an alias."""

    name: str = Field(...)
    count: int = Field(...)
    # Omitted (not null) when the canonical name matched directly; the
    # operation serializes with exclude_unset. default_factory keeps
    # the published property free of a "default": null.
    alias: str | None = Field(default_factory=lambda: None)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            prop = properties.get("alias")
            if isinstance(prop, dict):
                branches = prop.pop("anyOf", None)
                if isinstance(branches, list):
                    typed = next(
                        (
                            branch
                            for branch in branches
                            if isinstance(branch, dict) and "type" in branch
                        ),
                        None,
                    )
                    if typed is not None:
                        properties["alias"] = {**typed, **prop}
        return schema


class SearchNovelsFilters(Schema):
    """The filter facets the search page offers, next to the search results."""

    statuses: list[str] = Field(...)


class SearchNovelsExtras(Schema):
    """Side data of a search page: the adult matches the hide filter dropped."""

    hidden_adult: int = Field(...)
    filters: SearchNovelsFilters = Field(...)


class HomePage(Schema):
    """The home page sections, each serialized with its usual profile."""

    top_novels: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})
    trending_novels: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})
    top_rated_novels: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})
    recently_added: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})
    recently_updated: list[NovelSourceCard] = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    recent_reviews: list[ReviewCard] = Field(..., json_schema_extra={"readOnly": True})
    recommended_novels: list[NovelCard] = Field(
        ..., json_schema_extra={"readOnly": True}
    )


NovelCardPage = page_schema(NovelCard)
NovelCardSearchNovelsExtrasPage = page_schema(NovelCard, extras=SearchNovelsExtras)

# Query parameters of the novels operations: declared as ``Query[...]`` on the
# routes, so Ninja validates them and publishes them (see schemas.query).
NovelSort = Literal[
    "title", "rating", "date_added", "popularity", "trending", "last_updated"
]
NovelStatusFilter = Literal[
    "Ongoing", "Completed", "Unknown", "On Hiatus", "Cancelled", ""
]


class LanguagesQuery(Schema):
    """The ``languages`` filter of the home and novel detail pages."""

    languages: Languages = Field(default_factory=list)


class SearchNovelsQuery(Schema):
    """The filters of ``novels/search/``, validated in field order.

    ``sort_by`` defaults to popularity (blank too). ``sort_order`` and ``adult``
    are None when absent or blank; the service derives them
    (``services.novels.resolve_search_params``).
    """

    query: TrimmedText = ""
    tag: list[CheckedText] = Field(default_factory=list)
    exclude_tag: list[CheckedText] = Field(default_factory=list)
    author: list[CheckedText] = Field(default_factory=list)
    genre: list[CheckedText] = Field(default_factory=list)
    status: NovelStatusFilter = ""
    languages: Languages = Field(default_factory=list)
    # Legacy single-language parameter, merged into ``languages``.
    language: Languages = Field(default_factory=list)
    min_rating: Annotated[Annotated[float, Field(ge=0, le=5)] | None, DRF_FLOAT] = None
    sort_by: Annotated[NovelSort, BLANK_IS_DEFAULT] = "popularity"
    sort_order: Annotated[Literal["asc", "desc"] | None, BLANK_IS_DEFAULT] = None
    adult: Annotated[Literal["hide", "show", "only"] | None, BLANK_IS_DEFAULT] = None


class AutocompleteQuery(Schema):
    """The parameters of ``novels/autocomplete/``."""

    type: Literal["tag", "genre", "author"]
    query: TrimmedText = ""
    limit: Annotated[Annotated[int, Field(ge=1, le=50)], DRF_INTEGER] = 10
