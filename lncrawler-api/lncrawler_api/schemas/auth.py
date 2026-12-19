"""Pydantic schemas for the auth endpoints (login, register, profile, ...).

Response schemas are plain typed ``Schema`` classes reproducing the
drf-spectacular components (``UserMe``, ``AuthTokenUser``, ...) exactly.
Request schemas are deliberately lenient at runtime -- every field
accepts ``Any`` (numbers coerced to strings like DRF's ``CharField``) --
because the DRF serializers collected *all* validator messages per
field (a 151-character username with a bad character reports the regex
message *and* the max-length one) and several fields are validated by
object-level hooks whose texts differ per input shape. The service in
``lncrawler_api.services.auth`` replays that pipeline and raises DRF
``ValidationError`` bodies verbatim; pydantic's own constraint errors
could not. The published OpenAPI shapes are restored by
``__get_pydantic_json_schema__`` hooks that inject the exact property
schemas spectacular emitted (the ``Friendship`` precedent), including
the nested ``SocialLinksRequest``/``PrivacySettingsRequest`` and enum
components, which exist only as injected definitions.

Every request schema carries ``__ninja_html_body__``: the parser in
``api_project.ninja_api`` uses it to accept form/multipart bodies (the
frontend uploads profile pictures that way) for these operations only,
rebuilding the dict DRF's HTML parsers produced.
"""

import copy
import enum
from datetime import datetime
from typing import Annotated, Any, ClassVar, cast

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from ninja import Field, Schema
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    GetJsonSchemaHandler,
)
from pydantic.json_schema import JsonSchemaValue

from lncrawler_api.schemas._drf_compat import DRF_INT_MAX
from lncrawler_api.schemas.query import StrippedText, TrimmedText

__all__ = [
    "AuthToken",
    "AuthTokenUser",
    "ChangePasswordRequest",
    "ForgotPasswordRequest",
    "LoginRequest",
    "PatchedUserMeRequest",
    "PrivacyLevelEnum",
    "PrivacySettings",
    "RegisterRequest",
    "ResetPasswordRequest",
    "ShowR18Enum",
    "SocialLinks",
    "UserExists",
    "UserExistsQuery",
    "UserMe",
    "UserMeRequest",
]

_USERNAME_DESCRIPTION = (
    "Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only."
)

_SOCIAL_LINK_KEYS = ("mal", "anilist", "novelupdates", "discord", "x", "website")
_PRIVACY_SECTIONS = (
    "library",
    "library_notes",
    "library_ratings",
    "reading_lists",
    "reviews",
    "comments",
    "stats",
    "reading_history",
    "friends",
)

_PRIVACY_LEVEL_ENUM_DEF: dict[str, Any] = {
    "enum": ["public", "friends", "private"],
    "type": "string",
    "description": "* `public` - public\n* `friends` - friends\n* `private` - private",
}
_SHOW_R18_ENUM_DEF: dict[str, Any] = {
    "enum": ["yes", "no", "blur"],
    "type": "string",
    "description": "* `yes` - Yes\n* `no` - No\n* `blur` - Blur",
}
_SOCIAL_LINKS_REQUEST_DEF: dict[str, Any] = {
    "type": "object",
    "description": "A user's social links: known handles only, each optional.",
    "properties": {
        key: {"type": "string", "nullable": True, "maxLength": 100}
        for key in _SOCIAL_LINK_KEYS
    },
}
_PRIVACY_SETTINGS_REQUEST_DEF: dict[str, Any] = {
    "type": "object",
    "description": "Per-section visibility choices; unset sections keep their default.",
    "properties": {
        section: {"$ref": "#/$defs/PrivacyLevelEnum"} for section in _PRIVACY_SECTIONS
    },
}


class PrivacyLevelEnum(str, enum.Enum):
    """* `public` - public
    * `friends` - friends
    * `private` - private
    """

    PUBLIC = "public"
    FRIENDS = "friends"
    PRIVATE = "private"


class ShowR18Enum(str, enum.Enum):
    """* `yes` - Yes
    * `no` - No
    * `blur` - Blur
    """

    YES = "yes"
    NO = "no"
    BLUR = "blur"


class _RawValueSchema(Schema):
    """Pass-through wrapper for a leniently-typed nested request object.

    The field validator stores the raw JSON value untouched (see
    ``_raw_wrapper``); the service unwraps and validates it with the
    DRF pipeline. The class exists so the nested component is a real
    pydantic definition the published schema can reference.
    """

    model_config = ConfigDict(extra="allow", revalidate_instances="never")

    raw_value: Any = Field(default=None, exclude=True)


