"""Reading-list transitions (lists, items, collaborators, reorder).

Ported verbatim from the DRF ``reading_lists_views``: the role-based
visibility checks, every 403/404 text, the add/remove position
arithmetic and the reorder permutation rules are the DRF originals'.
The DRF ``ReadingListSerializer`` stays for the still-DRF profile and
novel-detail domains that render lists through it, so
``get_reading_list_role`` lives here and the serializer imports it.
"""

from collections.abc import Collection, Mapping
from typing import Any, cast
from uuid import UUID

from django.contrib.auth.models import AbstractBaseUser, AbstractUser, AnonymousUser
from django.db import IntegrityError, transaction
from django.db.models import F, Q, QuerySet
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError as DrfValidationError

from auth_app.models import CustomUser
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.models.users_models import (
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.utils.query_helpers import novel_queryset, reading_lists_queryset
from lncrawler_api.utils.responses import forbidden

__all__ = [
    "add_collaborator",
    "add_novel_to_list",
    "collaborators_for_viewer",
    "create_reading_list",
    "delete_collaborator",
    "delete_reading_list",
    "get_list_for_detail",
    "get_reading_list_role",
    "load_list_for_role",
    "public_lists_queryset",
    "remove_novel_from_list",
    "reorder_list_items",
    "update_collaborator",
    "update_list_item",
    "update_reading_list",
    "user_lists_queryset",
]

UserLike = AbstractUser | AnonymousUser | AbstractBaseUser | None

ACCESS_MESSAGE = "You do not have access to this reading list."
EDIT_MESSAGE = "You do not have permission to edit this reading list."
DELETE_MESSAGE = "You do not have permission to delete this reading list."
MODIFY_MESSAGE = "You do not have permission to modify this reading list."
VISIBILITY_MESSAGE = "Only the owner can change a list's visibility."
COLLABORATOR_MANAGE_MESSAGE = "Only the owner can manage collaborators."
DUPLICATE_NOVEL_MESSAGE = "This novel is already in the reading list."


def get_reading_list_role(
    reading_list: ReadingList,
    user: UserLike,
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


def load_list_for_role(
    user: UserLike,
    list_id: UUID,
    roles: Collection[str],
    message: str,
    queryset: QuerySet[ReadingList] | None = None,
) -> tuple[ReadingList, str]:
    """The reading list and the viewer's role on it; raises 403 with ``message``
    when that role is not one of ``roles``."""
    if queryset is None:
        queryset = ReadingList.objects.all()
    reading_list = get_object_or_404(queryset, id=list_id)
    role = get_reading_list_role(reading_list, user)
    if role not in roles:
        forbidden(message)
    return reading_list, cast(str, role)


def public_lists_queryset(user: UserLike, search: str) -> QuerySet[ReadingList]:
    """Public lists, optionally narrowed by a title/description search."""
    query_set = reading_lists_queryset(user, full=False).filter(is_public=True)
    if search:
        query_set = query_set.filter(
            Q(title__icontains=search) | Q(description__icontains=search)
        )
    return query_set.order_by("-updated_at")


def user_lists_queryset(user: CustomUser) -> QuerySet[ReadingList]:
    """Lists the user owns or collaborates on."""
    return (
        reading_lists_queryset(user, full=False)
        .filter(Q(user=user) | Q(collaborators__user=user))
        .distinct()
        .order_by("-updated_at")
    )


def get_list_for_detail(user: UserLike, list_id: UUID) -> ReadingList:
    """One list for the detail view: public for anyone, private to its roles."""
    reading_list = get_object_or_404(reading_lists_queryset(user), id=list_id)
    if not reading_list.is_public and get_reading_list_role(reading_list, user) is None:
        forbidden(ACCESS_MESSAGE)
    return reading_list


def create_reading_list(
    user: CustomUser,
    *,
    title: str,
    description: str | None,
    is_public: bool | None,
) -> ReadingList:
    """Create a list (``is_public=None`` keeps the model default) and reload
    it through the card queryset, as the DRF response rendered it."""
    kwargs: dict[str, Any] = {"title": title, "description": description}
    if is_public is not None:
        kwargs["is_public"] = is_public
    reading_list = ReadingList.objects.create(user=user, **kwargs)
    return reading_lists_queryset(user, full=False).get(id=reading_list.id)


def update_reading_list(
    user: CustomUser,
    reading_list: ReadingList,
    role: str,
    fields: Mapping[str, Any],
) -> ReadingList:
    """Apply the present fields; only the owner may change visibility."""
    if "is_public" in fields and role != "owner":
        forbidden(VISIBILITY_MESSAGE)
    for name, value in fields.items():
        setattr(reading_list, name, value)
    reading_list.save()
    # Re-fetch through the filtered queryset so the response never echoes
    # adult items the viewer is not allowed to see.
    return reading_lists_queryset(user, full=False).get(id=reading_list.id)


def delete_reading_list(user: CustomUser, list_id: UUID) -> None:
    """Delete a list. Only the creator can delete the list."""
    reading_list, _role = load_list_for_role(user, list_id, ("owner",), DELETE_MESSAGE)
    reading_list.delete()


def _load_item_for_role(
    user: UserLike, list_id: UUID, item_id: UUID
) -> tuple[ReadingList, ReadingListItem]:
    """The (list, item) pair plus the owner/editor guard the item writes share."""
    reading_list = get_object_or_404(ReadingList, id=list_id)
    item = get_object_or_404(ReadingListItem, id=item_id, reading_list=reading_list)
    if get_reading_list_role(reading_list, user) not in ("owner", "editor"):
        forbidden(MODIFY_MESSAGE)
    return reading_list, item


def _card_novel(item: ReadingListItem, user: UserLike) -> ReadingListItem:
    """Attach the item's card-queryset novel, as the DRF responses did."""
    item.novel = novel_queryset(Novel.objects.filter(pk=item.novel_id), user).get()
    return item


def add_novel_to_list(
    user: CustomUser,
    list_id: UUID,
    novel_id: UUID,
    note: str | None,
) -> ReadingListItem:
    """Add a novel, locked so concurrent adds cannot pick the same position."""
    # Lock the list row so concurrent adds serialize and can't pick the same
    # next position (a plain max+1 outside a transaction races).
    with transaction.atomic():
        reading_list, _role = load_list_for_role(
            user,
            list_id,
            ("owner", "editor"),
            MODIFY_MESSAGE,
            queryset=ReadingList.objects.select_for_update(),
        )

        # Find the highest position and increment by 1 for new item
        highest_position = (
            ReadingListItem.objects.filter(reading_list=reading_list)
            .order_by("-position")
            .first()
        )
        next_position = (highest_position.position + 1) if highest_position else 0
        get_object_or_404(Novel, id=novel_id)

        if ReadingListItem.objects.filter(
            reading_list=reading_list, novel_id=novel_id
        ).exists():
            raise DrfValidationError(DUPLICATE_NOVEL_MESSAGE)

        # Create the item
        try:
            item = ReadingListItem.objects.create(
                reading_list=reading_list,
                novel_id=novel_id,
                position=next_position,
                note=note,
            )
        except IntegrityError:
            raise DrfValidationError(DUPLICATE_NOVEL_MESSAGE) from None

        ReadingList.objects.filter(pk=reading_list.pk).update(updated_at=timezone.now())

    return _card_novel(item, user)


def update_list_item(
    user: CustomUser,
    list_id: UUID,
    item_id: UUID,
    fields: Mapping[str, Any],
) -> ReadingListItem:
    """Apply the present fields (note/position only; the novel is immutable)."""
    _reading_list, item = _load_item_for_role(user, list_id, item_id)
    for name, value in fields.items():
        setattr(item, name, value)
    item.save()
    return _card_novel(item, user)


def remove_novel_from_list(user: CustomUser, list_id: UUID, item_id: UUID) -> None:
    """Remove an item and shift later positions down by one."""
    reading_list, item = _load_item_for_role(user, list_id, item_id)

    # Get the position of the item to be deleted
    position_to_delete = item.position

    with transaction.atomic():
        # Delete the item
        item.delete()

        # Only update positions for items that come after the deleted item
        ReadingListItem.objects.filter(
            reading_list=reading_list, position__gt=position_to_delete
        ).update(position=F("position") - 1)

        ReadingList.objects.filter(pk=reading_list.pk).update(updated_at=timezone.now())


def reorder_list_items(
    user: CustomUser,
    list_id: UUID,
    entries: list[tuple[UUID, int]],
) -> ReadingList:
    """Apply a full permutation of positions, validated before any write."""
    reading_list, _role = load_list_for_role(
        user, list_id, ("owner", "editor"), MODIFY_MESSAGE
    )

    # Validate every entry and build the reorder plan before touching the DB.
    items_by_id = {
        str(item.id): item
        for item in ReadingListItem.objects.filter(reading_list=reading_list)
    }
    seen_ids: set[str] = set()
    positions: set[int] = set()
    plan: list[tuple[ReadingListItem, int]] = []
    for item_id, position in entries:
        item_id_text = str(item_id)

        if item_id_text not in items_by_id or item_id_text in seen_ids:
            raise DrfValidationError(
                "Every entry must reference a distinct item of this list by a valid id."
            )
        if position in positions:
            raise DrfValidationError("Positions must be unique non-negative integers.")

        seen_ids.add(item_id_text)
        positions.add(position)
        plan.append((items_by_id[item_id_text], position))

    if len(plan) != len(items_by_id) or positions != set(range(len(items_by_id))):
        raise DrfValidationError("Positions must be a complete permutation of 0..n-1.")

    # Update positions
    with transaction.atomic():
        for item, position in plan:
            item.position = position
            item.save(update_fields=["position"])
        ReadingList.objects.filter(pk=reading_list.pk).update(updated_at=timezone.now())

    # Return updated list
    return get_object_or_404(reading_lists_queryset(user), id=list_id)


def collaborators_for_viewer(
    user: CustomUser, list_id: UUID
) -> list[ReadingListCollaborator]:
    """The collaborator roster, when the viewer may see it.

    A public list is visible to all, but its collaborator roster is not:
    only the owner/editors (or any collaborator on a private list) may see it.
    """
    reading_list = get_object_or_404(ReadingList, id=list_id)
    role = get_reading_list_role(reading_list, user)
    allowed = (
        role in ("owner", "editor") if reading_list.is_public else role is not None
    )
    if not allowed:
        forbidden(ACCESS_MESSAGE)
    return list(
        reading_list.collaborators.select_related("user")  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    )


def add_collaborator(
    user: CustomUser,
    list_id: UUID,
    *,
    user_id: int | None,
    username: str | None,
    role: str,
) -> tuple[ReadingListCollaborator, bool]:
    """Add (or re-role) a collaborator. Owner only; returns (row, created)."""
    reading_list = get_object_or_404(ReadingList, id=list_id)
    if get_reading_list_role(reading_list, user) != "owner":
        forbidden(COLLABORATOR_MANAGE_MESSAGE)

    if user_id:
        target = CustomUser.objects.filter(pk=user_id).first()
    elif username:
        target = CustomUser.objects.filter(username=username).first()
    else:
        raise DrfValidationError("Provide a user_id or username.")

    if target is None:
        raise NotFound("User not found.")

    if target.pk == reading_list.user_id:
        raise DrfValidationError("The owner already has full access.")

    return ReadingListCollaborator.objects.update_or_create(
        reading_list=reading_list, user=target, defaults={"role": role}
    )


def _owned_collaborator(
    user: CustomUser, list_id: UUID, collaborator_id: UUID
) -> ReadingListCollaborator:
    """The collaborator row, once the caller is known to own the list."""
    reading_list, _role = load_list_for_role(
        user, list_id, ("owner",), COLLABORATOR_MANAGE_MESSAGE
    )
    return get_object_or_404(
        ReadingListCollaborator, id=collaborator_id, reading_list=reading_list
    )


def update_collaborator(
    user: CustomUser, list_id: UUID, collaborator_id: UUID, role: str
) -> ReadingListCollaborator:
    """Change a collaborator's role. Owner only."""
    collaborator = _owned_collaborator(user, list_id, collaborator_id)
    collaborator.role = role
    collaborator.save(update_fields=["role"])
    return collaborator


def delete_collaborator(user: CustomUser, list_id: UUID, collaborator_id: UUID) -> None:
    """Remove a collaborator. Owner only."""
    _owned_collaborator(user, list_id, collaborator_id).delete()
