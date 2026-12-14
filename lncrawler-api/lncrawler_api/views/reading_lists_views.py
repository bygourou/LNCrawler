from collections.abc import Collection
from typing import Any, cast
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import F, Q, QuerySet
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
from auth_app.models import CustomUser
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.models.users_models import (
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.pagination import PAGE_PARAMETERS, page_serializer, paginate
from lncrawler_api.serializers import (
    ReadingListCollaboratorSerializer,
    ReadingListItemSerializer,
    ReadingListSerializer,
    get_reading_list_role,
)
from lncrawler_api.serializers.reading_lists_serializers import (
    AddCollaboratorInputSerializer,
    AddNovelToListInputSerializer,
    ListAllReadingListsQuerySerializer,
    ReorderListItemsInputSerializer,
    UpdateCollaboratorInputSerializer,
    UpdateListItemInputSerializer,
)
from lncrawler_api.utils.query_helpers import novel_queryset, reading_lists_queryset
from lncrawler_api.utils.responses import forbidden as _forbidden

User = get_user_model()


def _load_list_for_role(
    request: Request,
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
    role = get_reading_list_role(reading_list, request.user)
    if role not in roles:
        _forbidden(message)
    return reading_list, cast(str, role)


@extend_schema(
    operation_id="list_reading_lists",
    parameters=[ListAllReadingListsQuerySerializer, *PAGE_PARAMETERS],
    responses={200: page_serializer(ReadingListSerializer)},
)
@api_view(["GET"])
def list_all_reading_lists(request: Request) -> Response:
    """
    List all public reading lists, with optional title/description search.
    """
    query_serializer = ListAllReadingListsQuerySerializer(data=request.query_params)
    query_serializer.is_valid(raise_exception=True)
    search = query_serializer.validated_data["search"]

    query_set = reading_lists_queryset(request.user, full=False).filter(is_public=True)

    if search:
        query_set = query_set.filter(
            Q(title__icontains=search) | Q(description__icontains=search)
        )

    query_set = query_set.order_by("-updated_at")
    return paginate(
        request, query_set, ReadingListSerializer, page_size=20, max_page_size=100
    )


@extend_schema(
    operation_id="list_user_reading_lists",
    parameters=PAGE_PARAMETERS,
    responses={200: page_serializer(ReadingListSerializer)},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def get_user_reading_lists(request: Request) -> Response:
    """
    Get all reading lists the current user can edit or read: their own lists
    plus lists shared with them as editor or reader.
    """
    query_set = (
        reading_lists_queryset(request.user, full=False)
        .filter(
            Q(user=cast(CustomUser, request.user))
            | Q(collaborators__user=cast(CustomUser, request.user))
        )
        .distinct()
        .order_by("-updated_at")
    )

    return paginate(
        request, query_set, ReadingListSerializer, page_size=20, max_page_size=100
    )


@extend_schema(
    operation_id="get_reading_list",
    responses={200: ReadingListSerializer(profile="detail")},
)
@api_view(["GET"])
def reading_list_detail(request: Request, list_id: UUID) -> Response:
    """
    Get details of a specific reading list including all its items.
    Private lists are only visible to their owner and collaborators.
    """
    reading_list = get_object_or_404(reading_lists_queryset(request.user), id=list_id)
    if (
        not reading_list.is_public
        and get_reading_list_role(reading_list, request.user) is None
    ):
        _forbidden("You do not have access to this reading list.")

    serializer = ReadingListSerializer(
        reading_list, context={"request": request}, profile="detail"
    )
    return Response(serializer.data)


@extend_schema(
    request=ReadingListSerializer,
    responses={201: ReadingListSerializer},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_reading_list(request: Request) -> Response:
    """
    Create a new reading list.
    """
    serializer = ReadingListSerializer(data=request.data, context={"request": request})
    serializer.is_valid(raise_exception=True)
    serializer.save(user=cast(CustomUser, request.user))
    return Response(serializer.data, status=status.HTTP_201_CREATED)


@extend_schema(
    request=ReadingListSerializer,
    responses={200: ReadingListSerializer},
)
@api_view(["PUT"])
@permission_classes([IsAuthenticated])
def update_reading_list(request: Request, list_id: UUID) -> Response:
    """
    Update a reading list's title and description. Editors and the owner can
    edit metadata; only the owner can change visibility.
    """
    reading_list, role = _load_list_for_role(
        request,
        list_id,
        ("owner", "editor"),
        "You do not have permission to edit this reading list.",
    )

    serializer = ReadingListSerializer(
        reading_list, data=request.data, partial=True, context={"request": request}
    )
    serializer.is_valid(raise_exception=True)
    if "is_public" in serializer.validated_data and role != "owner":
        _forbidden("Only the owner can change a list's visibility.")
    serializer.save()
    # Re-fetch through the filtered queryset so the response never echoes
    # adult items the viewer is not allowed to see.
    fresh = reading_lists_queryset(request.user, full=False).get(id=reading_list.id)
    return Response(ReadingListSerializer(fresh, context={"request": request}).data)


@extend_schema(responses={204: None})
@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_reading_list(request: Request, list_id: UUID) -> Response:
    """
    Delete a reading list. Only the creator can delete the list.
    """
    reading_list, _ = _load_list_for_role(
        request,
        list_id,
        ("owner",),
        "You do not have permission to delete this reading list.",
    )

    reading_list.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    request=AddNovelToListInputSerializer,
    responses={201: ReadingListItemSerializer},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def add_novel_to_list(request: Request, list_id: UUID) -> Response:
    """
    Add a novel to a reading list. The owner and editors can add items.
    """
    # Lock the list row so concurrent adds serialize and can't pick the same
    # next position (a plain max+1 outside a transaction races).
    with transaction.atomic():
        reading_list, _ = _load_list_for_role(
            request,
            list_id,
            ("owner", "editor"),
            "You do not have permission to modify this reading list.",
            queryset=ReadingList.objects.select_for_update(),
        )

        # Find the highest position and increment by 1 for new item
        highest_position = (
            ReadingListItem.objects.filter(reading_list=reading_list)
            .order_by("-position")
            .first()
        )
        next_position = (highest_position.position + 1) if highest_position else 0
        input_serializer = AddNovelToListInputSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        novel_id = input_serializer.validated_data["novel_id"]
        data: dict[str, Any] = {"novel_id": novel_id, "position": next_position}
        if "note" in input_serializer.validated_data:
            data["note"] = input_serializer.validated_data["note"]

        serializer = ReadingListItemSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        get_object_or_404(Novel, id=novel_id)

        if ReadingListItem.objects.filter(
            reading_list=reading_list, novel_id=novel_id
        ).exists():
            raise ValidationError("This novel is already in the reading list.")

        # Create the item
        try:
            item = serializer.save(reading_list=reading_list)
        except IntegrityError:
            raise ValidationError(
                "This novel is already in the reading list."
            ) from None

        ReadingList.objects.filter(pk=reading_list.pk).update(updated_at=timezone.now())

        # Return the item with the novel's card (its counters and flags are annotations, not lazy loads)
        item.novel = novel_queryset(
            Novel.objects.filter(pk=item.novel_id), request.user
        ).get()
        return_serializer = ReadingListItemSerializer(item)
        return Response(return_serializer.data, status=status.HTTP_201_CREATED)


@extend_schema(
    request=UpdateListItemInputSerializer,
    responses={200: ReadingListItemSerializer},
)
@api_view(["PUT"])
@permission_classes([IsAuthenticated])
def update_list_item(request: Request, list_id: UUID, item_id: UUID) -> Response:
    """
    Update a novel's note or position in a reading list.
    The owner and editors can edit items.
    """
    reading_list = get_object_or_404(ReadingList, id=list_id)
    item = get_object_or_404(ReadingListItem, id=item_id, reading_list=reading_list)

    if get_reading_list_role(reading_list, request.user) not in ("owner", "editor"):
        _forbidden("You do not have permission to modify this reading list.")

    # An item's novel is immutable; only note and position can be changed.
    input_serializer = UpdateListItemInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)

    serializer = ReadingListItemSerializer(
        item, data=input_serializer.validated_data, partial=True
    )
    serializer.is_valid(raise_exception=True)
    serializer.save()
    item.novel = novel_queryset(
        Novel.objects.filter(pk=item.novel_id), request.user
    ).get()
    return Response(serializer.data)


@extend_schema(responses={204: None})
@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def remove_novel_from_list(request: Request, list_id: UUID, item_id: UUID) -> Response:
    """
    Remove a novel from a reading list. The owner and editors can remove items.
    """
    reading_list = get_object_or_404(ReadingList, id=list_id)
    item = get_object_or_404(ReadingListItem, id=item_id, reading_list=reading_list)

    if get_reading_list_role(reading_list, request.user) not in ("owner", "editor"):
        _forbidden("You do not have permission to modify this reading list.")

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

    return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    request=ReorderListItemsInputSerializer(many=True),
    responses={200: ReadingListSerializer(profile="detail")},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def reorder_list_items(request: Request, list_id: UUID) -> Response:
    """
    Reorder items in a reading list.
    Expects a list of {id: uuid, position: number} objects.
    """
    reading_list, _ = _load_list_for_role(
        request,
        list_id,
        ("owner", "editor"),
        "You do not have permission to modify this reading list.",
    )

    input_serializer = ReorderListItemsInputSerializer(data=request.data, many=True)
    input_serializer.is_valid(raise_exception=True)

    # Validate every entry and build the reorder plan before touching the DB.
    items_by_id = {
        str(item.id): item
        for item in ReadingListItem.objects.filter(reading_list=reading_list)
    }
    seen_ids: set[str] = set()
    positions: set[int] = set()
    plan: list[tuple[ReadingListItem, int]] = []
    for item_data in input_serializer.validated_data:
        item_id = str(item_data["id"])
        position = item_data["position"]

        if item_id not in items_by_id or item_id in seen_ids:
            raise ValidationError(
                "Every entry must reference a distinct item of this list by a valid id."
            )
        if position in positions:
            raise ValidationError("Positions must be unique non-negative integers.")

        seen_ids.add(item_id)
        positions.add(position)
        plan.append((items_by_id[item_id], position))

    if len(plan) != len(items_by_id) or positions != set(range(len(items_by_id))):
        raise ValidationError("Positions must be a complete permutation of 0..n-1.")

    # Update positions
    with transaction.atomic():
        for item, position in plan:
            item.position = position
            item.save(update_fields=["position"])
        ReadingList.objects.filter(pk=reading_list.pk).update(updated_at=timezone.now())

    # Return updated list
    updated_list = get_object_or_404(reading_lists_queryset(request.user), id=list_id)
    serializer = ReadingListSerializer(
        updated_list, context={"request": request}, profile="detail"
    )
    return Response(serializer.data)


@extend_schema(
    methods=["GET"],
    responses={200: ReadingListCollaboratorSerializer(many=True)},
)
@extend_schema(
    methods=["POST"],
    request=AddCollaboratorInputSerializer,
    responses={
        200: ReadingListCollaboratorSerializer,
        201: ReadingListCollaboratorSerializer,
    },
)
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def manage_collaborators(request: Request, list_id: UUID) -> Response:
    """
    List collaborators (any user with read access) or add one (owner only).
    """
    reading_list = get_object_or_404(ReadingList, id=list_id)
    role = get_reading_list_role(reading_list, request.user)

    if request.method == "GET":
        # A public list is visible to all, but its collaborator roster is not:
        # only the owner/editors (or any collaborator on a private list) may see it.
        allowed = (
            role in ("owner", "editor") if reading_list.is_public else role is not None
        )
        if not allowed:
            _forbidden("You do not have access to this reading list.")
        serializer = ReadingListCollaboratorSerializer(
            reading_list.collaborators.all(),  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            many=True,
            context={"request": request},
        )
        return Response(serializer.data)

    # POST: owner only
    if role != "owner":
        _forbidden("Only the owner can manage collaborators.")

    input_serializer = AddCollaboratorInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)
    target_role = input_serializer.validated_data["role"]
    user_id = input_serializer.validated_data.get("user_id")
    username = input_serializer.validated_data.get("username")
    if user_id:
        user = User.objects.filter(pk=user_id).first()
    elif username:
        user = User.objects.filter(username=username).first()
    else:
        raise ValidationError("Provide a user_id or username.")

    if user is None:
        raise NotFound("User not found.")

    if user.pk == reading_list.user_id:
        raise ValidationError("The owner already has full access.")

    collaborator, created = ReadingListCollaborator.objects.update_or_create(
        reading_list=reading_list, user=user, defaults={"role": target_role}
    )
    serializer = ReadingListCollaboratorSerializer(
        collaborator, context={"request": request}
    )
    return Response(
        serializer.data,
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )


@extend_schema(
    methods=["PUT"],
    request=UpdateCollaboratorInputSerializer,
    responses={200: ReadingListCollaboratorSerializer},
)
@extend_schema(methods=["DELETE"], responses={204: None})
@api_view(["PUT", "DELETE"])
@permission_classes([IsAuthenticated])
def collaborator_detail(
    request: Request, list_id: UUID, collaborator_id: UUID
) -> Response:
    """
    Change a collaborator's role or remove them. Owner only.
    """
    reading_list, _ = _load_list_for_role(
        request,
        list_id,
        ("owner",),
        "Only the owner can manage collaborators.",
    )

    collaborator = get_object_or_404(
        ReadingListCollaborator, id=collaborator_id, reading_list=reading_list
    )

    if request.method == "PUT":
        input_serializer = UpdateCollaboratorInputSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        collaborator.role = input_serializer.validated_data["role"]
        collaborator.save(update_fields=["role"])
        serializer = ReadingListCollaboratorSerializer(
            collaborator, context={"request": request}
        )
        return Response(serializer.data)

    collaborator.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
