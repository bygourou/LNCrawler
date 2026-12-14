"""Library folders (list, create, rename, delete) as Django Ninja operations.

Ported wholesale from DRF (``users_views.library_folders`` /
``library_folder_detail``) so no part of the resource is split across
frameworks. Operation ids, tags, url names, descriptions, response shapes
and error bodies are pinned to the DRF originals; see
``api_project.ninja_api`` for the shared auth/error glue.
"""

from typing import Any, cast
from uuid import UUID

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Router
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import request_user
from auth_app.models import CustomUser
from lncrawler_api.models.users_models import LibraryFolder as LibraryFolderModel
from lncrawler_api.schemas.library_folders import (
    LibraryFolder,
    LibraryFolderInputRequest,
)
from lncrawler_api.utils.query_helpers import adult_allowed
from lncrawler_api.views.users_views import _folder_count_annotation

router = Router()


def _folder_dict(folder: LibraryFolderModel) -> dict[str, Any]:
    return {
        "id": folder.id,
        "name": folder.name,
        "count": int(getattr(folder, "count", 0) or 0),
    }


def _user(request: HttpRequest) -> CustomUser:
    # request_user reads Ninja's auth result (request.auth), not
    # request.user: with token auth, request.user stays anonymous.
    return cast(CustomUser, request_user(request))


def _ensure_name_available(
    user: CustomUser, name: str, *, exclude_pk: UUID | None = None
) -> None:
    """The duplicate-name half of the old ``LibraryFolderInputSerializer``."""
    taken = LibraryFolderModel.objects.filter(user=user, name=name)
    if exclude_pk is not None:
        taken = taken.exclude(pk=exclude_pk)
    if taken.exists():
        raise DrfValidationError({"name": ["A folder with this name already exists."]})


@router.get(
    "users/library/folders/",
    response=list[LibraryFolder],
    operation_id="users_library_folders_list",
    url_name="library_folders",
    tags=["users"],
)
def list_library_folders(request: HttpRequest) -> list[dict[str, Any]]:
    """List or create the authenticated user's library folders."""
    user = _user(request)
    folders = LibraryFolderModel.objects.filter(user=user).annotate(
        count=_folder_count_annotation(adult_allowed(user))
    )
    return [_folder_dict(folder) for folder in folders]


@router.post(
    "users/library/folders/",
    response={201: LibraryFolder},
    operation_id="users_library_folders_create",
    url_name="library_folders",
    tags=["users"],
)
def create_library_folder(
    request: HttpRequest, payload: LibraryFolderInputRequest
) -> tuple[int, dict[str, Any]]:
    """List or create the authenticated user's library folders."""
    user = _user(request)
    _ensure_name_available(user, payload.name)
    folder = LibraryFolderModel.objects.create(user=user, name=payload.name)
    return 201, _folder_dict(folder)


@router.put(
    "users/library/folders/{uuid:folder_id}/",
    response=LibraryFolder,
    operation_id="users_library_folders_update",
    url_name="library_folder_detail",
    tags=["users"],
)
def rename_library_folder(
    request: HttpRequest, folder_id: UUID, payload: LibraryFolderInputRequest
) -> dict[str, Any]:
    """Rename or delete one of the authenticated user's library folders."""
    user = _user(request)
    folder = get_object_or_404(LibraryFolderModel, id=folder_id, user=user)
    _ensure_name_available(user, payload.name, exclude_pk=folder.pk)
    folder.name = payload.name
    folder.save(update_fields=["name"])
    folder = (
        LibraryFolderModel.objects.filter(pk=folder.pk)
        .annotate(count=_folder_count_annotation(adult_allowed(user)))
        .get()
    )
    return _folder_dict(folder)


@router.delete(
    "users/library/folders/{uuid:folder_id}/",
    response={204: None},
    operation_id="users_library_folders_destroy",
    url_name="library_folder_detail",
    tags=["users"],
)
def delete_library_folder(request: HttpRequest, folder_id: UUID) -> tuple[int, None]:
    """Rename or delete one of the authenticated user's library folders."""
    user = _user(request)
    folder = get_object_or_404(LibraryFolderModel, id=folder_id, user=user)
    folder.delete()
    return 204, None
