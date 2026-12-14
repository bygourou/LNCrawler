"""Shared pydantic schemas used across Ninja domains.

Components that more than one domain's operations reference (e.g. the
compact user shape, the ``me`` payload) live here so every domain shares
one component definition in the merged OpenAPI schema -- just as the DRF
serializers were shared. Domain-specific schemas stay in
``lncrawler_api.schemas.<domain>``.
"""

from ninja import Field, Schema

__all__ = ["UserCompact"]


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
