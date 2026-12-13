from typing import Any

from rest_framework import serializers

from lncrawler_api.models.downloader_models import Job


class StartSearchInputSerializer(serializers.Serializer[Any]):
    query = serializers.CharField(required=True, trim_whitespace=False)

    def validate_query(self, value: str) -> str:
        if len(value.strip()) < 3:
            raise serializers.ValidationError(
                "Query must be at least 3 characters long"
            )
        return value


class StartDownloadInputSerializer(serializers.Serializer[Any]):
    novel_index = serializers.IntegerField(required=False, default=0)
    source_index = serializers.IntegerField(required=False, default=0)
    novel_url = serializers.CharField(
        required=False, allow_blank=True, trim_whitespace=False
    )


class StartDirectDownloadInputSerializer(serializers.Serializer[Any]):
    novel_url = serializers.CharField(required=True, trim_whitespace=False)

    def validate_novel_url(self, value: str) -> str:
        if not value.startswith("http"):
            raise serializers.ValidationError(
                "Valid URL is required (must start with http)"
            )
        return value


class ListJobsQuerySerializer(serializers.Serializer[Any]):
    job_type = serializers.ChoiceField(choices=Job.JOB_TYPE_CHOICES, required=False)
    active = serializers.BooleanField(required=False, default=False)
