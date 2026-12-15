from collections.abc import Iterable
from typing import Any, ClassVar, cast

from django.contrib.auth import get_user_model
from django.db.models import (
    Prefetch,
    QuerySet,
    Sum,
)
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from auth_app.models import PRIVACY_CHOICES, PRIVACY_SECTIONS, CustomUser
from lncrawler_api.languages import (
    is_supported_language,
    normalize_language,
    parse_languages,
)
from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.sources_models import NovelFromSource
from lncrawler_api.models.users_models import (
    LibraryFolder,
    NovelBookmark,
    ProfilePinnedNovel,
    ReadingHistory,
)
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

    def to_representation(self, instance: CustomUser) -> dict[str, Any]:
        representation = super().to_representation(instance)
        for field in ("profile_pic", "banner"):
            if field in representation:
                representation[field] = absolute_media_url(
                    representation.get(field), self.context
                )
        return representation


class LibraryFolderSerializer(serializers.ModelSerializer[LibraryFolder]):
    """A library folder with its bookmark count, as ``_folder_count_annotation`` computed it."""

    count = serializers.SerializerMethodField()

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = LibraryFolder
        fields = ("id", "name", "count")
        read_only_fields = fields

    def get_count(self, obj: LibraryFolder) -> int:
        return int(getattr(obj, "count", 0) or 0)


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


