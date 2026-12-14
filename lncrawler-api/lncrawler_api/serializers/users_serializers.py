import json
import math
from collections.abc import Iterable
from typing import Any, ClassVar, cast
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db.models import (
    Count,
    F,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Sum,
)
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from auth_app.models import PRIVACY_CHOICES, PRIVACY_SECTIONS, CustomUser
from lncrawler_api.languages import (
    is_supported_language,
    normalize_language,
    parse_languages,
)
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.novels_models import Novel, Tag
from lncrawler_api.models.sources_models import NovelFromSource
from lncrawler_api.models.users_models import (
    Friendship,
    LibraryFolder,
    NovelBookmark,
    ProfilePinnedNovel,
    ReaderSettingsSlot,
    ReadingHistory,
)
from lncrawler_api.privacy import are_friends, can_view
from lncrawler_api.serializers.fields import LanguagesField
from lncrawler_api.serializers.mixins import ProfileFieldsMixin
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.utils.media_utils import absolute_media_url
from lncrawler_api.utils.query_helpers import exclude_adult, novel_queryset
from lncrawler_api.utils.social_links import SOCIAL_LINK_KEYS

User = get_user_model()

RECENT_READS_LIMIT = 6


def _available_chapters_of(novel_ids: QuerySet[Any, Any] | Iterable[Any]) -> int:
    """Chapters with content over every source of ``novel_ids``: the sum of the stored per-source counts."""
    total = NovelFromSource.objects.filter(novel__in=novel_ids).aggregate(
        total=Sum("available_chapters_count")
    )["total"]
    return int(total or 0)


class SocialLinksSerializer(serializers.Serializer[Any]):
    """A user's social links: known handles only, each optional."""

    mal = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )
    anilist = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )
    novelupdates = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )
    discord = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )
    x = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )
    website = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, max_length=100
    )

    def to_internal_value(self, data: Any) -> Any:
        if isinstance(data, dict):
            for key in data:
                if key not in self.fields:
                    raise serializers.ValidationError(f"Unknown social link '{key}'.")
        return super().to_internal_value(data)

    def to_representation(self, instance: Any) -> dict[str, Any]:
        # Unset links are absent from the stored dict, not null: keep the
        # payload to the links that are actually set.
        return {
            key: value
            for key, value in super().to_representation(instance).items()
            if value is not None
        }


class PrivacySettingsSerializer(serializers.Serializer[Any]):
    """Per-section visibility choices; unset sections keep their default."""

    library = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    library_notes = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    library_ratings = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    reading_lists = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    reviews = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    comments = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    stats = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    reading_history = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)
    friends = serializers.ChoiceField(choices=PRIVACY_CHOICES, required=False)

    def to_internal_value(self, data: Any) -> Any:
        if isinstance(data, dict):
            for key in data:
                if key not in self.fields:
                    raise serializers.ValidationError(
                        f"Unknown privacy section '{key}'."
                    )
        return super().to_internal_value(data)


class TopGenreSerializer(serializers.Serializer[Any]):
    """One entry of a public profile's top genres."""

    name = serializers.CharField()
    count = serializers.IntegerField()


class CurrentlyReadingSerializer(serializers.Serializer[Any]):
    """What a public profile's owner is currently reading."""

    novel = NovelSerializer(read_only=True)
    last_read_at = serializers.DateTimeField()
    current_chapter = serializers.IntegerField(allow_null=True)
    position = serializers.FloatField()
    source_slug = serializers.CharField(allow_null=True)


class RecentReadSerializer(serializers.Serializer[Any]):
    """One entry of a public profile's recent reads."""

    novel = NovelSerializer(read_only=True)
    last_read_at = serializers.DateTimeField()
    current_chapter = serializers.IntegerField(allow_null=True)
    position = serializers.FloatField()