def _raw_wrapper(stub_cls: type[_RawValueSchema]) -> Any:
    def wrap(value: Any) -> Any:
        if isinstance(value, stub_cls):
            return value
        return stub_cls.model_construct(raw_value=value)

    return wrap


def _show_r18_choice(value: Any) -> Any:
    """DRF ``ChoiceField`` for ``show_r18``, with its exact message."""
    if value is None:
        raise ValueError("This field may not be null.")
    if isinstance(value, str) and value == "":
        # Let "" through (the ``str`` union arm): JSON "" is rechecked
        # as an invalid choice in the service, while an HTML blank is
        # skipped there exactly as DRF's HTML ``get_value`` skipped it.
        return value
    text = str(value)
    if text in ("yes", "no", "blur"):
        return ShowR18Enum(text)
    raise ValueError(f'"{text}" is not a valid choice.')


class SocialLinksRequest(_RawValueSchema):
    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        handler(core_schema["schema"])
        return copy.deepcopy(_SOCIAL_LINKS_REQUEST_DEF)


class PrivacySettingsRequest(_RawValueSchema):
    # Declared fields exist only so the enum definition is registered
    # during schema generation; instances are built by ``model_construct``
    # in the wrapper and carry the raw value, never these fields.
    library: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    library_notes: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    library_ratings: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    reading_lists: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    reviews: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    comments: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    stats: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    reading_history: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    friends: PrivacyLevelEnum | None = Field(default_factory=lambda: None)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        generated = handler(core_schema["schema"])
        refs = _registered_refs(cls, generated)
        return cast(
            "dict[str, Any]",
            _rewrite_refs(copy.deepcopy(_PRIVACY_SETTINGS_REQUEST_DEF), refs),
        )


class SocialLinks(Schema):
    """A user's social links: known handles only, each optional."""

    mal: str | None = Field(default_factory=lambda: None, max_length=100)
    anilist: str | None = Field(default_factory=lambda: None, max_length=100)
    novelupdates: str | None = Field(default_factory=lambda: None, max_length=100)
    discord: str | None = Field(default_factory=lambda: None, max_length=100)
    x: str | None = Field(default_factory=lambda: None, max_length=100)
    website: str | None = Field(default_factory=lambda: None, max_length=100)


class PrivacySettings(Schema):
    """Per-section visibility choices; unset sections keep their default."""

    library: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    library_notes: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    library_ratings: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    reading_lists: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    reviews: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    comments: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    stats: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    reading_history: PrivacyLevelEnum | None = Field(default_factory=lambda: None)
    friends: PrivacyLevelEnum | None = Field(default_factory=lambda: None)

    # Spectacular emitted bare ``$ref`` properties although the runtime
    # type is Optional (absent sections are omitted from the payload,
    # never serialized as null). Keep the published shape identical.
    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for prop in properties.values():
                if isinstance(prop, dict) and "anyOf" in prop:
                    ref = next(
                        (
                            branch["$ref"]
                            for branch in prop["anyOf"]
                            if isinstance(branch, dict) and "$ref" in branch
                        ),
                        None,
                    )
                    if ref is not None:
                        prop.clear()
                        prop["$ref"] = ref
        return schema


