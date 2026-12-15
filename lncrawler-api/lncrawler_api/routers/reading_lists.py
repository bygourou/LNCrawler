"""Reading lists (browse, detail, items, reorder, collaborators).

Ported wholesale from DRF (``views/reading_lists_views.py``) so no part
of the resource is split across frameworks. Operation ids, tags, url
names, descriptions, response shapes and error bodies are pinned to
the DRF originals; see ``api_project.ninja_api`` for the shared
auth/error glue and ``lncrawler_api.pagination`` for the shared
envelope. The transitions themselves -- role-based visibility, the
position arithmetic, the reorder permutation -- live in
``lncrawler_api.services.reading_lists``; the DRF
``ReadingListSerializer`` stays for the still-DRF novel detail domain
(the public-profile tab reuses this router's card mapper), and the
novel payloads nested in items still come
from its ``NovelSerializer`` (card/preview), carried by the
pass-through ``NovelCard`` stub in ``schemas.reading_lists``.

Auth: browsing and the detail are optional-auth (DRF's ``AllowAny``
with the requesting user read opportunistically for ``user_role`` and
list visibility; an invalid token still 401s); the user-lists endpoint
and every write are protected (the NinjaAPI default), exactly like
DRF's ``IsAuthenticated`` plus the in-service role checks.

``page``/``page_size``/``search`` are declared for the schema only
(see ``paginate_items``): Ninja must not validate them, or pydantic
would rewrite the strict 400 texts the shared paginator and the old
``ListAllReadingListsQuerySerializer`` own.
"""

import json
from typing import Annotated, Any, cast
from uuid import UUID

from django.http import HttpRequest
from ninja import Body, Router
from pydantic import BeforeValidator
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import OptionalAuth, request_user
from auth_app.models import CustomUser
from lncrawler_api.models.users_models import (
    ReadingList as ReadingListModel,
)
from lncrawler_api.models.users_models import (
    ReadingListCollaborator as ReadingListCollaboratorModel,
)
from lncrawler_api.models.users_models import ReadingListItem as ReadingListItemModel
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.core import UserCompact
from lncrawler_api.schemas.reading_lists import (
    AddCollaboratorInputRequest,
    AddNovelToListInputRequest,
    NovelCard,
    NovelPreview,
    NovelSourcePreview,
    ReadingListCard,
    ReadingListCardPage,
    ReadingListCardRequest,
    ReadingListCollaborator,
    ReadingListDetail,
    ReadingListItem,
    ReadingListPreviewItem,
    ReadingListRoleEnum,
    ReorderListItemsInputRequest,
    UpdateCollaboratorInputRequest,
    UpdateListItemInputRequest,
    drf_reorder_body,
)
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.services.reading_lists import (
    add_collaborator,
    add_novel_to_list,
    collaborators_for_viewer,
    create_reading_list,
    delete_collaborator,
    delete_reading_list,
    get_list_for_detail,
    get_reading_list_role,
    load_list_for_role,
    public_lists_queryset,
    remove_novel_from_list,
    reorder_list_items,
    update_collaborator,
    update_list_item,
    update_reading_list,
    user_lists_queryset,
)
from lncrawler_api.utils.media_utils import absolute_media_url

router = Router()

_PAGE_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "page",
            "schema": {"type": "integer"},
            "description": "1-based page number.",
        },
        {
            "in": "query",
            "name": "page_size",
            "schema": {"type": "integer"},
            "description": "Items per page (endpoint max).",
        },
    ]
}

_LIST_PARAMETERS = {
    "parameters": [
        *_PAGE_PARAMETERS["parameters"],
        {"in": "query", "name": "search", "schema": {"type": "string", "default": ""}},
    ]
}


def _user(request: HttpRequest) -> CustomUser:
    # request_user reads Ninja's auth result (request.auth), not
    # request.user: with token auth, request.user stays anonymous.
    return cast(CustomUser, request_user(request))