class UserSerializer(ProfileFieldsMixin, serializers.ModelSerializer[CustomUser]):
    """
    Serializes a user through one of three profiles.

    ``me`` is the owner's editable payload (default); ``compact`` is the tiny
    identity other payloads nest; ``public`` is the public profile header,
    whose section payloads (stats, genres, recent reads) are only included when
    the owner's privacy settings allow the requesting viewer.
    """

    _chapters_read_count: int

    profile_pic = serializers.ImageField(required=False, allow_null=True)
    banner = serializers.ImageField(required=False, allow_null=True)
    social_links = SocialLinksSerializer(required=False, allow_null=True)
    privacy_settings = PrivacySettingsSerializer(required=False, allow_null=True)
    preferred_languages = serializers.ListField(
        child=serializers.CharField(), required=False, allow_null=True
    )
    date_joined = serializers.DateTimeField(read_only=True)
    last_login = serializers.DateTimeField(read_only=True)
    chapters_read_count = serializers.SerializerMethodField()
    chapters_not_read_yet_count = serializers.SerializerMethodField()
    pinned_novels = serializers.SerializerMethodField()
    friendship_status = serializers.SerializerMethodField()
    friendship_id = serializers.SerializerMethodField()
    friend_count = serializers.SerializerMethodField()
    visibility = serializers.SerializerMethodField()
    stats = serializers.SerializerMethodField()
    currently_reading = serializers.SerializerMethodField()
    top_genres = serializers.SerializerMethodField()
    recent_reads = serializers.SerializerMethodField()

    default_profile = "me"
    field_profiles: ClassVar[dict[str, list[str]]] = {
        "me": [
            "id",
            "username",
            "email",
            "profile_pic",
            "banner",
            "bio",
            "social_links",
            "privacy_settings",
            "date_joined",
            "last_login",
            "chapters_read_count",
            "chapters_not_read_yet_count",
            "preferred_ui_language",
            "preferred_languages",
            "language_filter_enabled",
            "discoverable",
            "show_r18",
            "pinned_novels",
        ],
        "compact": ["id", "username", "profile_pic"],
        "public": [
            "id",
            "username",
            "profile_pic",
            "banner",
            "bio",
            "date_joined",
            "social_links",
            "friendship_status",
            "friendship_id",
            "friend_count",
            "visibility",
            "pinned_novels",
            "stats",
            "currently_reading",
            "top_genres",
            "recent_reads",
        ],
    }

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = User
        read_only_fields = (
            "id",
            "date_joined",
            "last_login",
            "chapters_read_count",
            "chapters_not_read_yet_count",
        )

    def validate_social_links(self, value: Any) -> dict[str, str]:
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("Provide an object of social links.")
        cleaned: dict[str, str] = {}
        for key, handle in value.items():
            if key not in SOCIAL_LINK_KEYS:
                raise serializers.ValidationError(f"Unknown social link '{key}'.")
            if handle in (None, ""):
                continue
            if not isinstance(handle, str) or len(handle) > 100:
                raise serializers.ValidationError(f"Invalid value for '{key}'.")
            cleaned[key] = handle
        return cleaned

    def validate_privacy_settings(self, value: Any) -> dict[str, str]:
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("Provide an object of privacy settings.")
        cleaned: dict[str, str] = {}
        for section, visibility in value.items():
            if section not in PRIVACY_SECTIONS:
                raise serializers.ValidationError(
                    f"Unknown privacy section '{section}'."
                )
            if visibility not in PRIVACY_CHOICES:
                raise serializers.ValidationError(
                    f"Visibility for '{section}' must be one of {PRIVACY_CHOICES}."
                )
            cleaned[section] = visibility
        return cleaned

    def validate_show_r18(self, value: str) -> str:
        if value not in ("yes", "no", "blur"):
            raise serializers.ValidationError("Must be one of 'yes', 'no', 'blur'.")
        return value

    def validate_preferred_ui_language(self, value: str | None) -> str:
        if value in (None, ""):
            return ""
        code = normalize_language(value)
        if not is_supported_language(code):
            raise serializers.ValidationError("Unsupported language code.")
        return code

    def validate_preferred_languages(self, value: Any) -> list[str]:
        if value in (None, ""):
            return []
        if not isinstance(value, (list, tuple, str)):
            raise serializers.ValidationError(
                "Provide a language code or a list of language codes."
            )
        codes = parse_languages(value)
        # An empty list clears the preference; a non-empty input that yields no
        # supported codes is rejected.
        if not codes and value:
            raise serializers.ValidationError(
                "Provide at least one supported language code."
            )
        return codes

    @extend_schema_field(NovelSerializer(many=True))
    def get_pinned_novels(self, obj: CustomUser) -> list[dict[str, Any]]:
        pinned = ProfilePinnedNovel.objects.filter(user=obj)
        pinned = exclude_adult(pinned, self._viewer(), "novel__")
        pinned = pinned.prefetch_related(
            Prefetch(
                "novel",
                queryset=novel_queryset(user=self._viewer()),
            )
        ).order_by("position", "created_at")
        return cast(
            "list[dict[str, Any]]",
            NovelSerializer(
                [pin.novel for pin in pinned], many=True, context=self.context
            ).data,
        )

    def get_chapters_read_count(self, obj: CustomUser) -> int:
        # Check if we've already calculated this
        if hasattr(self, "_chapters_read_count"):
            return self._chapters_read_count

        histories = ReadingHistory.objects.filter(
            user=obj,
            novel__in=NovelBookmark.objects.filter(user=obj).values("novel"),
            current_chapter__isnull=False,
        ).select_related("source", "current_chapter")

        total = 0
        for history in histories:
            current = history.current_chapter
            if current is None:  # excluded by the query filter above; defensive
                continue
            total += Chapter.objects.filter(
                novel_from_source=history.source,
                has_content=True,
                chapter_id__lte=current.chapter_id,
            ).count()

        self._chapters_read_count = total
        return self._chapters_read_count

    def get_chapters_not_read_yet_count(self, obj: CustomUser) -> int:
        bookmarked_novels = NovelBookmark.objects.filter(user=obj).values("novel")
        total_chapters = _available_chapters_of(bookmarked_novels)

        # Subtract the chapters already read
        chapters_read = self.get_chapters_read_count(obj)
        return max(0, total_chapters - chapters_read)

    def _viewer(self) -> Any:
        return getattr(self.context.get("request"), "user", None)

    def get_friendship_status(self, obj: CustomUser) -> str:
        viewer = self._viewer()
        if (
            viewer is not None
            and getattr(viewer, "is_authenticated", False)
            and viewer.id == obj.id
        ):
            return "self"
        if are_friends(viewer, obj):
            return "friends"
        if viewer is None or not getattr(viewer, "is_authenticated", False):
            return "none"
        if Friendship.objects.filter(
            requester=viewer, addressee=obj, status=Friendship.PENDING
        ).exists():
            return "request_sent"
        if Friendship.objects.filter(
            requester=obj, addressee=viewer, status=Friendship.PENDING
        ).exists():
            return "request_received"
        return "none"

    def get_friendship_id(self, obj: CustomUser) -> str | None:
        """The pending incoming friendship's id, so the addressee can accept
        or decline it directly without hunting through the requests list."""
        viewer = self._viewer()
        if (
            viewer is None
            or not getattr(viewer, "is_authenticated", False)
            or viewer.id == obj.id
        ):
            return None
        friendship = Friendship.objects.filter(
            requester=obj, addressee=viewer, status=Friendship.PENDING
        ).first()
        return str(friendship.pk) if friendship is not None else None

    def get_friend_count(self, obj: CustomUser) -> int | None:
        if not can_view(self._viewer(), obj, "friends"):
            return None
        return (
            Friendship.objects.filter(status=Friendship.ACCEPTED)
            .filter(Q(requester=obj) | Q(addressee=obj))
            .count()
        )

    def get_visibility(self, obj: CustomUser) -> dict[str, str]:
        viewer = self._viewer()
        return {
            section: "public" if can_view(viewer, obj, section) else "private"
            for section in PRIVACY_SECTIONS
        }

    def get_stats(self, obj: CustomUser) -> dict[str, int] | None:
        if not can_view(self._viewer(), obj, "stats"):
            return None
        bookmarked = NovelBookmark.objects.filter(user=obj).values("novel")
        chapters_read = (
            (
                ReadingHistory.objects.filter(
                    user=obj, novel__in=bookmarked, current_chapter__isnull=False
                )
                .annotate(last_chapter_id=F("current_chapter__chapter_id"))
                .annotate(
                    read_count=Subquery(
                        Chapter.objects.filter(
                            novel_from_source=OuterRef("source_id"),
                            has_content=True,
                            chapter_id__lte=OuterRef("last_chapter_id"),
                        )
                        .order_by()
                        .values("novel_from_source")
                        .annotate(c=Count("*"))
                        .values("c")[:1],
                        output_field=IntegerField(),
                    )
                )
                .aggregate(total=Sum("read_count"))["total"]
            )
            or 0
        )
        total_chapters = _available_chapters_of(bookmarked)
        return {
            "chapters_read_count": chapters_read,
            "chapters_not_read_yet_count": max(0, total_chapters - chapters_read),
            "novels_count": NovelBookmark.objects.filter(user=obj).count(),
        }

    def _recent_history(self, obj: CustomUser) -> list[ReadingHistory]:
        cache_attr = f"_recent_history_cache_{obj.pk}"
        cache = getattr(self, cache_attr, None)
        if cache is None:
            history_qs = ReadingHistory.objects.filter(user=obj)
            history_qs = exclude_adult(history_qs, self._viewer(), "novel__")
            cache = list(
                history_qs.select_related("source", "current_chapter")
                .prefetch_related(
                    Prefetch(
                        "novel",
                        queryset=novel_queryset(user=self._viewer()),
                    )
                )
                .order_by("-last_read_at")[:RECENT_READS_LIMIT]
            )
            setattr(self, cache_attr, cache)
        return cast(list[ReadingHistory], cache)

    @extend_schema_field(CurrentlyReadingSerializer)
    def get_currently_reading(self, obj: CustomUser) -> dict[str, Any] | None:
        if not can_view(self._viewer(), obj, "reading_history"):
            return None
        histories = self._recent_history(obj)
        history = histories[0] if histories else None
        if not history:
            return None
        return {
            "novel": self._recent_novel(history.novel),
            "last_read_at": history.last_read_at,
            "current_chapter": history.current_chapter.chapter_id
            if history.current_chapter
            else None,
            "position": history.position,
            "source_slug": history.source.source_slug if history.source else None,
        }

    @extend_schema_field(TopGenreSerializer(many=True))
    def get_top_genres(self, obj: CustomUser) -> list[dict[str, Any]] | None:
        if not can_view(self._viewer(), obj, "stats"):
            return None
        rows = (
            Tag.objects.filter(novels__novel__bookmarked_by_users__user=obj)
            .values("name")
            .annotate(count=Count("novels__novel", distinct=True))
            .order_by("-count", "name")[:5]
        )
        return [{"name": row["name"], "count": row["count"]} for row in rows]

    @extend_schema_field(RecentReadSerializer(many=True))
    def get_recent_reads(self, obj: CustomUser) -> list[dict[str, Any]] | None:
        if not can_view(self._viewer(), obj, "reading_history"):
            return None
        histories = self._recent_history(obj)
        return [
            {
                "novel": self._recent_novel(history.novel),
                "last_read_at": history.last_read_at,
                "current_chapter": history.current_chapter.chapter_id
                if history.current_chapter
                else None,
                "position": history.position,
            }
            for history in histories
        ]

    def _recent_novel(self, novel: Novel) -> ReturnDict[str, Any]:
        return NovelSerializer(novel, context=self.context).data

    def to_representation(self, instance: CustomUser) -> dict[str, Any]:
        representation = super().to_representation(instance)
        for field in ("profile_pic", "banner"):
            if field in representation:
                representation[field] = absolute_media_url(
                    representation.get(field), self.context
                )
        return representation


