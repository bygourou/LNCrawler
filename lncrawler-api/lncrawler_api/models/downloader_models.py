import logging
import uuid
from typing import Any, ClassVar

from django.conf import settings
from django.db import models
from django.utils import timezone

logger = logging.getLogger("lncrawler_api")


class Job(models.Model):
    """Model to store the state of a downloader job"""

    # Job status choices
    STATUS_CREATED = "created"
    STATUS_SEARCHING = "searching"
    STATUS_SEARCH_COMPLETED = "search_completed"
    STATUS_DOWNLOADING = "downloading"
    STATUS_DOWNLOAD_COMPLETED = "download_completed"
    STATUS_FAILED = "failed"

    # A job in one of these states runs no more, so it holds no lease.
    TERMINAL_STATUSES = (
        STATUS_FAILED,
        STATUS_DOWNLOAD_COMPLETED,
        STATUS_SEARCH_COMPLETED,
    )

    STATUS_CHOICES: ClassVar[list[tuple[Any, str]]] = [
        (STATUS_CREATED, "Created"),
        (STATUS_SEARCHING, "Searching"),
        (STATUS_SEARCH_COMPLETED, "Search Completed"),
        (STATUS_DOWNLOADING, "Downloading"),
        (STATUS_DOWNLOAD_COMPLETED, "Download Completed"),
        (STATUS_FAILED, "Failed"),
    ]

    # Job type choices
    JOB_TYPE_SEARCH = "search"
    JOB_TYPE_DOWNLOAD = "download"
    JOB_TYPE_EPUB = "epub"
    JOB_TYPE_VERIFY = "verify"

    JOB_TYPE_CHOICES: ClassVar[list[tuple[Any, str]]] = [
        (JOB_TYPE_SEARCH, "Search"),
        (JOB_TYPE_DOWNLOAD, "Download"),
        (JOB_TYPE_EPUB, "EPUB"),
        (JOB_TYPE_VERIFY, "Verify"),
    ]

    # Primary fields
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_CREATED
    )
    job_type = models.CharField(
        max_length=20, choices=JOB_TYPE_CHOICES, default=JOB_TYPE_SEARCH
    )
    query = models.CharField(max_length=255, blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    target_url = models.CharField(max_length=2048, blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Who started the job, when the request was authenticated. Kept so a novel
    # imported by this job can be attributed to its submitter.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="download_jobs",
    )

    # Timestamps
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    # Tracking progress
    progress = models.IntegerField(default=0)
    total_items = models.IntegerField(default=0)
    progress_unit = models.CharField(max_length=20, default="chapters")

    # Storing results and state
    search_results = models.JSONField(default=dict, blank=True, null=True)
    selected_novel = models.JSONField(default=dict, blank=True, null=True)
    output_path = models.CharField(max_length=512, blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    output_files = models.JSONField(default=list, blank=True, null=True)
    output_slug = models.CharField(max_length=512, blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Import information
    import_message = models.TextField(blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Error information
    error_message = models.TextField(blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Number of times a crashed/stale job has been requeued for another attempt. A lease-reap
    # does not spend this budget: only a non-zero exit of the job process does.
    retry_count = models.PositiveIntegerField(default=0)

    # A running job is held by a lease, not by its status. CLAIM_SQL sets it, the job
    # process renews it every minute, and a job whose lease has expired is requeued.
    lease_until = models.DateTimeField(null=True, blank=True)

    # Bumped by CLAIM_SQL at every claim. The job process fences its writes on the attempt it
    # was claimed with, so a zombie left behind by a lease-reap cannot clobber the live attempt.
    attempt = models.PositiveIntegerField(default=0)

    # The site a download job fetches from: normalize_source_name(netloc of
    # target_url). It is set at job creation and backfilled for the queued and running
    # rows; the claim rule keeps one running download job per host. NULL for search
    # and epub jobs, which do not fetch from a site.
    host = models.CharField(max_length=255, blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # The novel this crawl writes into, set as soon as the crawl knows it. The folder
    # guard reads it: a novel with an active crawl cannot have its folder moved.
    novel = models.ForeignKey(
        "lncrawler_api.Novel",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="crawl_jobs",
    )

    # The attempt this process was claimed with, set by the job process (see Job.save_fenced).
    # Not a column: it is this process's claim, not state of the row. On a fenced instance
    # (fence_attempt is set), ATTEMPT holds that claim rather than the row's value, so the
    # instance must be written through save_fenced(): a plain save() would write the old
    # attempt back over the live one and lock that process out.
    fence_attempt: int | None = None

    class Meta:
        # The crawler supervisor claims the oldest queued job on every poll;
        # a partial index keeps that scan cheap as the job table grows.
        indexes: ClassVar[list[Any]] = [
            models.Index(
                fields=["status", "created_at"],
                name="job_claim_idx",
                condition=models.Q(status="created"),
            ),
            # Built concurrently before the window: the claim looks up the running
            # download jobs of a host, and a folder guard asks which host a job is on.
            models.Index(fields=["host"], name="job_host_idx"),
        ]
        # At most one active EPUB build per key (stored in `query`).
        constraints: ClassVar[list[Any]] = [
            models.UniqueConstraint(
                fields=["query"],
                condition=models.Q(
                    job_type__in=["epub"], status__in=["created", "downloading"]
                ),
                name="job_unique_active_build",
            ),
        ]

    def __str__(self) -> str:
        return f"Job {self.id} - {self.get_status_display()}"

    def get_progress_percentage(self) -> int:
        """Calculate the progress percentage"""
        if self.total_items <= 0:
            return 0
        return min(100, int((self.progress / self.total_items) * 100))

    def update_search_results(self, results: Any) -> None:
        """Update the search results JSON field"""
        self.search_results = results
        self.save_fenced(["search_results", "updated_at"])

    def update_status(self, status: str, error_message: str | None = None) -> None:
        """Update the job status and optionally set error message"""
        logger.info(f"Updating job {self.id} status to {status}")
        self.status = status
        if error_message:
            self.error_message = error_message
        update_fields = ["status", "error_message", "updated_at"]
        if status in self.TERMINAL_STATUSES:
            # The lease only says "a live process is running this job". A finished job
            # releases it at once, so it does not hold a folder move for the next five minutes.
            self.lease_until = None
            update_fields.append("lease_until")
        self.save_fenced(update_fields)

    def update_progress(
        self, progress: int, total_items: int | None = None, unit: str | None = None
    ) -> None:
        """Update the job progress"""
        self.progress = progress
        update_fields = ["progress", "updated_at"]
        if total_items is not None:
            self.total_items = total_items
            update_fields.append("total_items")
        if unit is not None:
            self.progress_unit = unit
            update_fields.append("progress_unit")

        self.save_fenced(update_fields)

    def save_fenced(self, update_fields: list[str]) -> bool:
        """Save ``update_fields``, dropping the write when this attempt no longer owns the job.

        ``Job.fence_attempt`` is set by the job process to the attempt the supervisor claimed it
        with. A job whose lease was reclaimed is running again as a newer attempt: the older
        process (a zombie resuming after a machine freeze) must not write to the row any more.
        Writes without a fence (admin, API) save as before.
        """
        attempt = self.fence_attempt
        if attempt is None:
            self.save(update_fields=update_fields)
            return True
        if "updated_at" in update_fields:
            # auto_now is applied by save(), which the fenced update bypasses.
            self.updated_at = timezone.now()
        # A relation is written through its column (`job.novel` -> `novel_id`).
        values = {
            f"{field}_id" if self._meta.get_field(field).is_relation else field: (
                getattr(self, f"{field}_id")
                if self._meta.get_field(field).is_relation
                else getattr(self, field)
            )
            for field in update_fields
        }
        written = (
            type(self).objects.filter(pk=self.pk, attempt=attempt).update(**values)
        )
        if not written:
            logger.warning(
                "Job %s attempt %s no longer owns the job; dropped its %s write",
                self.pk,
                attempt,
                ", ".join(update_fields),
            )
        return bool(written)

    def update_download_results(
        self, output_path: str | None, output_files: Any
    ) -> None:
        """Update the download results"""
        self.output_path = output_path
        self.output_files = output_files
        self.save_fenced(["output_path", "output_files", "updated_at"])

    def to_dict(self) -> dict[str, Any]:
        """Convert job to dictionary with formatted fields"""
        result = {
            "id": str(self.id),
            "status": self.status,
            "status_display": self.get_status_display(),
            "job_type": self.job_type,
            "query": self.query,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "progress": self.progress,
            "total_items": self.total_items,
            "progress_unit": self.progress_unit,
            "progress_percentage": self.get_progress_percentage(),
            "search_results": self.search_results,
            "selected_novel": self.selected_novel,
            "output_path": self.output_path,
            "output_files": self.output_files,
            "error_message": self.error_message,
        }

        # Include import_message if it exists
        if self.import_message:
            result["import_message"] = self.import_message

        return result
