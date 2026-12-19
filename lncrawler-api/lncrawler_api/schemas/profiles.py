"""Pydantic schemas for the public-profiles endpoints (Django Ninja).

Plain ``Schema`` classes reproducing the drf-spectacular components
``UserPublic`` (the public profile the former ``UserSerializer`` built), its nested
``SocialLinks`` (reused from ``schemas.auth``), ``CurrentlyReading``,
``RecentRead`` and ``TopGenre``, ``ProfileCommentProfile`` and its page,
``ProfilePinnedNovel`` and the public-mirror library page
``NovelLibraryLibraryExtrasPage`` exactly (names, required sets,
nullability, ``readOnly``), so the generated frontend client is unchanged.

Two published shapes freeze runtime nulls spectacular never modelled:
``currently_reading``/``top_genres``/``recent_reads`` are published
non-nullable although privacy gating serializes them as null, and the
public library page's ``recommendations`` is published required although
the public mirror omits the key (the owner's list always sends it). Both
are restored by ``__get_pydantic_json_schema__`` hooks; the fields stay
nullable/defaulted at runtime, and the library operation's
``exclude_unset`` omits ``recommendations`` when it was never passed.
"""

from datetime import datetime
from typing import Any, cast
from uuid import UUID

from ninja import Field, Schema
from pydantic import GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.pagination import Page, page_schema
from lncrawler_api.schemas.auth import NovelCard, SocialLinks
from lncrawler_api.schemas.core import (
    UserCompact,
    _force_required,
    _strip_null,
    _wrap_ref_in_allof,
)
from lncrawler_api.schemas.library import NovelLibrary
from lncrawler_api.schemas.library_folders import LibraryFolder

__all__ = [
    "CurrentlyReading",
    "NovelLibraryLibraryExtrasPage",
    "ProfileCommentProfile",
    "ProfileCommentProfilePage",
    "ProfilePinnedNovel",
    "RecentRead",
    "TopGenre",
    "UserPublic",
]

_USERNAME_DESCRIPTION = (
    "Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only."
)


class TopGenre(Schema):
    """One entry of a public profile's top genres."""

    name: str
    count: int


class CurrentlyReading(Schema):
    """What a public profile's owner is currently reading."""

    novel: NovelCard = Field(..., json_schema_extra={"readOnly": True})
    last_read_at: datetime
    current_chapter: int | None = Field(...)
    position: float = Field(..., json_schema_extra={"format": "double"})
    source_slug: str | None

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "novel")


class RecentRead(Schema):
    """One entry of a public profile's recent reads."""

    novel: NovelCard = Field(..., json_schema_extra={"readOnly": True})
    last_read_at: datetime
    current_chapter: int | None = Field(...)
    position: float = Field(..., json_schema_extra={"format": "double"})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _wrap_ref_in_allof(handler(core_schema), "novel")