def _current_user(request: HttpRequest) -> CustomUser | None:
    """The authenticated user, or None for an anonymous request."""
    return cast("CustomUser | None", request_user(request))


def _reject_non_object_body(request: HttpRequest) -> None:
    """DRF's Serializer ``invalid`` error for a non-object JSON body.

    The card/add/item payloads are runtime-optional (the PUTs apply
    them partially), so Ninja silently falls back to the defaults for
    ``[]``/``"x"``/``123``/``true``; DRF rejected them before saving.
    A blank body keeps the defaults (DRF parsed it as ``{}``).
    Malformed JSON never reaches here (Ninja parses it up front), and
    ``null`` is DRF's separate "No data provided" message.
    """
    raw = request.body or b""
    if not raw.strip():
        return
    try:
        parsed = json.loads(raw)
    except ValueError:
        return
    if isinstance(parsed, dict):
        return
    if parsed is None:
        message = "No data provided"
    else:
        message = (
            f"Invalid data. Expected a dictionary, but got {type(parsed).__name__}."
        )
    raise DrfValidationError({"non_field_errors": [message]}, code="invalid")


def _present_fields(payload: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    """The fields the client actually sent (the partial-update subsets)."""
    return {
        field: getattr(payload, field)
        for field in fields
        if field in payload.model_fields_set
    }


def _user_compact(user: CustomUser, request: HttpRequest) -> UserCompact:
    pic = user.profile_pic
    return UserCompact(
        id=user.id,
        username=user.username,
        profile_pic=absolute_media_url(pic.url if pic else None, {"request": request}),
    )


def _collaborator(
    collaborator: ReadingListCollaboratorModel, request: HttpRequest
) -> ReadingListCollaborator:
    return ReadingListCollaborator(
        id=collaborator.id,
        user=_user_compact(collaborator.user, request),
        role=ReadingListRoleEnum(collaborator.role),
        created_at=collaborator.created_at,
    )


def _visible_items(reading_list: ReadingListModel) -> list[ReadingListItemModel]:
    # ``visible_items`` is prefetched (adult-filtered) by the list
    # querysets; fall back to the manager for fresh instances, exactly
    # like the DRF serializer did.
    items = getattr(reading_list, "visible_items", None)
    if items is None:
        items = list(reading_list.items.all())  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
    return cast("list[ReadingListItemModel]", items)


def _novel_card(item: ReadingListItemModel, request: HttpRequest | None) -> NovelCard:
    """The item's novel through the still-DRF card serializer.

    ``request=None`` reproduces add/update-item responses, which the
    DRF views serialized with no request context.
    """
    context: dict[str, Any] = {"request": request} if request is not None else {}
    payload = NovelSerializer(item.novel, profile="card", context=context).data
    return NovelCard(**payload)


def _reading_list_item(
    item: ReadingListItemModel, request: HttpRequest | None
) -> ReadingListItem:
    return ReadingListItem(
        id=item.id,
        novel=_novel_card(item, request),
        note=item.note,
        position=item.position,
        added_at=item.added_at,
    )


def _preview_novel(item: ReadingListItemModel, request: HttpRequest) -> NovelPreview:
    payload = NovelSerializer(
        item.novel, profile="preview", context={"request": request}
    ).data
    source = payload.get("suggested_source")
    return NovelPreview(
        id=payload["id"],
        suggested_source=NovelSourcePreview(**source) if source is not None else None,
        is_adult=payload["is_adult"],
    )


def _preview_item(
    item: ReadingListItemModel, request: HttpRequest
) -> ReadingListPreviewItem:
    return ReadingListPreviewItem(
        id=item.id,
        novel=_preview_novel(item, request),
        note=item.note,
        position=item.position,
        added_at=item.added_at,
    )


def _card(
    reading_list: ReadingListModel, viewer: CustomUser | None, request: HttpRequest
) -> ReadingListCard:
    items = _visible_items(reading_list)
    return ReadingListCard(
        id=reading_list.id,
        title=reading_list.title,
        description=reading_list.description,
        is_public=reading_list.is_public,
        user=_user_compact(reading_list.user, request),
        user_role=get_reading_list_role(reading_list, viewer),
        collaborators=[
            _collaborator(row, request)
            for row in reading_list.collaborators.all()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        ],
        items_count=len(items),
        created_at=reading_list.created_at,
        updated_at=reading_list.updated_at,
        first_item=_preview_item(items[0], request) if items else None,
        items_ids=[str(item.novel_id) for item in items if item.novel_id],
    )


def _detail(
    reading_list: ReadingListModel, viewer: CustomUser | None, request: HttpRequest
) -> ReadingListDetail:
    return ReadingListDetail(
        id=reading_list.id,
        title=reading_list.title,
        description=reading_list.description,
        is_public=reading_list.is_public,
        user=_user_compact(reading_list.user, request),
        user_role=get_reading_list_role(reading_list, viewer),
        collaborators=[
            _collaborator(row, request)
            for row in reading_list.collaborators.all()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        ],
        items=[
            _reading_list_item(item, request) for item in _visible_items(reading_list)
        ],
        created_at=reading_list.created_at,
        updated_at=reading_list.updated_at,
    )


@router.get(
    "reading-lists/",
    response=ReadingListCardPage,
    operation_id="list_reading_lists",
    url_name="list_all_reading_lists",
    tags=["reading-lists"],
    auth=OptionalAuth(),
    openapi_extra=_LIST_PARAMETERS,
)
def list_all_reading_lists(request: HttpRequest) -> Page[ReadingListCard]:
    """
    List all public reading lists, with optional title/description search.
    """
    viewer = _current_user(request)
    # The old query serializer: last repeated value wins, blank/absent
    # means no search, whitespace is kept (trim_whitespace=False).
    search = request.GET.get("search") or ""
    page = paginate_items(
        request,
        public_lists_queryset(viewer, search),
        page_size=20,
        max_page_size=100,
    )
    return page.to_page(
        ReadingListCardPage,
        results=[_card(reading_list, viewer, request) for reading_list in page.items],
    )


@router.get(
    "users/reading-lists/",
    response=ReadingListCardPage,
    operation_id="list_user_reading_lists",
    url_name="get_user_reading_lists",
    tags=["users"],
    openapi_extra=_PAGE_PARAMETERS,
)
def get_user_reading_lists(request: HttpRequest) -> Page[ReadingListCard]:
    """
    Get all reading lists the current user can edit or read: their own lists
    plus lists shared with them as editor or reader.
    """
    user = _user(request)
    page = paginate_items(
        request, user_lists_queryset(user), page_size=20, max_page_size=100
    )
    return page.to_page(
        ReadingListCardPage,
        results=[_card(reading_list, user, request) for reading_list in page.items],
    )


@router.get(
    "reading-lists/{uuid:list_id}/",
    response=ReadingListDetail,
    operation_id="get_reading_list",
    url_name="reading_list_detail",
    tags=["reading-lists"],
    auth=OptionalAuth(),
)
def reading_list_detail(request: HttpRequest, list_id: UUID) -> ReadingListDetail:
    """
    Get details of a specific reading list including all its items.
    Private lists are only visible to their owner and collaborators.
    """
    viewer = _current_user(request)
    reading_list = get_list_for_detail(viewer, list_id)
    return _detail(reading_list, viewer, request)


@router.post(
    "reading-lists/create/",
    response={201: ReadingListCard},
    operation_id="reading_lists_create_create",
    url_name="create_reading_list",
    tags=["reading-lists"],
)
def create_reading_list_view(
    request: HttpRequest, payload: ReadingListCardRequest
) -> tuple[int, ReadingListCard]:
    """
    Create a new reading list.
    """
    user = _user(request)
    _reject_non_object_body(request)
    if "title" not in payload.model_fields_set:
        raise DrfValidationError({"title": ["This field is required."]})
    fields = _present_fields(payload, ("title", "description", "is_public"))
    reading_list = create_reading_list(
        user,
        title=cast(str, fields["title"]),
        description=fields.get("description"),
        is_public=fields.get("is_public"),
    )
    return 201, _card(reading_list, user, request)


@router.put(
    "reading-lists/{uuid:list_id}/update/",
    response=ReadingListCard,
    operation_id="reading_lists_update_update",
    url_name="update_reading_list",
    tags=["reading-lists"],
)
def update_reading_list_view(
    request: HttpRequest, list_id: UUID, payload: ReadingListCardRequest
) -> ReadingListCard:
    """
    Update a reading list's title and description. Editors and the owner can
    edit metadata; only the owner can change visibility.
    """
    user = _user(request)
    # DRF order: load + role, then body parsing; the PUT is partial.
    reading_list, role = load_list_for_role(
        user,
        list_id,
        ("owner", "editor"),
        "You do not have permission to edit this reading list.",
    )
    _reject_non_object_body(request)
    fields = _present_fields(payload, ("title", "description", "is_public"))
    updated = update_reading_list(user, reading_list, role, fields)
    return _card(updated, user, request)


@router.delete(
    "reading-lists/{uuid:list_id}/delete/",
    response={204: None},
    operation_id="reading_lists_delete_destroy",
    url_name="delete_reading_list",
    tags=["reading-lists"],
)
def delete_reading_list_view(request: HttpRequest, list_id: UUID) -> tuple[int, None]:
    """
    Delete a reading list. Only the creator can delete the list.
    """
    delete_reading_list(_user(request), list_id)
    return 204, None


@router.post(
    "reading-lists/{uuid:list_id}/add-novel/",
    response={201: ReadingListItem},
    operation_id="reading_lists_add_novel_create",
    url_name="add_novel_to_list",
    tags=["reading-lists"],
)
def add_novel_to_list_view(
    request: HttpRequest, list_id: UUID, payload: AddNovelToListInputRequest
) -> tuple[int, ReadingListItem]:
    """
    Add a novel to a reading list. The owner and editors can add items.
    """
    user = _user(request)
    _reject_non_object_body(request)
    if "novel_id" not in payload.model_fields_set:
        raise DrfValidationError({"novel_id": ["This field is required."]})
    item = add_novel_to_list(user, list_id, cast(UUID, payload.novel_id), payload.note)
    return 201, _reading_list_item(item, None)


@router.put(
    "reading-lists/{uuid:list_id}/items/{uuid:item_id}/update/",
    response=ReadingListItem,
    operation_id="reading_lists_items_update_update",
    url_name="update_list_item",
    tags=["reading-lists"],
)
def update_list_item_view(
    request: HttpRequest,
    list_id: UUID,
    item_id: UUID,
    # Optional body (spectacular published no `required`): an absent
    # body is the empty partial update, as DRF parsed it.
    payload: Annotated[
        UpdateListItemInputRequest,
        Body(default_factory=UpdateListItemInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> ReadingListItem:
    """
    Update a novel's note or position in a reading list.
    The owner and editors can edit items.
    """
    user = _user(request)
    _reject_non_object_body(request)
    fields = _present_fields(payload, ("note", "position"))
    item = update_list_item(user, list_id, item_id, fields)
    return _reading_list_item(item, None)


@router.delete(
    "reading-lists/{uuid:list_id}/items/{uuid:item_id}/remove/",
    response={204: None},
    operation_id="reading_lists_items_remove_destroy",
    url_name="remove_novel_from_list",
    tags=["reading-lists"],
)
def remove_novel_from_list_view(
    request: HttpRequest, list_id: UUID, item_id: UUID
) -> tuple[int, None]:
    """
    Remove a novel from a reading list. The owner and editors can remove items.
    """
    remove_novel_from_list(_user(request), list_id, item_id)
    return 204, None


@router.post(
    "reading-lists/{uuid:list_id}/reorder/",
    response=ReadingListDetail,
    operation_id="reading_lists_reorder_create",
    url_name="reorder_list_items",
    tags=["reading-lists"],
    # The validated empty default above would publish required:false;
    # spectacular required the array body.
    openapi_extra={"requestBody": {"required": True}},
)
def reorder_list_items_view(
    request: HttpRequest,
    list_id: UUID,
    # Body(...) must stay last: Ninja only reads the param source
    # from the final Annotated member. The empty default is validated
    # too, so a zero-byte body reaches drf_reorder_body as {} (DRF's
    # JSON parser result) instead of a missing-field error.
    payload: Annotated[
        list[ReorderListItemsInputRequest],
        BeforeValidator(drf_reorder_body),
        Body(default_factory=dict, validate_default=True),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],  # requestBody required restored via openapi_extra below
) -> ReadingListDetail:
    """
    Reorder items in a reading list.
    Expects a list of {id: uuid, position: number} objects.
    """
    user = _user(request)
    entries = [(entry.id, entry.position) for entry in payload]
    reading_list = reorder_list_items(user, list_id, entries)
    return _detail(reading_list, user, request)


@router.get(
    "reading-lists/{uuid:list_id}/collaborators/",
    response=list[ReadingListCollaborator],
    operation_id="reading_lists_collaborators_list",
    url_name="manage_collaborators",
    tags=["reading-lists"],
)
def list_collaborators(
    request: HttpRequest, list_id: UUID
) -> list[ReadingListCollaborator]:
    """
    List collaborators (any user with read access) or add one (owner only).
    """
    return [
        _collaborator(row, request)
        for row in collaborators_for_viewer(_user(request), list_id)
    ]


@router.post(
    "reading-lists/{uuid:list_id}/collaborators/",
    response={200: ReadingListCollaborator, 201: ReadingListCollaborator},
    operation_id="reading_lists_collaborators_create",
    url_name="manage_collaborators",
    tags=["reading-lists"],
)
def add_collaborator_view(
    request: HttpRequest,
    list_id: UUID,
    # Optional body (spectacular published no `required`): an absent
    # body reaches the same object-level check as {} did under DRF.
    payload: Annotated[
        AddCollaboratorInputRequest,
        Body(default_factory=AddCollaboratorInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> tuple[int, ReadingListCollaborator]:
    """
    List collaborators (any user with read access) or add one (owner only).
    """
    _reject_non_object_body(request)
    collaborator, created = add_collaborator(
        _user(request),
        list_id,
        user_id=payload.user_id,
        username=payload.username,
        role=payload.role.value,
    )
    return (201 if created else 200), _collaborator(collaborator, request)


@router.put(
    "reading-lists/{uuid:list_id}/collaborators/{uuid:collaborator_id}/",
    response=ReadingListCollaborator,
    operation_id="reading_lists_collaborators_update",
    url_name="collaborator_detail",
    tags=["reading-lists"],
)
def update_collaborator_view(
    request: HttpRequest,
    list_id: UUID,
    collaborator_id: UUID,
    payload: UpdateCollaboratorInputRequest,
) -> ReadingListCollaborator:
    """
    Change a collaborator's role or remove them. Owner only.
    """
    _reject_non_object_body(request)
    collaborator = update_collaborator(
        _user(request), list_id, collaborator_id, payload.role.value
    )
    return _collaborator(collaborator, request)


@router.delete(
    "reading-lists/{uuid:list_id}/collaborators/{uuid:collaborator_id}/",
    response={204: None},
    operation_id="reading_lists_collaborators_destroy",
    url_name="collaborator_detail",
    tags=["reading-lists"],
)
def delete_collaborator_view(
    request: HttpRequest, list_id: UUID, collaborator_id: UUID
) -> tuple[int, None]:
    """
    Change a collaborator's role or remove them. Owner only.
    """
    delete_collaborator(_user(request), list_id, collaborator_id)
    return 204, None
