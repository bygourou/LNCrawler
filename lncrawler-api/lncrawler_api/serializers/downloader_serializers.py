from typing import Any, ClassVar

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


class JobSerializer(serializers.ModelSerializer[Job]):
    """A downloader job: the resource every job endpoint returns."""

    status_display = serializers.SerializerMethodField()
    progress_percentage = serializers.SerializerMethodField()

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Job
        fields: ClassVar[list[str]] = [
            "id",
            "status",
            "status_display",
            "job_type",
            "query",
            "created_at",
            "updated_at",
            "progress",
            "total_items",
            "progress_unit",
            "progress_percentage",
            "search_results",
            "selected_novel",
            "output_path",
            "output_files",
            "error_message",
            "import_message",
        ]

    def get_status_display(self, obj: Job) -> str:
        return obj.get_status_display()

    def get_progress_percentage(self, obj: Job) -> int:
        return obj.get_progress_percentage()


class SearchStatusSerializer(JobSerializer):
    """Progress of a search job: the job shape plus its search counters."""

    search_completed = serializers.SerializerMethodField()
    has_results = serializers.SerializerMethodField()
    result_count = serializers.SerializerMethodField()
    error = serializers.CharField(
        source="error_message", allow_null=True, read_only=True
    )

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Job
        fields: ClassVar[list[str]] = [
            "status",
            "status_display",
            "query",
            "search_completed",
            "progress",
            "total_items",
            "progress_percentage",
            "has_results",
            "result_count",
            "error",
        ]

    def get_search_completed(self, obj: Job) -> bool:
        return obj.status == Job.STATUS_SEARCH_COMPLETED

    def get_has_results(self, obj: Job) -> bool:
        return obj.search_results is not None and len(obj.search_results) > 0

    def get_result_count(self, obj: Job) -> int:
        return sum(
            len(novel.get("sources") or [])
            for novel in (obj.search_results or {}).get("results") or []
        )


class SearchResultsSerializer(serializers.Serializer[Any]):
    """Results of a search job; the groups are the crawler's stored JSON snapshot."""

    results = serializers.JSONField()
    is_partial = serializers.BooleanField()


class DownloadStatusSerializer(JobSerializer):
    """Progress of a download job: the job shape plus completion counters."""

    job_status = serializers.CharField(source="status", read_only=True)
    total_chapters = serializers.IntegerField(source="total_items", read_only=True)
    download_completed = serializers.SerializerMethodField()

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Job
        fields: ClassVar[list[str]] = [
            "job_status",
            "status_display",
            "download_completed",
            "progress",
            "total_chapters",
            "total_items",
            "progress_unit",
            "progress_percentage",
            "selected_novel",
        ]

    def get_download_completed(self, obj: Job) -> bool:
        return obj.status == Job.STATUS_DOWNLOAD_COMPLETED


class DownloadResultsSerializer(serializers.Serializer[Any]):
    """Outcome of a finished download, as built by ``DownloaderService.get_download_results``."""

    output_path = serializers.CharField(allow_null=True)
    output_files = serializers.JSONField(allow_null=True)
    selected_novel = serializers.JSONField(allow_null=True)
    output_slug = serializers.CharField(allow_null=True)
    import_message = serializers.CharField(allow_null=True, required=False)
