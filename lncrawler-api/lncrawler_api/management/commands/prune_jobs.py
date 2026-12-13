"""Delete finished Job rows older than the retention window.

A continuously running harvest feeder grows the Job table forever; this trims
terminal jobs (download_completed / failed, plus completed verify sweeps, which
finish as search_completed) once they are old enough. Jobs still referenced by a
*queued* HarvestCandidate are kept so reconciliation can read their result.
"""

from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone


class Command(BaseCommand):
    help = "Delete finished Job rows older than the retention window."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--days", type=int, default=30)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: str, **options: Any) -> None:
        from django.db.models import Q

        from lncrawler_api.models import HarvestCandidate, Job

        cutoff = timezone.now() - timedelta(days=options["days"])
        stale = Job.objects.filter(
            Q(status__in=[Job.STATUS_DOWNLOAD_COMPLETED, Job.STATUS_FAILED])
            | Q(
                job_type=Job.JOB_TYPE_VERIFY,
                status=Job.STATUS_SEARCH_COMPLETED,
            ),
            updated_at__lt=cutoff,
        )
        protected = (
            HarvestCandidate.objects.filter(status=HarvestCandidate.STATUS_QUEUED)
            .exclude(job_id__isnull=True)
            .values_list("job_id", flat=True)
        )
        stale = stale.exclude(id__in=list(protected))

        if options["dry_run"]:
            self.stdout.write(f"Would delete {stale.count()} old job(s)")
            return
        deleted, _ = stale.delete()
        self.stdout.write(self.style.SUCCESS(f"Deleted {deleted} old job(s)"))
