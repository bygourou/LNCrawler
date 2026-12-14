from typing import Any

from django.core.files.uploadedfile import UploadedFile
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from lncrawler_api.models.novels_models import Novel
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.services.novelupdates_import_service import MAX_UPLOAD_BYTES


class ParseNovelUpdatesImportInputSerializer(serializers.Serializer[Any]):
    file = serializers.FileField()

    def validate_file(self, value: UploadedFile[Any]) -> UploadedFile[Any]:
        if (value.size or 0) > MAX_UPLOAD_BYTES:
            raise serializers.ValidationError(
                f"The uploaded file is too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB)."
            )
        return value


class ApplyNovelUpdatesImportEntrySerializer(serializers.Serializer[Any]):
    novel_id = serializers.UUIDField()
    folder = serializers.CharField(
        required=False, default="", allow_blank=True, max_length=255
    )
    volume = serializers.IntegerField(
        required=False, default=0, min_value=0, max_value=2**31 - 1
    )
    chapter = serializers.IntegerField(
        required=False, default=0, min_value=0, max_value=2**31 - 1
    )


class ApplyNovelUpdatesImportInputSerializer(serializers.Serializer[Any]):
    entries = serializers.ListField(
        child=ApplyNovelUpdatesImportEntrySerializer(), required=True
    )


class NuImportEntryOutputSerializer(serializers.Serializer[Any]):
    """One parsed NU entry with its matched novel and/or fuzzy candidates.

    A novel shared by several entries (as matched novel or candidate) is
    serialized once: the view passes a ``novel_data_cache`` dict in the
    context and later occurrences reuse the first payload.
    """

    index = serializers.IntegerField(read_only=True)
    title = serializers.CharField(read_only=True)
    list_name = serializers.CharField(read_only=True)
    folder = serializers.CharField(read_only=True)
    volume = serializers.IntegerField(read_only=True)
    chapter = serializers.IntegerField(read_only=True)
    status = serializers.CharField(read_only=True)
    novel = serializers.SerializerMethodField(allow_null=True)
    candidates = serializers.SerializerMethodField()

    def _novel_data(self, novel: Novel) -> Any:
        cache: dict[str, Any] | None = self.context.get("novel_data_cache")
        key = str(novel.pk)
        if cache is not None and key in cache:
            return cache[key]
        data = NovelSerializer(novel, context=self.context).data
        if cache is not None:
            cache[key] = data
        return data

    @extend_schema_field(NovelSerializer)
    def get_novel(self, obj: dict[str, Any]) -> ReturnDict[str, Any] | None:
        novel = obj.get("novel")
        return self._novel_data(novel) if novel is not None else None

    @extend_schema_field(NovelSerializer(many=True))
    def get_candidates(self, obj: dict[str, Any]) -> list[ReturnDict[str, Any]]:
        return [self._novel_data(novel) for novel in obj.get("candidates") or []]


class NuImportParseOutputSerializer(serializers.Serializer[Any]):
    count = serializers.IntegerField(read_only=True)
    entries = NuImportEntryOutputSerializer(many=True, read_only=True)


class NuImportApplyOutputSerializer(serializers.Serializer[Any]):
    """Counters for an applied NU import."""

    bookmarked = serializers.IntegerField(read_only=True)
    already_bookmarked = serializers.IntegerField(read_only=True)
    skipped = serializers.IntegerField(read_only=True)
    progress_set = serializers.IntegerField(read_only=True)
    folders_created = serializers.IntegerField(read_only=True)