def _coerce_char(value: Any) -> Any:
    """DRF ``CharField`` coercion: numbers to str, strings trimmed."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return value


# Runtime-lenient text field: the service collects DRF's validator
# messages (regex/max-length/unique/format) itself.
CharField = Annotated[Any, BeforeValidator(_coerce_char)]


def _unwrap_single_allof(prop: Any) -> Any:
    """Spectacular emitted a bare ``$ref`` for ``show_r18``; Ninja wraps
    refs of defaulted fields in a single-item ``allOf``."""
    if isinstance(prop, dict) and "allOf" in prop and len(prop["allOf"]) == 1:
        return prop["allOf"][0]
    return prop


def _inject(
    schema: JsonSchemaValue,
    properties: dict[str, Any],
    definitions: dict[str, Any] | None = None,
) -> JsonSchemaValue:
    props = schema.get("properties")
    if isinstance(props, dict):
        for name, prop in properties.items():
            if name in props:
                props[name] = copy.deepcopy(prop)
        if "show_r18" in props:
            prop = _unwrap_single_allof(props["show_r18"])
            if isinstance(prop, dict) and "anyOf" in prop:
                # The runtime annotation also admits the blank string
                # (HTML empty-skip handling); the published property
                # stays spectacular's bare enum ``$ref``.
                ref = next(
                    (
                        branch
                        for branch in prop["anyOf"]
                        if isinstance(branch, dict) and "$ref" in branch
                    ),
                    None,
                )
                if ref is not None:
                    prop = ref
            props["show_r18"] = prop
    if definitions:
        schema.setdefault("$defs", {}).update(copy.deepcopy(definitions))
    return schema


class LoginRequest(Schema):
    __ninja_html_body__: ClassVar[bool] = True

    username: CharField = Field(...)
    password: CharField = Field(...)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _inject(
            handler(core_schema),
            {
                "username": {"type": "string", "minLength": 1},
                "password": {
                    "type": "string",
                    "writeOnly": True,
                    "minLength": 1,
                },
            },
        )


class RegisterRequest(Schema):
    __ninja_html_body__: ClassVar[bool] = True

    username: CharField = Field(...)
    password: CharField = Field(...)
    password2: CharField = Field(...)
    email: CharField = Field(...)
    profile_pic: Any = Field(default_factory=lambda: None)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _inject(
            handler(core_schema),
            {
                "username": {
                    "type": "string",
                    "minLength": 1,
                    "description": _USERNAME_DESCRIPTION,
                    "pattern": r"^[\w.@+-]+$",
                    "maxLength": 150,
                },
                "password": {
                    "type": "string",
                    "writeOnly": True,
                    "minLength": 1,
                },
                "password2": {
                    "type": "string",
                    "writeOnly": True,
                    "minLength": 1,
                },
                "email": {
                    "type": "string",
                    "format": "email",
                    "minLength": 1,
                    "maxLength": 254,
                },
                "profile_pic": {
                    "type": "string",
                    "format": "binary",
                    "nullable": True,
                },
            },
        )


class ChangePasswordRequest(Schema):
    __ninja_html_body__: ClassVar[bool] = True

    old_password: CharField = Field(...)
    new_password: CharField = Field(...)
    new_password2: CharField = Field(...)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        write_only = {"type": "string", "writeOnly": True, "minLength": 1}
        return _inject(
            handler(core_schema),
            {
                "old_password": dict(write_only),
                "new_password": dict(write_only),
                "new_password2": dict(write_only),
            },
        )


class ForgotPasswordRequest(Schema):
    __ninja_html_body__: ClassVar[bool] = True

    email: CharField = Field(...)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _inject(
            handler(core_schema),
            {
                "email": {"type": "string", "format": "email", "minLength": 1},
            },
        )


class ResetPasswordRequest(Schema):
    __ninja_html_body__: ClassVar[bool] = True

    token: CharField = Field(...)
    new_password: CharField = Field(...)
    new_password2: CharField = Field(...)

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        write_only = {"type": "string", "writeOnly": True, "minLength": 1}
        return _inject(
            handler(core_schema),
            {
                "token": {"type": "string", "minLength": 1},
                "new_password": dict(write_only),
                "new_password2": dict(write_only),
            },
        )


_PROFILE_REQUEST_PROPERTIES: dict[str, Any] = {
    "username": {
        "type": "string",
        "minLength": 1,
        "description": _USERNAME_DESCRIPTION,
        "pattern": r"^[\w.@+-]+$",
        "maxLength": 150,
    },
    "email": {"type": "string", "format": "email", "minLength": 1, "maxLength": 254},
    "profile_pic": {"type": "string", "format": "binary", "nullable": True},
    "banner": {"type": "string", "format": "binary", "nullable": True},
    "bio": {"type": "string"},
    "preferred_ui_language": {"type": "string", "maxLength": 10},
    "preferred_languages": {
        "type": "array",
        "items": {"type": "string", "minLength": 1},
        "nullable": True,
    },
    "language_filter_enabled": {"type": "boolean"},
    "discoverable": {"type": "boolean"},
}


class UserMeRequest(Schema):
    """
    Serializes a user through one of three profiles.

    ``me`` is the owner's editable payload (default); ``compact`` is the tiny
    identity other payloads nest; ``public`` is the public profile header,
    whose section payloads (stats, genres, recent reads) are only included when
    the owner's privacy settings allow the requesting viewer.
    """

    __ninja_html_body__: ClassVar[bool] = True

    username: CharField = Field(...)
    email: CharField = Field(...)
    profile_pic: Any = Field(default_factory=lambda: None)
    banner: Any = Field(default_factory=lambda: None)
    bio: CharField = Field(default_factory=lambda: None)
    social_links: Annotated[
        SocialLinksRequest | None, BeforeValidator(_raw_wrapper(SocialLinksRequest))
    ] = Field(default_factory=lambda: None)
    privacy_settings: Annotated[
        PrivacySettingsRequest | None,
        BeforeValidator(_raw_wrapper(PrivacySettingsRequest)),
    ] = Field(default_factory=lambda: None)
    preferred_ui_language: CharField = Field(default_factory=lambda: None)
    preferred_languages: Any = Field(default_factory=lambda: None)
    language_filter_enabled: Any = Field(default_factory=lambda: None)
    discoverable: Any = Field(default_factory=lambda: None)
    show_r18: Annotated[ShowR18Enum | str, BeforeValidator(_show_r18_choice)] = Field(
        # Absent stays absent (``model_fields_set``). The ``str`` arm
        # only ever carries "" through to the service (see
        # ``_show_r18_choice``); the published property is restored to
        # a plain ``$ref`` by ``_inject``.
        default_factory=lambda: cast(ShowR18Enum, None)
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _inject(
            handler(core_schema),
            _PROFILE_REQUEST_PROPERTIES,
        )


class PatchedUserMeRequest(Schema):
    """
    Serializes a user through one of three profiles.

    ``me`` is the owner's editable payload (default); ``compact`` is the tiny
    identity other payloads nest; ``public`` is the public profile header,
    whose section payloads (stats, genres, recent reads) are only included when
    the owner's privacy settings allow the requesting viewer.
    """

    __ninja_html_body__: ClassVar[bool] = True

    username: CharField = Field(default_factory=lambda: None)
    email: CharField = Field(default_factory=lambda: None)
    profile_pic: Any = Field(default_factory=lambda: None)
    banner: Any = Field(default_factory=lambda: None)
    bio: CharField = Field(default_factory=lambda: None)
    social_links: Annotated[
        SocialLinksRequest | None, BeforeValidator(_raw_wrapper(SocialLinksRequest))
    ] = Field(default_factory=lambda: None)
    privacy_settings: Annotated[
        PrivacySettingsRequest | None,
        BeforeValidator(_raw_wrapper(PrivacySettingsRequest)),
    ] = Field(default_factory=lambda: None)
    preferred_ui_language: CharField = Field(default_factory=lambda: None)
    preferred_languages: Any = Field(default_factory=lambda: None)
    language_filter_enabled: Any = Field(default_factory=lambda: None)
    discoverable: Any = Field(default_factory=lambda: None)
    show_r18: Annotated[ShowR18Enum | str, BeforeValidator(_show_r18_choice)] = Field(
        # Absent stays absent (``model_fields_set``). The ``str`` arm
        # only ever carries "" through to the service (see
        # ``_show_r18_choice``); the published property is restored to
        # a plain ``$ref`` by ``_inject``.
        default_factory=lambda: cast(ShowR18Enum, None)
    )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return _inject(
            handler(core_schema),
            _PROFILE_REQUEST_PROPERTIES,
        )


# The pinned-novels payload is serialized by the still-DRF
# ``NovelSerializer``; its component (and the components it references)
# only exist on the spectacular side of the merge. Injecting their
# published definitions verbatim lets the ``$ref`` resolve during
# Ninja's generation and dedupes against spectacular's identical
# components at merge time.
_SPECTACULAR_NOVEL_CARD_DEFS: dict[str, Any] = {
    "ChapterCard": {
        "type": "object",
        "description": "Serializes chapter information.\n"
        "\n"
        "``card`` is the lightweight chapter row (default); ``content`` "
        "adds the\n"
        "chapter body, navigation and the comment summary of the chapter.",
        "properties": {
            "id": {"type": "integer", "readOnly": True},
            "chapter_id": {
                "type": "integer",
                "maximum": DRF_INT_MAX,
                "minimum": -2147483648,
            },
            "number": {
                "oneOf": [{"type": "integer"}, {"type": "number", "format": "double"}],
                "description": "The number readers see: the parsed/site "
                "number, else the position.",
                "readOnly": True,
            },
            "title": {"type": "string", "maxLength": 500},
            "display_title": {"type": "string", "readOnly": True},
            "url": {"type": "string", "format": "uri", "maxLength": 500},
            "volume": {"type": "integer", "readOnly": True},
            "volume_title": {"type": "string", "nullable": True, "maxLength": 500},
            "has_content": {"type": "boolean"},
        },
        "required": [
            "chapter_id",
            "display_title",
            "id",
            "number",
            "title",
            "url",
            "volume",
        ],
    },
    "NovelCard": {
        "type": "object",
        "description": "Serializes a novel through one of three profiles.\n"
        "\n"
        "``card`` is the lightweight card (default), ``detail`` adds the "
        "nested\n"
        "sources / viewer rating / similar novels / reading lists, and "
        "``library``\n"
        "is the bookmark row a library item shows: the bookmark's folder, "
        "note and\n"
        "rating plus the progress the viewer may see. Only the fields a "
        "profile\n"
        "emits are built, so detail-only work never runs for card rows.",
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
                "description": "Returns a list of languages for the "
                "sources of the novel.",
                "readOnly": True,
            },
            "is_adult": {"type": "boolean", "readOnly": True},
            "is_bookmarked": {"type": "boolean", "nullable": True, "readOnly": True},
            "comment_count": {"type": "integer", "maximum": DRF_INT_MAX, "minimum": 0},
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
            "slug",
            "suggested_source",
            "total_views",
            "weekly_views",
        ],
    },
    "NovelSourceCard": {
        "type": "object",
        "description": "Serializes a novel source through one of four profiles.\n"
        "\n"
        "``card`` is the trimmed payload novel cards read (default), "
        "which lets\n"
        "``sources_queryset('card')`` skip the matching prefetches "
        "and\n"
        "annotations; ``library`` is the few columns a library item "
        "shows (and the\n"
        "source page's preview of it); ``summary`` is the lighter "
        "per-source payload\n"
        'the source page\'s "other sources" list and the novel '
        "detail's nested sources\n"
        "read; ``detail`` is everything the current source's page "
        "needs.",
        "properties": {
            "id": {"type": "integer", "readOnly": True},
            "title": {"type": "string", "maxLength": 500},
            "source_slug": {"type": "string", "readOnly": True},
            "novel_slug": {"type": "string", "readOnly": True},
            "novel_id": {"type": "string", "readOnly": True},
            "cover_min_url": {"type": "string", "nullable": True, "readOnly": True},
            "authors": {"type": "array", "items": {"type": "string"}, "readOnly": True},
            "tags": {"type": "array", "items": {"type": "string"}, "readOnly": True},
            "chapters_count": {"type": "integer", "maximum": DRF_INT_MAX, "minimum": 0},
            "available_chapters_count": {
                "type": "integer",
                "maximum": DRF_INT_MAX,
                "minimum": 0,
            },
            "last_chapter_update": {
                "type": "string",
                "format": "date-time",
                "nullable": True,
            },
            "latest_available_chapter": {
                "allOf": [{"$ref": "#/$defs/ChapterCard"}],
                "readOnly": True,
                "nullable": True,
            },
            "is_adult": {"type": "boolean", "readOnly": True},
            "edition": {"type": "string", "nullable": True, "readOnly": True},
        },
        "required": [
            "authors",
            "cover_min_url",
            "edition",
            "id",
            "is_adult",
            "latest_available_chapter",
            "novel_id",
            "novel_slug",
            "source_slug",
            "tags",
            "title",
        ],
    },
    "ReadingHistoryDetail": {
        "type": "object",
        "description": "Serializes the ReadingHistory model: where the user is "
        "in a novel.\n"
        "\n"
        "``card`` is the pointer (default): the current chapter "
        "and the position in it. ``library`` is the progress\n"
        "a library item shows (source name and slug, unread "
        "count, latest chapter, and what Continue opens);\n"
        "``detail`` adds the novel and source slugs.",
        "properties": {
            "id": {"type": "string", "format": "uuid", "readOnly": True},
            "novel_slug": {"type": "string", "readOnly": True},
            "source_slug": {"type": "string", "readOnly": True},
            "source_name": {"type": "string", "readOnly": True},
            "current_chapter": {
                "allOf": [{"$ref": "#/$defs/ChapterCard"}],
                "readOnly": True,
            },
            "position": {"type": "number", "format": "double", "readOnly": True},
            "last_read_at": {"type": "string", "format": "date-time", "readOnly": True},
            "resume": {
                "allOf": [{"$ref": "#/$defs/ReadingResume"}],
                "readOnly": True,
                "nullable": True,
            },
            "unread_chapters": {
                "type": "integer",
                "nullable": True,
                "description": "How many available "
                "(has_content) "
                "chapters follow the "
                "current one.\n"
                "\n"
                "Counting ``latest - "
                "current`` ids would "
                "include gaps left by "
                "failed\n"
                "downloads, so the "
                "unread badge must "
                "count only chapters "
                "with content.\n"
                "Prefetched histories "
                "carry "
                "``annotated_unread_chapters`` "
                "(one query for\n"
                "the whole page); the "
                "annotation vs a "
                "per-row COUNT is "
                "detected via\n"
                "``__dict__`` like the "
                "other "
                "queryset-annotated "
                "fields.",
                "readOnly": True,
            },
            "source_latest_chapter": {
                "allOf": [{"$ref": "#/$defs/ChapterCard"}],
                "readOnly": True,
                "nullable": True,
            },
        },
        "required": [
            "current_chapter",
            "id",
            "last_read_at",
            "novel_slug",
            "position",
            "resume",
            "source_latest_chapter",
            "source_name",
            "source_slug",
            "unread_chapters",
        ],
    },
    "ReadingResume": {
        "type": "object",
        "description": "What Continue opens: the chapter card and how far through it "
        "(0..1).",
        "properties": {
            "chapter": {"allOf": [{"$ref": "#/$defs/ChapterCard"}], "readOnly": True},
            "progress": {"type": "number", "format": "double", "readOnly": True},
        },
        "required": ["chapter", "progress"],
    },
}


class _NovelCardStub(BaseModel):
    """Pass-through novel-card container (see ``_SPECTACULAR_NOVEL_CARD_DEFS``).

    Plain ``BaseModel``, not Ninja ``Schema``: Ninja's wrap validator
    routes validation through its DjangoGetter, which drops undeclared
    keys -- these stubs exist to carry the DRF-built payloads through
    unchanged, extras included.
    """

    model_config = ConfigDict(extra="allow")


def _first_ref(node: Any) -> str | None:
    if isinstance(node, dict):
        if "$ref" in node:
            return str(node["$ref"])
        for value in node.values():
            found = _first_ref(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _first_ref(value)
            if found:
                return found
    return None


def _registered_refs(cls: type[BaseModel], generated: dict[str, Any]) -> dict[str, str]:
    """Map stub class names to the refs pydantic registered for them.

    The generated schema for the stub's declared fields carries the
    real (long, mode-suffixed) ``$ref`` strings; the published
    definitions use short ``#/$defs/<Name>`` refs, which are rewritten
    to the registered strings so ref resolution finds them.
    """
    from typing import get_args

    refs: dict[str, str] = {}
    properties = generated.get("properties") or {}

    def classes_of(annotation: Any) -> list[type[Any]]:
        found = [arg for arg in get_args(annotation) if isinstance(arg, type)]
        if isinstance(annotation, type):
            found.append(annotation)
        return found

    for field_name, field in cls.model_fields.items():
        for stub in classes_of(field.annotation):
            ref = _first_ref(properties.get(field_name))
            if ref:
                refs[stub.__name__] = ref
    return refs


def _rewrite_refs(node: Any, refs: dict[str, str]) -> Any:
    if isinstance(node, dict):
        return {key: _rewrite_refs(value, refs) for key, value in node.items()}
    if isinstance(node, list):
        return [_rewrite_refs(value, refs) for value in node]
    if isinstance(node, str):
        for name, ref in refs.items():
            node = node.replace(f"#/$defs/{name}", ref)
    return node


def _spectacular_def(name: str) -> Any:
    def hook(
        cls: Any, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        # Traverse the inner schema first so the nested definitions
        # are registered for ref resolution (traversing the model
        # schema itself would just return its own ``$ref``), rewrite
        # the published definition's refs to the registered strings,
        # then publish the exact spectacular definition.
        generated = handler(core_schema["schema"])
        refs = _registered_refs(cls, generated)
        return cast(
            "dict[str, Any]",
            _rewrite_refs(copy.deepcopy(_SPECTACULAR_NOVEL_CARD_DEFS[name]), refs),
        )

    return classmethod(hook)


class ChapterCard(_NovelCardStub):
    __get_pydantic_json_schema__ = _spectacular_def("ChapterCard")


class NovelSourceCard(_NovelCardStub):
    # Every card-profile field in DRF order: pydantic emits declared
    # fields first, so declaring only the nested ones put
    # ``latest_available_chapter`` ahead of ``title`` in the JSON.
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
    chapter: ChapterCard | None
    progress: Any

    __get_pydantic_json_schema__ = _spectacular_def("ReadingResume")


class ReadingHistoryDetail(_NovelCardStub):
    # Every detail-profile field, in DRF order (see NovelSourceCard).
    id: Any
    novel_slug: Any
    source_slug: Any
    source_name: Any
    current_chapter: ChapterCard | None
    position: Any
    last_read_at: Any
    resume: ReadingResume | None
    unread_chapters: Any
    source_latest_chapter: ChapterCard | None

    __get_pydantic_json_schema__ = _spectacular_def("ReadingHistoryDetail")


class NovelCard(_NovelCardStub):
    # Every card-profile field, in DRF order (see NovelSourceCard).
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


class UserMe(Schema):
    """
    Serializes a user through one of three profiles.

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
    email: str = Field(..., max_length=254, json_schema_extra={"format": "email"})
    profile_pic: str | None = Field(
        default_factory=lambda: None, json_schema_extra={"format": "uri"}
    )
    banner: str | None = Field(
        default_factory=lambda: None, json_schema_extra={"format": "uri"}
    )
    bio: str = Field(default_factory=str)
    social_links: SocialLinks | None = Field(default_factory=lambda: None)
    privacy_settings: PrivacySettings | None = Field(default_factory=lambda: None)
    date_joined: datetime = Field(..., json_schema_extra={"readOnly": True})
    # Required in the published schema although never-logged-in users
    # serialize null here (spectacular froze it non-nullable); the
    # runtime type stays Optional.
    last_login: datetime | None = Field(..., json_schema_extra={"readOnly": True})
    chapters_read_count: int = Field(..., json_schema_extra={"readOnly": True})
    chapters_not_read_yet_count: int = Field(..., json_schema_extra={"readOnly": True})
    preferred_ui_language: str = Field(default_factory=str, max_length=10)
    preferred_languages: list[str] | None = Field(default_factory=lambda: None)
    language_filter_enabled: bool = Field(default_factory=lambda: True)
    discoverable: bool = Field(default_factory=lambda: True)
    show_r18: ShowR18Enum = Field(default_factory=lambda: ShowR18Enum.BLUR)
    # NovelCard payloads supplied by the still-DRF ``NovelSerializer``
    # in the router (pass-through stubs above carry them unchanged).
    pinned_novels: list[NovelCard] = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            last_login = properties.get("last_login")
            if isinstance(last_login, dict) and "anyOf" in last_login:
                branch = next(
                    (
                        b
                        for b in last_login["anyOf"]
                        if isinstance(b, dict) and b.get("type") == "string"
                    ),
                    None,
                )
                if branch is not None:
                    properties["last_login"] = {**branch, "readOnly": True}
            if "show_r18" in properties:
                properties["show_r18"] = _unwrap_single_allof(properties["show_r18"])
        return schema


