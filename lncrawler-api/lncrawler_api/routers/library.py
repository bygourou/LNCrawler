"""Library, reading history and reader settings as Django Ninja operations.

The twelve library/history/settings operations move wholesale from
DRF (``views/users_views.py``) so no part of these resources is split
across frameworks; the four library-folder operations already live
in ``routers/library_folders.py``. Operation ids, tags, url names,
descriptions, response shapes and error bodies are pinned to the DRF
originals; see ``api_project.ninja_api`` for the shared auth/error
glue and ``lncrawler_api.pagination`` for the shared envelope. The
logic lives in ``services.library`` and ``services.reading_history``;
the novel payloads in the library and history lists still come from
the DRF ``NovelSerializer`` (library/card profiles), carried by the
pass-through stubs in ``schemas.library``.

``page``/``page_size`` and the ``LibraryQuery`` params are declared
for the schema only (see ``paginate_items``): Ninja must not validate
them, or pydantic would rewrite the strict 400 texts the shared
paginator and the old ``LibraryQuerySerializer`` own.
"""

import json
from typing import Annotated, Any, cast
from uuid import UUID

from django.http import HttpRequest
from ninja import Body, Router
from pydantic import BeforeValidator
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import request_user
from auth_app.models import CustomUser
from lncrawler_api.models.users_models import NovelBookmark as NovelBookmarkModel
from lncrawler_api.models.users_models import (
    ReaderSettingsSlot as ReaderSettingsSlotModel,
)
from lncrawler_api.pagination import Page, paginate_items
from lncrawler_api.schemas.auth import NovelCard, ReadingHistoryDetail
from lncrawler_api.schemas.library import (
    NovelBookmark,
    NovelLibrary,
    NovelLibraryPage,
    PatchedUpdateLibraryItemInputRequest,
    ReaderSettingsSlot,
    ReaderSettingsSlotSummary,
    ReaderSettingsWriteRequest,
    ReadingHistoryListItemCard,
    ReadingHistoryListItemCardPage,
    ReorderLibraryItemInputRequest,
    SaveReadingPositionInputRequest,
    SlotEnum,
    UpdateLibraryItemInputRequest,
    drf_reorder_body,
)
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingHistorySerializer,
)
from lncrawler_api.serializers.users_serializers import (
    ReadingHistoryListItemSerializer,
)
from lncrawler_api.services.library import (
    add_bookmark,
    check_reader_slot,
    get_owned_bookmark,
    get_reader_settings_slot,
    library_page_data,
    list_reader_slots,
    parse_library_query,
    remove_bookmark,
    reorder_library,
    save_reader_settings,
    update_library_item,
    validate_library_item_body,
    validate_reader_settings_body,
)
from lncrawler_api.services.reading_history import (
    delete_history,
    history_queryset,
    save_reading_position,
)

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

# The old LibraryQuerySerializer parameters, exactly as spectacular
# published them (folder/search/sort defaults, languages as an array).
_LIBRARY_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "folder",
            "schema": {"type": "string", "minLength": 1, "default": "all"},
        },
        {
            "in": "query",
            "name": "languages",
            "schema": {"type": "array", "items": {"type": "string"}},
        },
        *_PAGE_PARAMETERS["parameters"],
        {
            "in": "query",
            "name": "search",
            "schema": {"type": "string", "default": ""},
        },
        {
            "in": "query",
            "name": "sort",
            "schema": {
                "enum": ["custom", "title", "date_added", "rating"],
                "type": "string",
                "default": "custom",
                "minLength": 1,
            },
            "description": "* `custom` - custom\n* `title` - title\n* `date_added` - date_added\n* `rating` - rating",
        },
    ]
}


def _user(request: HttpRequest) -> CustomUser:
    # request_user reads Ninja's auth result (request.auth), not
    # request.user: with token auth, request.user stays anonymous.
    return cast(CustomUser, request_user(request))


