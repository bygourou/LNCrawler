from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from lncrawler_api.admin._typed import TypedModelAdmin
from lncrawler_api.models import HarvestCandidate, HarvestConfig


@admin.register(HarvestConfig)
class HarvestConfigAdmin(TypedModelAdmin[HarvestConfig]):
    """Singleton controlling the background harvest feeder.

    Start/stop and concurrency live here so no container restart is needed.
    """

    list_display = (
        "enabled",
        "max_concurrent",
        "muted_count",
        "last_harvest_at",
        "updated_at",
    )
    readonly_fields = ("last_harvest_at", "updated_at")
    fields = (
        "enabled",
        "max_concurrent",
        "muted_sources",
        "last_harvest_at",
        "updated_at",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return not HarvestConfig.objects.exists()

    def has_delete_permission(
        self, request: HttpRequest, obj: HarvestConfig | None = None
    ) -> bool:
        return False

    @admin.display(description="Muted sources")
    def muted_count(self, obj: HarvestConfig) -> int:
        return len(obj.muted_sources or [])


@admin.register(HarvestCandidate)
class HarvestCandidateAdmin(TypedModelAdmin[HarvestCandidate]):
    list_display = ("source_name", "title", "status", "job_id", "created_at")
    list_filter = ("status", "source_name")
    search_fields = ("title", "novel_url", "source_name")
    readonly_fields = ("created_at", "updated_at", "job_id")
    actions = ("retry_failed", "mute_sources", "unmute_sources")

    @admin.action(description="Retry selected failed candidates")
    def retry_failed(
        self, request: HttpRequest, queryset: QuerySet[HarvestCandidate]
    ) -> None:
        updated = queryset.filter(status=HarvestCandidate.STATUS_FAILED).update(
            status=HarvestCandidate.STATUS_PENDING, job_id=None
        )
        self.message_user(request, f"Requeued {updated} failed candidate(s).")

    @admin.action(description="Mute the selected candidates' sources")
    def mute_sources(
        self, request: HttpRequest, queryset: QuerySet[HarvestCandidate]
    ) -> None:
        config = HarvestConfig.get_solo()
        for name in set(queryset.values_list("source_name", flat=True)):
            config.mute(name)
        self.message_user(request, "Muted the selected source(s).")

    @admin.action(description="Unmute the selected candidates' sources")
    def unmute_sources(
        self, request: HttpRequest, queryset: QuerySet[HarvestCandidate]
    ) -> None:
        config = HarvestConfig.get_solo()
        for name in set(queryset.values_list("source_name", flat=True)):
            config.unmute(name)
        self.message_user(request, "Unmuted the selected source(s).")