class NovelBookmarkSerializer(serializers.ModelSerializer[NovelBookmark]):
    """One library bookmark row, as returned by the bookmark endpoints."""

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = NovelBookmark
        fields = ("id", "novel", "folder", "note", "position", "created_at")
        read_only_fields = fields


class LibraryFolderSerializer(serializers.ModelSerializer[LibraryFolder]):
    """A library folder with its bookmark count, as ``_folder_count_annotation`` computed it."""

    count = serializers.SerializerMethodField()

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = LibraryFolder
        fields = ("id", "name", "count")
        read_only_fields = fields

    def get_count(self, obj: LibraryFolder) -> int:
        return int(getattr(obj, "count", 0) or 0)


class LibraryExtrasSerializer(serializers.Serializer[Any]):
    """The library payload's extra keys, next to the paginated ``results``:
    the folders, the effective sort, and (only on the owner's own list)
    recommendations. The view passes the folders queryset and the
    recommendation novels themselves; they serialize here."""

    folders = LibraryFolderSerializer(many=True, read_only=True)
    sort = serializers.CharField(read_only=True)
    recommendations = NovelSerializer(many=True, required=False, read_only=True)


class ReadingHistoryListItemSerializer(NovelSerializer):
    """One reading-history list entry: the novel card with ``kind`` and ``at``
    (last read) merged in. The view prefetches the card-ready novel onto
    ``history_card_novel`` so a page still loads in bulk.

    Subclassing ``NovelSerializer`` (card profile plus ``kind``/``at``) is
    what lets the schema describe the merged payload; the representation
    itself is still built by hand below, never from the history row."""

    kind = serializers.SerializerMethodField()
    at = serializers.DateTimeField(source="last_read_at")

    field_profiles: ClassVar[dict[str, list[str]]] = {
        **NovelSerializer.field_profiles,
        "card": [*NovelSerializer.field_profiles["card"], "kind", "at"],
    }

    def get_kind(self, obj: ReadingHistory) -> str:
        return "read"

    def to_representation(self, instance: Any) -> dict[str, Any]:
        history = cast(ReadingHistory, instance)
        novel = getattr(history, "history_card_novel", None) or history.novel
        data: dict[str, Any] = dict(NovelSerializer(novel, context=self.context).data)
        data["kind"] = "read"
        data["at"] = self.fields["at"].to_representation(history.last_read_at)
        return data


