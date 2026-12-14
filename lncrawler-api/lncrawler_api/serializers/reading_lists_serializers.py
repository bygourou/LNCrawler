from typing import Any, ClassVar, cast

from django.contrib.auth.models import AbstractBaseUser, AbstractUser, AnonymousUser
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from lncrawler_api.models.users_models import (
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.serializers.mixins import ProfileFieldsMixin
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.serializers.users_serializers import UserSerializer


def get_reading_list_role(
    reading_list: ReadingList,
    user: AbstractUser | AnonymousUser | AbstractBaseUser | None,
) -> str | None:
    """Return owner/editor/reader for a user on a list, or None."""
    if not user or not user.is_authenticated:
        return None
    if reading_list.user_id == user.pk:
        return "owner"
    for collaborator in reading_list.collaborators.all():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        if collaborator.user_id == user.pk:
            return collaborator.role
    return None


class ReadingListItemSerializer(serializers.ModelSerializer[ReadingListItem]):
    novel = NovelSerializer(read_only=True, profile="card")
    novel_id = serializers.UUIDField(write_only=True)

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReadingListItem
        fields = ("id", "novel", "novel_id", "note", "position", "added_at")
        read_only_fields = ("id", "added_at")


class ReadingListPreviewItemSerializer(serializers.ModelSerializer[ReadingListItem]):
    """First item of a list card: a cover thumbnail, not a full novel card."""

    novel = NovelSerializer(read_only=True, profile="preview")

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReadingListItem
        fields = ("id", "novel", "note", "position", "added_at")
        read_only_fields = fields


class ReadingListCollaboratorSerializer(
    serializers.ModelSerializer[ReadingListCollaborator]
):
    user = UserSerializer(read_only=True, profile="compact")

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReadingListCollaborator
        fields = ("id", "user", "role", "created_at")
        read_only_fields = ("id", "user", "created_at")


class ReadingListSerializer(
    ProfileFieldsMixin, serializers.ModelSerializer[ReadingList]
):
    """
    Serializes a ReadingList through one of two profiles.

    ``card`` is the lightweight list (default, also the writable shape);
    ``detail`` swaps the summary fields (items_count / first_item /
    items_ids) for the full ``items`` payload.
    """

    user = UserSerializer(read_only=True, profile="compact")
    user_role = serializers.SerializerMethodField()
    collaborators = ReadingListCollaboratorSerializer(many=True, read_only=True)
    items_count = serializers.SerializerMethodField()
    first_item = serializers.SerializerMethodField(allow_null=True)
    items_ids = serializers.SerializerMethodField()
    items = serializers.SerializerMethodField()

    default_profile = "card"
    field_profiles: ClassVar[dict[str, list[str]]] = {
        "card": [
            "id",
            "title",
            "description",
            "is_public",
            "user",
            "user_role",
            "collaborators",
            "items_count",
            "created_at",
            "updated_at",
            "first_item",
            "items_ids",
        ],
        "detail": [
            "id",
            "title",
            "description",
            "is_public",
            "user",
            "user_role",
            "collaborators",
            "items",
            "created_at",
            "updated_at",
        ],
    }

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReadingList
        read_only_fields = (
            "id",
            "user",
            "user_role",
            "collaborators",
            "created_at",
            "updated_at",
        )

    def get_user_role(self, obj: ReadingList) -> str | None:
        request = self.context.get("request")
        return get_reading_list_role(obj, getattr(request, "user", None))

    def _visible_items(self, obj: ReadingList) -> list[ReadingListItem]:
        # ``visible_items`` is prefetched (adult-filtered) by the list views.
        # Fall back to the manager for freshly created/updated instances.
        items = getattr(obj, "visible_items", None)
        if items is None:
            items = list(obj.items.all())  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        return cast(list[ReadingListItem], items)

    def get_items_count(self, obj: ReadingList) -> int:
        return len(self._visible_items(obj))

    @extend_schema_field(ReadingListPreviewItemSerializer)
    def get_first_item(self, obj: ReadingList) -> ReturnDict[str, Any] | None:
        items = self._visible_items(obj)
        if not items:
            return None
        return ReadingListPreviewItemSerializer(items[0], context=self.context).data

    def get_items_ids(self, obj: ReadingList) -> list[str]:
        return [
            str(item.novel_id) for item in self._visible_items(obj) if item.novel_id
        ]

    @extend_schema_field(ReadingListItemSerializer(many=True))
    def get_items(self, obj: ReadingList) -> list[ReturnDict[str, Any]]:
        return cast(
            "list[ReturnDict[str, Any]]",
            ReadingListItemSerializer(
                self._visible_items(obj), many=True, context=self.context
            ).data,
        )


class ListAllReadingListsQuerySerializer(serializers.Serializer[Any]):
    search = serializers.CharField(
        required=False, default="", allow_blank=True, trim_whitespace=False
    )


class AddNovelToListInputSerializer(serializers.Serializer[Any]):
    novel_id = serializers.UUIDField()
    note = serializers.CharField(required=False, allow_blank=True, allow_null=True)


class UpdateListItemInputSerializer(serializers.Serializer[Any]):
    note = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    position = serializers.IntegerField(required=False, min_value=0)


class ReorderListItemsInputSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    position = serializers.IntegerField(min_value=0)


class AddCollaboratorInputSerializer(serializers.Serializer[Any]):
    user_id = serializers.IntegerField(required=False)
    username = serializers.CharField(required=False, trim_whitespace=False)
    role = serializers.ChoiceField(
        choices=ReadingListCollaborator.ROLE_CHOICES,
        required=False,
        default=ReadingListCollaborator.EDITOR,
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if not attrs.get("user_id") and not attrs.get("username"):
            raise serializers.ValidationError("Provide a user_id or username.")
        return attrs


class UpdateCollaboratorInputSerializer(serializers.Serializer[Any]):
    role = serializers.ChoiceField(choices=ReadingListCollaborator.ROLE_CHOICES)