def _reject_non_object_body(request: HttpRequest) -> None:
    """DRF's Serializer ``invalid`` error for a non-object JSON body.

    The item-update, reader-settings and position payloads are
    runtime-lenient, so Ninja silently falls back to the defaults for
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
    """The fields the client actually sent (for the lenient bodies)."""
    return {
        field: getattr(payload, field)
        for field in fields
        if field in payload.model_fields_set
    }


def _bookmark(bookmark: NovelBookmarkModel) -> NovelBookmark:
    return NovelBookmark(
        id=bookmark.id,
        novel=bookmark.novel_id,
        folder=bookmark.folder_id,
        note=bookmark.note,
        position=bookmark.position,
        created_at=bookmark.created_at,
    )


def _folder(folder: Any) -> dict[str, Any]:
    return {
        "id": folder.id,
        "name": folder.name,
        "count": int(getattr(folder, "count", 0) or 0),
    }


@router.get(
    "users/bookmarks/novels/",
    response=NovelLibraryPage,
    operation_id="users_bookmarks_novels_retrieve",
    url_name="list_bookmarked_novels",
    tags=["users"],
    openapi_extra=_LIBRARY_PARAMETERS,
)
def list_bookmarked_novels(request: HttpRequest) -> Page[NovelLibrary]:
    """
    List the authenticated user's library (bookmarks) with folders, custom
    order, notes and the user's own ratings.
    """
    user = _user(request)
    query = parse_library_query(request.GET)
    data = library_page_data(
        user,
        user,
        query,
        show_ratings=True,
        with_progress=True,
        include_recommendations=True,
    )
    page = paginate_items(
        request,
        data.novels,
        page_size=24,
        max_page_size=100,
        unpaginated=data.sort == "custom",
    )
    results = [
        NovelLibrary(
            **NovelSerializer(
                novel,
                profile="library",
                context={
                    "request": request,
                    "show_notes": True,
                    "show_ratings": True,
                },
            ).data
        )
        for novel in page.items
    ]
    recommendations = [
        NovelCard(
            **NovelSerializer(
                novel,
                context={"request": request, "languages": data.languages},
            ).data
        )
        for novel in data.recommendations or []
    ]
    return page.to_page(
        NovelLibraryPage,
        results=results,
        extras={
            "folders": [_folder(folder) for folder in data.folders],
            "sort": data.sort,
            "recommendations": recommendations,
        },
    )


@router.post(
    "users/bookmarks/novels/{slug:novel_slug}/add/",
    response={200: NovelBookmark, 201: NovelBookmark},
    operation_id="users_bookmarks_novels_add_create",
    url_name="add_novel_bookmark",
    tags=["users"],
)
def add_novel_bookmark(
    request: HttpRequest, novel_slug: str
) -> tuple[int, NovelBookmark]:
    """
    Bookmark a novel for the authenticated user.
    """
    bookmark, created = add_bookmark(_user(request), novel_slug)
    return (201 if created else 200), _bookmark(bookmark)


@router.delete(
    "users/bookmarks/novels/{slug:novel_slug}/remove/",
    response={204: None},
    operation_id="users_bookmarks_novels_remove_destroy",
    url_name="remove_novel_bookmark",
    tags=["users"],
)
def remove_novel_bookmark(request: HttpRequest, novel_slug: str) -> tuple[int, None]:
    """
    Remove a novel bookmark for the authenticated user.
    """
    remove_bookmark(_user(request), novel_slug)
    return 204, None


def _update_library_item(
    request: HttpRequest, bookmark_id: UUID, payload: Any
) -> NovelBookmark:
    user = _user(request)
    # DRF order: the bookmark lookup (404) precedes body parsing.
    bookmark = get_owned_bookmark(user, bookmark_id)
    _reject_non_object_body(request)
    fields = validate_library_item_body(_present_fields(payload, ("note", "folder")))
    updated = update_library_item(user, bookmark, fields)
    return _bookmark(updated)


@router.put(
    "users/library/items/{uuid:bookmark_id}/",
    response=NovelBookmark,
    operation_id="users_library_items_update",
    url_name="update_library_item",
    tags=["users"],
)
def update_library_item_view(
    request: HttpRequest,
    bookmark_id: UUID,
    # Optional body (spectacular published no `required`): an absent
    # body is the empty update, as DRF parsed it.
    payload: Annotated[
        UpdateLibraryItemInputRequest,
        Body(default_factory=UpdateLibraryItemInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> NovelBookmark:
    """Update the note and/or folder of one of the user's library items."""
    return _update_library_item(request, bookmark_id, payload)


