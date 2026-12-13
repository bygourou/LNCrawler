"""Everything the deploy window must fill, in one idempotent command.

Run right after ``migrate`` and before the api is recreated. Three fills:

- ``ExternalSource.key``, once, from the crawler registry. After this run it is never
  recomputed; a disagreement is only logged.
- ``ExternalSource.status`` through ``sync_source_registry``'s rules.
- ``Job.host`` for the jobs the window catches in flight: the queued ones and the
  running ones, which no job-creation path wrote before this code ran.

``model_version`` needs nothing (existing rows read 2). There is no genre table to fill:
genres are tags (``Tag.is_genre``), recomputed by the rankings refresh.

Every step is safe to re-run, and a second run reports zeros: the window may be resumed after
a freeze at any point.
"""

from typing import Any

from django.core.management.base import BaseCommand

from lncrawler_api.models import Job
from lncrawler_api.services.source_registry import (
    backfill_keys,
    load_registry,
    sync_disabled_statuses,
)
from lncrawler_api.utils.lncrawler_paths import job_host


def backfill_job_hosts() -> int:
    """Fill ``Job.host`` on queued and running download jobs; returns how many rows changed.

    Only a download job fetches from a site: a search or epub job stays NULL even
    if an old row carries a ``target_url``. Terminal jobs are history and are left alone, and
    an unparseable target URL gives no host — ``job_host`` returns None rather than an empty
    string, which the claim rule would read as a site of its own.
    """
    pending = (
        Job.objects.exclude(status__in=Job.TERMINAL_STATUSES)
        .filter(job_type=Job.JOB_TYPE_DOWNLOAD, host__isnull=True)
        .exclude(target_url__isnull=True)
        .exclude(target_url="")
    )

    by_host: dict[str, list[str]] = {}
    for url in pending.values_list("target_url", flat=True).distinct().iterator():
        if not url:
            continue
        host = job_host(url)
        if host:
            by_host.setdefault(host, []).append(url)

    updated = 0
    for host, urls in by_host.items():
        updated += pending.filter(target_url__in=urls).update(host=host)
    return updated


class Command(BaseCommand):
    help = (
        "Window backfill: ExternalSource.key once, ExternalSource.status "
        "from the registry, Job.host on queued and running download jobs. Idempotent."
    )

    def handle(self, *args: str, **options: Any) -> None:
        registry = load_registry()
        if registry is None:
            self.stdout.write(
                self.style.WARNING(
                    "registry failed to load: no key is filled and no status changes"
                )
            )
        else:
            filled, conflicts = backfill_keys(registry)
            self.stdout.write(f"ExternalSource.key filled: {filled}")
            for conflict in conflicts:
                self.stdout.write(
                    self.style.WARNING(f"  key conflict, left NULL: {conflict}")
                )
            disabled, cleared = sync_disabled_statuses(registry)
            self.stdout.write(
                f"status -> disabled: {disabled}; disabled -> alive: {cleared}"
            )

        self.stdout.write(f"Job.host filled: {backfill_job_hosts()}")