class UserPublic(Schema):
    """Serializes a user through one of three profiles.

    ``me`` is the owner's editable payload (default); ``compact`` is the tiny
    identity other payloads nest; ``public`` is the public profile header,
    whose section payloads (stats, genres, recent reads) are only included when
    the owner's privacy settings allow the requesting viewer.
    """

    id: int = Field(..., json_schema_extra={"readOnly": True})
    username: str = Field(
        ...,
        description=_USERNAME_DESCRIPTION,
        pattern=r"^[\w.@+-]+$",
        max_length=150,
    )
    profile_pic: str | None = Field(
        default_factory=lambda: None, json_schema_extra={"format": "uri"}
    )
    banner: str | None = Field(
        default_factory=lambda: None, json_schema_extra={"format": "uri"}
    )
    bio: str = Field(default_factory=str)
    date_joined: datetime = Field(..., json_schema_extra={"readOnly": True})
    social_links: SocialLinks | None = Field(default_factory=lambda: None)
    friendship_status: str = Field(..., json_schema_extra={"readOnly": True})
    friendship_id: str | None = Field(
        ...,
        description=(
            "The pending incoming friendship's id, so the addressee can accept\n"
            "or decline it directly without hunting through the requests list."
        ),
        json_schema_extra={"readOnly": True},
    )
    friend_count: int | None = Field(..., json_schema_extra={"readOnly": True})
    visibility: dict[str, str] = Field(..., json_schema_extra={"readOnly": True})
    pinned_novels: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})
    stats: dict[str, int] | None = Field(..., json_schema_extra={"readOnly": True})
    currently_reading: CurrentlyReading | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    top_genres: list[TopGenre] | None = Field(..., json_schema_extra={"readOnly": True})
    recent_reads: list[RecentRead] | None = Field(
        ..., json_schema_extra={"readOnly": True}
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _strip_null(
            handler(core_schema),
            ["currently_reading", "top_genres", "recent_reads"],
        )


class ProfileCommentProfile(Schema):
    """A profile-tab comment, for use through ``paginate_items``.

    The view resolves each page's reply trees and the viewer's votes in bulk
    and attaches them to the comment objects (``_profile_replies`` /
    ``_profile_user_vote``) before the paginator hands them over, so the
    nested serialization stays query-free without a payload context.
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
    replies: list[ProfileCommentProfile] = Field(
        ..., json_schema_extra={"readOnly": True}
    )
    user_vote: str | None = Field(..., json_schema_extra={"readOnly": True})
    target_type: str | None = Field(..., json_schema_extra={"readOnly": True})
    target_title: str | None = Field(..., json_schema_extra={"readOnly": True})
    target_slug: str | None = Field(..., json_schema_extra={"readOnly": True})
    target_novel_slug: str | None = Field(..., json_schema_extra={"readOnly": True})
    target_source_slug: str | None = Field(..., json_schema_extra={"readOnly": True})
    target_chapter_number: int | None = Field(..., json_schema_extra={"readOnly": True})


ProfileCommentProfile.model_rebuild()

ProfileCommentProfilePage = page_schema(ProfileCommentProfile)


class ProfilePinnedNovel(Schema):
    """One novel pinned on a public profile, as returned by the pin endpoint."""

    id: UUID = Field(..., json_schema_extra={"readOnly": True})
    novel: UUID = Field(..., json_schema_extra={"readOnly": True})
    position: int = Field(..., json_schema_extra={"readOnly": True})
    created_at: datetime = Field(..., json_schema_extra={"readOnly": True})


class _PublicLibraryExtras(Schema):
    """The public mirror's extras: like the owner's, minus the guarantee
    that ``recommendations`` is sent (see the page class below)."""

    folders: list[LibraryFolder] = Field(..., json_schema_extra={"readOnly": True})
    sort: str = Field(..., json_schema_extra={"readOnly": True})
    recommendations: list[NovelCard] = Field(
        default_factory=list, json_schema_extra={"readOnly": True}
    )


def _force_recommendations_required(
    cls: Any, core_schema: Any, handler: GetJsonSchemaHandler
) -> JsonSchemaValue:
    return _force_required(handler(core_schema), ["recommendations"])


# The public library mirror's envelope: identical published shape to the
# owner's library page (same component name, hence the explicit ``name``),
# but ``recommendations`` is runtime-optional -- the mirror never sends
# it, and the operation's ``exclude_unset`` omits the key. The hook keeps
# the published component required, exactly as spectacular froze it. The
# docstring is the envelope base's, which spectacular published.
_PublicLibraryPage = page_schema(
    NovelLibrary,
    extras=_PublicLibraryExtras,
    name="NovelLibraryLibraryExtrasPage",
)
NovelLibraryLibraryExtrasPage = cast(
    "type[Page[Any]]",
    type(
        "NovelLibraryLibraryExtrasPage",
        (_PublicLibraryPage,),
        {
            "__module__": __name__,
            "__doc__": Page.__doc__,
            "__get_pydantic_json_schema__": classmethod(
                _force_recommendations_required
            ),
        },
    ),
)