class ReaderSettingsSlotSerializer(serializers.ModelSerializer[ReaderSettingsSlot]):
    """A saved reader-settings slot, settings included."""

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReaderSettingsSlot
        fields = ("slot", "data", "schema_version", "revision", "updated_at")
        read_only_fields = fields


class ReaderSettingsSlotSummarySerializer(
    serializers.ModelSerializer[ReaderSettingsSlot]
):
    """A saved reader-settings slot without the settings themselves."""

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReaderSettingsSlot
        fields = ("slot", "revision", "updated_at")
        read_only_fields = fields


# Settings are a flat set of about fifty values; this leaves plenty of room
READER_SETTINGS_MAX_BYTES = 32 * 1024


def reader_settings_slot_data(slot: ReaderSettingsSlot) -> dict[str, Any]:
    return {
        "slot": slot.slot,
        "data": slot.data,
        "schema_version": slot.schema_version,
        "revision": slot.revision,
        "updated_at": slot.updated_at,
    }


class ReaderSettingsWriteSerializer(serializers.Serializer[Any]):
    """
    A save of one device type's reader settings. `base_revision` is the revision the client
    started from, or null when it has never seen a copy. The keys inside `data` are not checked:
    the client cleans them on load.
    """

    data: Any = (
        serializers.JSONField()
    )  # DRF declared field named data shadows the BaseSerializer.data property
    schema_version = serializers.IntegerField(min_value=1)
    base_revision = serializers.IntegerField(min_value=1, allow_null=True)

    def validate_data(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise serializers.ValidationError("Expected an object.")
        if len(json.dumps(value).encode("utf-8")) > READER_SETTINGS_MAX_BYTES:
            raise serializers.ValidationError("Settings are too large.")
        return value


# --- Library input serializers ---

LIBRARY_SORTS: list[str] = ["custom", "title", "date_added", "rating"]


class LibraryQuerySerializer(serializers.Serializer[Any]):
    """Query string of the library lists (own and public mirror), ``page`` and
    ``page_size`` aside (the paginator validates them). ``folder`` is ``all``,
    ``unfiled`` or a folder id; it validates to ``str | UUID``."""

    search = serializers.CharField(required=False, default="", allow_blank=True)
    folder = serializers.CharField(required=False, default="all")
    sort = serializers.ChoiceField(
        choices=LIBRARY_SORTS, required=False, default="custom"
    )
    languages = LanguagesField()

    def validate_folder(self, value: str) -> str | UUID:
        if value in ("all", "unfiled"):
            return value
        try:
            return UUID(value)
        except ValueError:
            raise serializers.ValidationError(
                "folder must be 'all', 'unfiled' or a folder id."
            ) from None


class LibraryFolderInputSerializer(serializers.Serializer[Any]):
    """Create or rename a library folder. The owner (and, for a rename, the
    folder to exclude) come through the context, so the duplicate-name check
    lives here next to the other field validation."""

    name = serializers.CharField(
        max_length=255,
        error_messages={
            "required": "Folder name is required.",
            "blank": "Folder name is required.",
            "null": "Folder name is required.",
        },
    )

    def validate_name(self, value: str) -> str:
        user = self.context.get("user")
        if user is not None:
            taken = LibraryFolder.objects.filter(user=user, name=value)
            exclude_pk = self.context.get("exclude_pk")
            if exclude_pk is not None:
                taken = taken.exclude(pk=exclude_pk)
            if taken.exists():
                raise serializers.ValidationError(
                    "A folder with this name already exists."
                )
        return value


class UpdateLibraryItemInputSerializer(serializers.Serializer[Any]):
    """Patch one library item: note and/or folder, each optional. A folder of
    null, ``""`` or ``"null"`` clears it, as the old hand parsing accepted;
    ``folder`` validates to ``UUID | None``."""

    note = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, trim_whitespace=False
    )
    folder = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    def validate_note(self, value: str | None) -> str | None:
        return value or None

    def validate_folder(self, value: str | None) -> UUID | None:
        if value in (None, "", "null"):
            return None
        try:
            return UUID(value)
        except ValueError:
            raise serializers.ValidationError(
                "folder must be a folder id or null."
            ) from None


