"""NovelUpdates import (parse an NU export, then apply it) as Ninja.

Ported wholesale from DRF (``views/import_views.py`` +
``serializers/import_serializers.py``) so no part of the flow is split
across frameworks. Operation ids, tags, url names, descriptions,
response shapes and error bodies are pinned to the DRF originals.
Both operations are protected (the NinjaAPI default), exactly like
DRF's ``IsAuthenticated``. Parsing/matching and the apply mutation
live in ``lncrawler_api.services.novelupdates_import_service``.

Parse takes a native Ninja ``File`` parameter for its multipart
body (what the frontend sends), so the upload streams through
Django's upload handlers instead of being read whole by Ninja's
body check (which trips ``DATA_UPLOAD_MAX_MEMORY_SIZE`` over
2.5 MB); its published request body stays the named multipart-only
component via the ``__ninja_multipart_schema__`` marker honoured in
``api_project.ninja_api``. DRF's other default parsers (form, JSON)
are replayed by hand in the router. The file checks replay DRF's
``FileField`` pipeline (missing / not-a-file / empty / oversized)
with its exact texts before any content is read; the upload is
only read into memory (capped at ``MAX_UPLOAD_BYTES``) for the XML
parse, as the DRF view did.

Apply is JSON-only (the form/multipart media types DRF also declared
are dropped, as in the earlier ports). Its body schema is
runtime-optional so the router can replay DRF's top-level messages
for a missing ``entries`` field and for non-object bodies.
"""

import json
from typing import Annotated, Any, cast

from django.core.files.uploadedfile import UploadedFile as DjangoUploadedFile
from django.http import HttpRequest
from ninja import File, Router, UploadedFile
from rest_framework.exceptions import UnsupportedMediaType
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import request_user
from auth_app.models import CustomUser
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.schemas.imports import (
    ApplyNovelUpdatesImportInputRequest,
    NuImportApplyOutput,
    NuImportEntryOutput,
    NuImportParseOutput,
    ParseNovelUpdatesImportInputRequest,
)
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.services.novelupdates_import_service import (
    MAX_UPLOAD_BYTES,
    apply_novelupdates_import,
    folder_name_for,
    parse_import,
)
from lncrawler_api.utils.query_helpers import novel_queryset

router = Router()


def _user(request: HttpRequest) -> CustomUser:
    # request_user reads Ninja's auth result (request.auth), not
    # request.user: with token auth, request.user stays anonymous.
    return cast(CustomUser, request_user(request))


class _ViewerRequest:
    """The real request with ``user`` swapped for the serializer viewer.

    ``NovelSerializer`` reads its viewer from ``context["request"]``;
    under token auth ``request.user`` is still anonymous, so swap in
    the authenticated user exactly like the auth router does.
    """

    def __init__(self, request: HttpRequest, user: Any) -> None:
        self._request = request
        self.user = user

    def __getattr__(self, name: str) -> Any:
        return getattr(self._request, name)


