"""Endpoints for importing a NovelUpdates XML reading-list export.

Two phases, because matching is interactive:

1. ``parse``  : upload the XML, parse it and return each entry with either a
   matched novel or fuzzy candidates. Writes nothing.
2. ``apply``  : submit the user's resolved entries; creates library bookmarks
   (grouped into folders named after the NU lists) and best-effort progress.
"""

from typing import cast
from uuid import UUID

from django.db import transaction
from django.db.models import Max
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from api_project.schema import extend_schema
from auth_app.models import CustomUser
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.models.sources_models import Chapter, Volume
from lncrawler_api.models.users_models import (
    LibraryFolder,
    NovelBookmark,
    ReadingHistory,
)
from lncrawler_api.serializers.import_serializers import (
    ApplyNovelUpdatesImportInputSerializer,
    NuImportApplyOutputSerializer,
    NuImportParseOutputSerializer,
    ParseNovelUpdatesImportInputSerializer,
)
from lncrawler_api.services.novelupdates_import_service import (
    folder_name_for,
    match_entries,
    parse_nu_export,
)
from lncrawler_api.services.reading_history import set_reading_position
from lncrawler_api.utils.query_helpers import novel_queryset


@extend_schema(
    request={"multipart/form-data": ParseNovelUpdatesImportInputSerializer},
    responses={200: NuImportParseOutputSerializer},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def parse_novelupdates_import(request: Request) -> Response:
    """Parse an uploaded NU export and return entries with match candidates."""
    input_serializer = ParseNovelUpdatesImportInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)
    upload = input_serializer.validated_data["file"]

    entries = parse_nu_export(upload.read())

    match_entries(entries)

    novel_ids = set()
    for entry in entries:
        if entry["novel"] is not None:
            novel_ids.add(entry["novel"].id)
        novel_ids.update(candidate.id for candidate in entry["candidates"])

    novels = novel_queryset(
        Novel.objects.filter(id__in=novel_ids),
        request.user,
    )
    by_id = {str(novel.id): novel for novel in novels}

    payload = []
    for entry in entries:
        payload.append(
            {
                "index": entry["index"],
                "title": entry["title"],
                "list_name": entry["list_name"],
                "folder": folder_name_for(entry["list_name"]),
                "volume": entry["volume"],
                "chapter": entry["chapter"],
                "status": entry["status"],
                "novel": by_id.get(str(entry["novel"].id)) if entry["novel"] else None,
                "candidates": [by_id[str(n.id)] for n in entry["candidates"]],
            }
        )

    serializer = NuImportParseOutputSerializer(
        {"count": len(payload), "entries": payload},
        context={"request": request, "novel_data_cache": {}},
    )
    return Response(serializer.data)


def _resolve_chapter(novel: Novel, chapter_id: int, volume_id: int) -> Chapter | None:
    """Best-effort local Chapter for an NU progress marker, or ``None``."""
    if chapter_id > 0:
        chapter = (
            Chapter.objects.filter(
                novel_from_source__novel=novel, chapter_id=chapter_id
            )
            .order_by("novel_from_source_id")
            .first()
        )
        if chapter is not None:
            return chapter

    if volume_id > 0:
        target = (
            Volume.objects.filter(novel_from_source__novel=novel, volume_id=volume_id)
            .exclude(start_chapter__isnull=True)
            .order_by("novel_from_source_id")
            .values_list("start_chapter", flat=True)
            .first()
        )
        if target is None:
            target = (
                Chapter.objects.filter(novel_from_source__novel=novel, volume=volume_id)
                .order_by("chapter_id")
                .values_list("chapter_id", flat=True)
                .first()
            )
        if target is not None:
            return (
                Chapter.objects.filter(
                    novel_from_source__novel=novel, chapter_id=target
                )
                .order_by("novel_from_source_id")
                .first()
            )
    return None


@extend_schema(
    request=ApplyNovelUpdatesImportInputSerializer,
    responses={200: NuImportApplyOutputSerializer},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def apply_novelupdates_import(request: Request) -> Response:
    """Create bookmarks/folders/progress from the user's resolved entries."""
    input_serializer = ApplyNovelUpdatesImportInputSerializer(data=request.data)
    input_serializer.is_valid(raise_exception=True)
    entries = input_serializer.validated_data["entries"]

    wanted_ids: set[UUID] = {item["novel_id"] for item in entries}
    novels = {str(n.id): n for n in Novel.objects.filter(id__in=wanted_ids)}

    counters: dict[str, int] = {
        "bookmarked": 0,
        "already_bookmarked": 0,
        "skipped": 0,
        "progress_set": 0,
        "folders_created": 0,
    }

    with transaction.atomic():
        max_position = NovelBookmark.objects.filter(
            user=cast(CustomUser, request.user)
        ).aggregate(max_position=Max("position"))["max_position"]
        # ponytail: position is read once then handed out; concurrent applies by
        # the same user can duplicate positions (ordering only). Lock if it matters.
        next_position = int(max_position + 1) if max_position is not None else 0

        folders: dict[str, LibraryFolder] = {}
        for item in entries:
            novel = novels.get(str(item["novel_id"]))
            if novel is None:
                counters["skipped"] += 1
                continue

            folder = None
            folder_name = item["folder"].strip()
            if folder_name:
                folder = folders.get(folder_name)
                if folder is None:
                    folder, created = LibraryFolder.objects.get_or_create(
                        user=cast(CustomUser, request.user), name=folder_name
                    )
                    if created:
                        counters["folders_created"] += 1
                    folders[folder_name] = folder

            _, created = NovelBookmark.objects.get_or_create(
                user=cast(CustomUser, request.user),
                novel=novel,
                defaults={"position": next_position, "folder": folder},
            )
            if created:
                next_position += 1
                counters["bookmarked"] += 1
            else:
                counters["already_bookmarked"] += 1

            chapter_id = item["chapter"]
            volume_id = item["volume"]
            if chapter_id or volume_id:
                chapter = _resolve_chapter(novel, chapter_id, volume_id)
                if chapter is not None:
                    # Best-effort: never move a user's progress backwards. Only a row that changed counts.
                    before = (
                        ReadingHistory.objects.filter(
                            user=cast(CustomUser, request.user), novel=novel
                        )
                        .values_list("current_chapter_id", "position")
                        .first()
                    )
                    row = set_reading_position(
                        cast(CustomUser, request.user),
                        novel,
                        chapter.novel_from_source,
                        chapter,
                        1,
                        forward_only=True,
                    )
                    if (row.current_chapter_id, row.position) != before:
                        counters["progress_set"] += 1

    return Response(NuImportApplyOutputSerializer(counters).data)
