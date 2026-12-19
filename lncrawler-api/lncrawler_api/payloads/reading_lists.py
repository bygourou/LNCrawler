"""Reading-list payloads: the list (card and detail), its items, the first-item preview and the collaborators.

``ReadingListPayload`` replaces ``ReadingListSerializer``; ``ReadingListItemPayload``,
``ReadingListPreviewItemPayload`` and ``ReadingListCollaboratorPayload`` replace the three nested
serializers. A list's items carry novel cards, and a novel's detail lists its public lists (see
``payloads.novels``), so the two families import each other: the novel side does it lazily.
"""

from typing import Any, ClassVar, cast

from lncrawler_api.models.users_models import (
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.payloads import _repr
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads.novels import NovelPayload
from lncrawler_api.payloads.users import UserPayload
from lncrawler_api.services.reading_lists import get_reading_list_role


class ReadingListItemPayload(ProfiledPayload[ReadingListItem]):
    default_profile = "default"
    profiles: ClassVar[dict[str, list[str]]] = {
        "default": ["id", "novel", "note", "position", "added_at"],
    }

    def get_id(self, obj: ReadingListItem) -> str | None:
        return _repr.uuid_str(obj.id)

    def get_novel(self, obj: ReadingListItem) -> dict[str, Any] | None:
        if obj.novel is None:
            return None
        return self.child(NovelPayload, profile="card").build(obj.novel)

    def get_note(self, obj: ReadingListItem) -> str | None:
        return _repr.char(obj.note)

    def get_position(self, obj: ReadingListItem) -> int | None:
        return _repr.integer(obj.position)

    def get_added_at(self, obj: ReadingListItem) -> str | None:
        return _repr.datetime_iso(obj.added_at)


class ReadingListPreviewItemPayload(ProfiledPayload[ReadingListItem]):
    """First item of a list card: a cover thumbnail, not a full novel card."""

    default_profile = "default"
    profiles: ClassVar[dict[str, list[str]]] = {
        "default": ["id", "novel", "note", "position", "added_at"],
    }

    def get_id(self, obj: ReadingListItem) -> str | None:
        return _repr.uuid_str(obj.id)

    def get_novel(self, obj: ReadingListItem) -> dict[str, Any] | None:
        if obj.novel is None:
            return None
        return self.child(NovelPayload, profile="preview").build(obj.novel)

    def get_note(self, obj: ReadingListItem) -> str | None:
        return _repr.char(obj.note)

    def get_position(self, obj: ReadingListItem) -> int | None:
        return _repr.integer(obj.position)

    def get_added_at(self, obj: ReadingListItem) -> str | None:
        return _repr.datetime_iso(obj.added_at)


class ReadingListCollaboratorPayload(ProfiledPayload[ReadingListCollaborator]):
    default_profile = "default"
    profiles: ClassVar[dict[str, list[str]]] = {
        "default": ["id", "user", "role", "created_at"],
    }

    def get_id(self, obj: ReadingListCollaborator) -> str | None:
        return _repr.uuid_str(obj.id)

    def get_user(self, obj: ReadingListCollaborator) -> dict[str, Any] | None:
        if obj.user is None:
            return None
        return self.child(UserPayload, profile="compact").build(obj.user)

    def get_role(self, obj: ReadingListCollaborator) -> Any:
        return _repr.choice(obj.role)

    def get_created_at(self, obj: ReadingListCollaborator) -> str | None:
        return _repr.datetime_iso(obj.created_at)


class ReadingListPayload(ProfiledPayload[ReadingList]):
    """
    Serializes a ReadingList through one of two profiles.

    ``card`` is the lightweight list (default); ``detail`` swaps the summary fields
    (items_count / first_item / items_ids) for the full ``items`` payload.
    """

    default_profile = "card"
    profiles: ClassVar[dict[str, list[str]]] = {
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

    def get_id(self, obj: ReadingList) -> str | None:
        return _repr.uuid_str(obj.id)

    def get_title(self, obj: ReadingList) -> str | None:
        return _repr.char(obj.title)

    def get_description(self, obj: ReadingList) -> str | None:
        return _repr.char(obj.description)

    def get_is_public(self, obj: ReadingList) -> bool | None:
        return _repr.boolean(obj.is_public)

    def get_user(self, obj: ReadingList) -> dict[str, Any] | None:
        if obj.user is None:
            return None
        return self.child(UserPayload, profile="compact").build(obj.user)

    def get_user_role(self, obj: ReadingList) -> str | None:
        request = self.context.get("request")
        return get_reading_list_role(obj, getattr(request, "user", None))

    def get_collaborators(self, obj: ReadingList) -> list[dict[str, Any]]:
        return self.child(ReadingListCollaboratorPayload).build_many(
            obj.collaborators.all()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        )

    def get_created_at(self, obj: ReadingList) -> str | None:
        return _repr.datetime_iso(obj.created_at)

    def get_updated_at(self, obj: ReadingList) -> str | None:
        return _repr.datetime_iso(obj.updated_at)

    def _visible_items(self, obj: ReadingList) -> list[ReadingListItem]:
        # ``visible_items`` is prefetched (adult-filtered) by the list views.
        # Fall back to the manager for freshly created/updated instances.
        items = getattr(obj, "visible_items", None)
        if items is None:
            items = list(obj.items.all())  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        return cast(list[ReadingListItem], items)

    def get_items_count(self, obj: ReadingList) -> int:
        return len(self._visible_items(obj))

    def get_first_item(self, obj: ReadingList) -> dict[str, Any] | None:
        items = self._visible_items(obj)
        if not items:
            return None
        return self.child(ReadingListPreviewItemPayload).build(items[0])

    def get_items_ids(self, obj: ReadingList) -> list[str]:
        return [
            str(item.novel_id) for item in self._visible_items(obj) if item.novel_id
        ]

    def get_items(self, obj: ReadingList) -> list[dict[str, Any]]:
        return self.child(ReadingListItemPayload).build_many(self._visible_items(obj))
