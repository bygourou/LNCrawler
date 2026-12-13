from typing import Any

from django.core.files.uploadedfile import UploadedFile
from rest_framework import serializers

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