class AuthToken(Schema):
    token: str = Field(..., json_schema_extra={"readOnly": True})


class AuthTokenUser(Schema):
    token: str = Field(..., json_schema_extra={"readOnly": True})
    user: UserMe = Field(..., json_schema_extra={"readOnly": True})

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: Any, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            user = properties.get("user")
            if isinstance(user, dict) and "$ref" in user:
                ref = user.pop("$ref")
                properties["user"] = {"allOf": [{"$ref": ref}], **user}
        return schema


class UserExists(Schema):
    username_exists: bool = Field(..., json_schema_extra={"readOnly": True})
    email_exists: bool = Field(..., json_schema_extra={"readOnly": True})


def _valid_email_or_blank(value: str) -> str:
    if value:
        try:
            validate_email(value)
        except DjangoValidationError:
            raise ValueError("Enter a valid email address.") from None
    return value


class UserExistsQuery(Schema):
    """The ``username`` and ``email`` query parameters of ``auth/user-exists/``.

    Trimmed; both may be blank (they then match nothing). A non-blank email must validate.
    Repeated parameters: the last value wins.
    """

    username: TrimmedText = ""
    email: Annotated[StrippedText, AfterValidator(_valid_email_or_blank)] = Field(
        "", json_schema_extra={"format": "email"}
    )
