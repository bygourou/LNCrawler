from typing import Any, ClassVar

from rest_framework import serializers

from lncrawler_api.models.downloader_models import Job


class SearchSourceSerializer(serializers.Serializer[Any]):
    """One source entry of a search-results group (the crawler's stored snapshot)."""

    index = serializers.IntegerField(read_only=True)
    url = serializers.CharField(read_only=True)
    info = serializers.CharField(required=False)
    cover = serializers.CharField(required=False)
    # Set by the service on the copy it returns, never on the stored snapshot.
    added = serializers.BooleanField(required=False)


class SearchResultGroupSerializer(serializers.Serializer[Any]):
    """One novel group of a search job's results, with its source entries."""

    index = serializers.IntegerField(read_only=True)
    title = serializers.CharField(read_only=True)
    sources = SearchSourceSerializer(many=True, read_only=True)


class JobSearchResultsSerializer(serializers.Serializer[Any]):
    """The JSON snapshot stored on ``Job.search_results``.

    Its keys depend on the job type: a search snapshot carries ``results``
    (and ``partial`` while running) or ``direct_novel``/``novel_url`` for a
    direct URL; a verify sweep carries its verdict and scorecard path.
    Every field is therefore optional.
    """

    status = serializers.CharField(required=False)
    results = SearchResultGroupSerializer(many=True, required=False)
    partial = serializers.BooleanField(required=False)  # type: ignore[assignment]  # ty: ignore[invalid-assignment] -- the snapshot key is literally "partial"; it shadows BaseSerializer.partial (a bool) but DRF only reads it through fields
    direct_novel = serializers.BooleanField(required=False)
    novel_url = serializers.CharField(required=False)
    source_key = serializers.CharField(required=False)
    sweep_date = serializers.CharField(required=False)
    scorecard_path = serializers.CharField(required=False)
    verdict = serializers.CharField(required=False)


class SelectedNovelSerializer(serializers.Serializer[Any]):
    """The novel a download job picked, as stored on ``Job.selected_novel``.

    ``folder`` is only added once the output path has been chosen, so it is
    optional; the rest are written together."""

    title = serializers.CharField(read_only=True)
    volumes = serializers.IntegerField(read_only=True)
    chapters = serializers.IntegerField(read_only=True)
    url = serializers.CharField(read_only=True)
    folder = serializers.CharField(required=False)


class JobSerializer(serializers.ModelSerializer[Job]):
    """A downloader job: the resource every job endpoint returns."""

    status_display = serializers.SerializerMethodField()
    progress_percentage = serializers.SerializerMethodField()
    search_results = JobSearchResultsSerializer(read_only=True, allow_null=True)
    selected_novel = SelectedNovelSerializer(read_only=True, allow_null=True)
    output_files = serializers.ListField(
        child=serializers.CharField(read_only=True), read_only=True, allow_null=True
    )
    # Model fields with defaults: always sent, so the schema marks them required.
    status = serializers.ChoiceField(choices=Job.STATUS_CHOICES, read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    progress = serializers.IntegerField(read_only=True)
    total_items = serializers.IntegerField(read_only=True)
    progress_unit = serializers.CharField(read_only=True)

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