class ReorderLibraryItemInputSerializer(serializers.Serializer[Any]):
    """One entry of the library reorder body: a bookmark id and its position."""

    id = serializers.UUIDField()
    position = serializers.IntegerField(min_value=0)


class _ProgressField(serializers.FloatField):
    """A JSON number strictly: booleans and numeric strings are not numbers,
    and the value must be finite. The range itself is the field's min/max."""

    def to_internal_value(self, data: Any) -> float:
        if isinstance(data, bool) or not isinstance(data, (int, float)):
            self.fail("invalid")
        value = super().to_internal_value(data)
        if not math.isfinite(value):
            self.fail("invalid")
        return value


class SaveReadingPositionInputSerializer(serializers.Serializer[Any]):
    """Body of a reading-position save: ``progress`` from 0 (top) to 1 (end)."""

    progress = _ProgressField(min_value=0, max_value=1)


class SearchUsersQuerySerializer(serializers.Serializer[Any]):
    """Query string of the user search. A missing ``q`` keeps the old empty
    result; a present one must have at least two characters after trimming."""

    q = serializers.CharField(required=False, default="", allow_blank=True)

    def validate_q(self, value: str) -> str:
        # "" (missing or blank q) keeps the old empty result; a present
        # non-blank q must have at least two characters after trimming
        # (values are not trimmed: length is checked as sent).
        if value and len(value) < 2:
            raise serializers.ValidationError("q must be at least 2 characters.")
        return value


# --- Friends input serializers ---


class ListFriendRequestsQuerySerializer(serializers.Serializer[Any]):
    """Query string of the friend-request lists: incoming (default) or outgoing."""

    type = serializers.ChoiceField(
        choices=["incoming", "outgoing"], required=False, default="incoming"
    )


class RespondFriendRequestInputSerializer(serializers.Serializer[Any]):
    """Body of a friend-request response: accept or decline it."""

    action = serializers.ChoiceField(choices=["accept", "decline"])