def _reject_non_object_body(request: HttpRequest) -> None:
    """DRF's Serializer ``invalid`` error for a non-object JSON body.

    The apply payload schema is runtime-optional, so Ninja falls
    back to its defaults for ``[]``/``"x"``/``123``/``true``/``null``;
    DRF rejected them before validating fields. A blank body keeps the
    defaults (DRF parsed it as ``{}``), malformed JSON never reaches
    here (Ninja parses it up front), and non-JSON bodies (multipart,
    form) simply fail to parse as JSON and keep going.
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


def _file_error(message: str) -> DrfValidationError:
    return DrfValidationError({"file": [message]})


def _validated_upload(
    request: HttpRequest, file: UploadedFile | None
) -> DjangoUploadedFile[Any]:
    """DRF ``FileField`` + ``validate_file``, with its exact messages.

    Multipart is the real path (the ``File`` parameter); form and
    JSON bodies replay DRF's other default parsers: a FileField
    under the form parser saw a urlencoded text value in the data
    mapping but no uploaded file ("not a file", and "no file" when
    no ``file`` field is present at all), while JSON values read
    as "not a file" (``null`` keeps the null message). A present
    body with no Content-Type matched no DRF parser, so it is
    DRF's 415 for ``""``; an empty body parsed as empty data under
    every media type ("no file"). Other media types are DRF's
    415. Malformed JSON raises its decode error, which the shared
    handler renders as ``parse_error``.
    """
    content_type = (request.content_type or "").lower()
    value: DjangoUploadedFile[Any]
    if "multipart/form-data" in content_type:
        if file is None:
            # A text part named ``file`` is present but not a file.
            if "file" in request.POST:
                raise _file_error(
                    "The submitted data was not a file. "
                    "Check the encoding type on the form."
                )
            raise _file_error("No file was submitted.")
        value = file
    elif "application/x-www-form-urlencoded" in content_type:
        if "file" in request.POST:
            # A text value arrived under ``file`` but no file did.
            raise _file_error(
                "The submitted data was not a file. "
                "Check the encoding type on the form."
            )
        raise _file_error("No file was submitted.")
    elif content_type == "":
        # DRF parsed an empty body as empty data whatever the media
        # type; a present body matched no parser, so negotiation
        # 415'd on "" without reading the body. CONTENT_LENGTH is
        # exactly what DRF's stream check used.
        try:
            content_length = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            content_length = 0
        if content_length == 0:
            raise _file_error("No file was submitted.")
        raise UnsupportedMediaType("")
    elif content_type == "application/json" or content_type.endswith("+json"):
        raw = request.body or b""
        if not raw.strip():
            raise _file_error("No file was submitted.")
        parsed = json.loads(raw)
        if parsed is None:
            raise DrfValidationError(
                {"non_field_errors": ["No data provided"]}, code="invalid"
            )
        if not isinstance(parsed, dict):
            message = (
                f"Invalid data. Expected a dictionary, but got {type(parsed).__name__}."
            )
            raise DrfValidationError({"non_field_errors": [message]}, code="invalid")
        if "file" not in parsed:
            raise _file_error("No file was submitted.")
        if parsed["file"] is None:
            raise _file_error("This field may not be null.")
        raise _file_error(
            "The submitted data was not a file. Check the encoding type on the form."
        )
    else:
        raise UnsupportedMediaType(content_type)
    if (value.size or 0) == 0:
        raise _file_error("The submitted file is empty.")
    if (value.size or 0) > MAX_UPLOAD_BYTES:
        raise _file_error(
            f"The uploaded file is too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB)."
        )
    return value


def _novel_card(
    novel: Novel, cache: dict[str, Any], request: HttpRequest, user: CustomUser
) -> Any:
    """The ``NovelSerializer`` card payload, serialized once per novel."""
    key = str(novel.pk)
    if key not in cache:
        cache[key] = NovelSerializer(
            novel,
            context={
                "request": _ViewerRequest(request, user),
                "novel_data_cache": cache,
            },
        ).data
    return cache[key]


@router.post(
    "imports/novelupdates/parse/",
    response={200: NuImportParseOutput},
    operation_id="imports_novelupdates_parse_create",
    url_name="parse_novelupdates_import",
    tags=["imports"],
)
def parse_novelupdates_import(
    request: HttpRequest,
    file: Annotated[UploadedFile | None, File()] = None,  # ty: ignore[not-callable] -- Ninja File() is a FieldInfo factory; ty resolves ninja.File to a generic alias (mypy accepts)
) -> tuple[int, NuImportParseOutput]:
    """Parse an uploaded NU export and return entries with match candidates."""
    upload = _validated_upload(request, file)
    entries = parse_import(upload.read())

    user = _user(request)
    novel_ids = set()
    for entry in entries:
        if entry["novel"] is not None:
            novel_ids.add(entry["novel"].id)
        novel_ids.update(candidate.id for candidate in entry["candidates"])

    novels = novel_queryset(Novel.objects.filter(id__in=novel_ids), user)
    by_id = {str(novel.id): novel for novel in novels}

    # A novel shared by several entries is serialized once (the
    # ``novel_data_cache`` the DRF serializer kept in its context).
    cache: dict[str, Any] = {}
    payload_entries: list[NuImportEntryOutput] = []
    for entry in entries:
        novel = by_id.get(str(entry["novel"].id)) if entry["novel"] else None
        payload_entries.append(
            NuImportEntryOutput(
                index=entry["index"],
                title=entry["title"],
                list_name=entry["list_name"],
                folder=folder_name_for(entry["list_name"]),
                volume=entry["volume"],
                chapter=entry["chapter"],
                status=entry["status"],
                novel=(
                    _novel_card(novel, cache, request, user)
                    if novel is not None
                    else None
                ),
                candidates=[
                    _novel_card(by_id[str(n.id)], cache, request, user)
                    for n in entry["candidates"]
                ],
            )
        )
    return 200, NuImportParseOutput(count=len(payload_entries), entries=payload_entries)


# Publish the named multipart component for this operation (see
# ``api_project.ninja_api``); the ``File`` parameter above is what
# actually carries the upload at runtime.
parse_novelupdates_import.__ninja_multipart_schema__ = (  # type: ignore[attr-defined]  # ty: ignore[missing-attribute] -- marker attribute read by api_project.ninja_api
    ParseNovelUpdatesImportInputRequest
)


@router.post(
    "imports/novelupdates/apply/",
    response={200: NuImportApplyOutput},
    operation_id="imports_novelupdates_apply_create",
    url_name="apply_novelupdates_import",
    tags=["imports"],
)
def apply_novelupdates_import_view(
    request: HttpRequest,
    payload: ApplyNovelUpdatesImportInputRequest,
) -> tuple[int, NuImportApplyOutput]:
    """Create bookmarks/folders/progress from the user's resolved entries."""
    _reject_non_object_body(request)
    if "entries" not in payload.model_fields_set:
        raise DrfValidationError({"entries": ["This field is required."]})
    entries = [
        {
            "novel_id": entry.novel_id,
            "folder": entry.folder,
            "volume": entry.volume,
            "chapter": entry.chapter,
        }
        for entry in payload.entries or []
    ]
    counters = apply_novelupdates_import(_user(request), entries)
    return 200, NuImportApplyOutput(**counters)