@router.patch(
    "users/library/items/{uuid:bookmark_id}/",
    response=NovelBookmark,
    operation_id="users_library_items_partial_update",
    url_name="update_library_item",
    tags=["users"],
)
def partial_update_library_item_view(
    request: HttpRequest,
    bookmark_id: UUID,
    # Optional body (spectacular published no `required`): an absent
    # body is the empty update, as DRF parsed it.
    payload: Annotated[
        PatchedUpdateLibraryItemInputRequest,
        Body(default_factory=PatchedUpdateLibraryItemInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> NovelBookmark:
    """Update the note and/or folder of one of the user's library items."""
    return _update_library_item(request, bookmark_id, payload)


@router.post(
    "users/library/reorder/",
    response={204: None},
    operation_id="users_library_reorder_create",
    url_name="reorder_library",
    tags=["users"],
    # The validated empty default above would publish required:false;
    # spectacular required the array body.
    openapi_extra={"requestBody": {"required": True}},
)
def reorder_library_view(
    request: HttpRequest,
    # Body(...) must stay last: Ninja only reads the param source
    # from the final Annotated member. The empty default is validated
    # too, so a zero-byte body reaches drf_reorder_body as {} (DRF's
    # JSON parser result) instead of a missing-field error.
    payload: Annotated[
        list[ReorderLibraryItemInputRequest],
        BeforeValidator(drf_reorder_body),
        Body(default_factory=dict, validate_default=True),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> tuple[int, None]:
    """Persist a global custom order for the user's library items."""
    reorder_library(_user(request), [(e.id, e.position) for e in payload])
    return 204, None


@router.get(
    "users/reader-settings/",
    response=list[ReaderSettingsSlotSummary],
    operation_id="list_reader_settings",
    url_name="list_reader_settings",
    tags=["users"],
)
def list_reader_settings_view(request: HttpRequest) -> list[ReaderSettingsSlotSummary]:
    """
    The device types the user has saved reader settings for, without the settings themselves.
    """
    return [
        ReaderSettingsSlotSummary(
            slot=SlotEnum(slot.slot),
            revision=slot.revision,
            updated_at=slot.updated_at,
        )
        for slot in list_reader_slots(_user(request))
    ]


@router.get(
    "users/reader-settings/{str:slot}/",
    response=ReaderSettingsSlot,
    operation_id="get_reader_settings_slot",
    url_name="reader_settings_slot",
    tags=["users"],
)
def get_reader_settings_slot_view(
    request: HttpRequest, slot: str
) -> ReaderSettingsSlot:
    """
    GET: the saved reader settings for one device type, or 404.
    PUT: saves them. The write must start from the current revision (`base_revision`),
    or from null when nothing is saved yet; otherwise 409 with the current copy,
    so a device can never overwrite settings it has not seen.
    """
    saved = get_reader_settings_slot(_user(request), slot)
    return _reader_slot(saved)


def _reader_slot(saved: ReaderSettingsSlotModel) -> ReaderSettingsSlot:
    return ReaderSettingsSlot(
        slot=SlotEnum(saved.slot),
        data=saved.data,
        schema_version=saved.schema_version,
        revision=saved.revision,
        updated_at=saved.updated_at,
    )


@router.put(
    "users/reader-settings/{str:slot}/",
    response=ReaderSettingsSlot,
    operation_id="update_reader_settings_slot",
    url_name="reader_settings_slot",
    tags=["users"],
    # The lenient default body would publish required:false;
    # spectacular required it.
    openapi_extra={"requestBody": {"required": True}},
)
def update_reader_settings_slot_view(
    request: HttpRequest,
    slot: str,
    payload: Annotated[
        ReaderSettingsWriteRequest,
        Body(default_factory=ReaderSettingsWriteRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> ReaderSettingsSlot:
    """
    GET: the saved reader settings for one device type, or 404.
    PUT: saves them. The write must start from the current revision (`base_revision`),
    or from null when nothing is saved yet; otherwise 409 with the current copy,
    so a device can never overwrite settings it has not seen.
    """
    user = _user(request)
    # DRF order: the unknown-device-type 404 precedes body parsing.
    check_reader_slot(slot)
    _reject_non_object_body(request)
    data, schema_version, base_revision = validate_reader_settings_body(
        _present_fields(payload, ("data", "schema_version", "base_revision"))
    )
    saved = save_reader_settings(user, slot, data, schema_version, base_revision)
    return _reader_slot(saved)


@router.get(
    "users/reading-history/",
    response=ReadingHistoryListItemCardPage,
    operation_id="users_reading_history_retrieve",
    url_name="list_reading_history",
    tags=["users"],
    openapi_extra=_PAGE_PARAMETERS,
)
def list_reading_history_view(
    request: HttpRequest,
) -> Page[ReadingHistoryListItemCard]:
    """
    The authenticated user's reading history, newest first. Any ``?kind=`` value is ignored.
    An item is a novel card with ``kind`` and ``at`` (last read).
    """
    page = paginate_items(
        request, history_queryset(_user(request)), page_size=20, max_page_size=50
    )
    return page.to_page(
        ReadingHistoryListItemCardPage,
        results=[
            ReadingHistoryListItemCard(
                **ReadingHistoryListItemSerializer(
                    row, context={"request": request}
                ).data
            )
            for row in page.items
        ],
    )


@router.delete(
    "users/reading-history/{uuid:history_id}/delete/",
    response={204: None},
    operation_id="users_reading_history_delete_destroy",
    url_name="delete_reading_history",
    tags=["users"],
)
def delete_reading_history_view(
    request: HttpRequest, history_id: UUID
) -> tuple[int, None]:
    """
    Delete a reading history entry for the authenticated user.
    """
    delete_history(_user(request), history_id)
    return 204, None


@router.post(
    "users/reading-history/position/{slug:novel_slug}/{slug:source_slug}/chapter/{int:chapter_number}/",
    response=ReadingHistoryDetail,
    operation_id="users_reading_history_position_chapter_create",
    url_name="save_reading_position",
    tags=["users"],
    # The runtime-optional body would publish required:false;
    # spectacular required it.
    openapi_extra={"requestBody": {"required": True}},
)
def save_reading_position_view(
    request: HttpRequest,
    novel_slug: str,
    source_slug: str,
    chapter_number: int,
    payload: Annotated[
        SaveReadingPositionInputRequest,
        Body(default_factory=SaveReadingPositionInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> ReadingHistoryDetail:
    """
    Save where the authenticated user is in a chapter: ``{"progress": 0 to 1}``, 0 the top and 1 the end.
    This can move back, so a reader may return to an earlier chapter.
    A chapter without content is 409.
    """
    _reject_non_object_body(request)
    if "progress" not in payload.model_fields_set:
        raise DrfValidationError({"progress": ["This field is required."]})
    history = save_reading_position(
        _user(request),
        novel_slug,
        source_slug,
        chapter_number,
        cast(float, payload.progress),
    )
    return ReadingHistoryDetail(
        **ReadingHistorySerializer(
            history, profile="detail", context={"request": request}
        ).data
    )
