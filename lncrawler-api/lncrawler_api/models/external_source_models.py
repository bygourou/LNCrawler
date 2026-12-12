from typing import Any, ClassVar

from django.db import models


class ExternalSource(models.Model):
    """
    Represents an external source (website) where novels are crawled from
    """

    STATUS_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("alive", "Alive"),
        ("dead", "Dead"),
        # Only the registry sets this (sync_source_registry); health never does.
        ("disabled", "Disabled"),
    ]
    # The kinds of failure the health counter records: name resolution, a 4xx/5xx
    # on the novel page, a table of contents that came back empty, the anomaly guard, and
    # anything else.
    FAILURE_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("dns", "DNS"),
        ("http", "HTTP"),
        ("zero_chapters", "No chapters"),
        ("anomaly", "Anomaly"),
        ("other", "Other"),
    ]

    source_name = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="alive")
    # The identity of the site, independent of its domain: the crawler's derived
    # Crawler.key, filled once by the window backfill command and by get_or_create
    # at import for a site first seen later, then never recomputed: model-written, so the admin
    # shows it read-only. Dots are allowed, hence not a SlugField.
    key = models.CharField(max_length=100, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Health of the site (written at the end of every download job):
    # no event table, just the counters the pause and the dead/alive rule are read from.
    failing_since = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    consecutive_failures = models.PositiveIntegerField(default=0)
    last_failure_kind = models.CharField(  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
        max_length=20, choices=FAILURE_CHOICES, null=True, blank=True
    )
    # Set once the site has failed 3 times in a row: harvest stops creating jobs for it
    # until then (a user's own job still runs).
    paused_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering: ClassVar[list[str]] = [
            "source_name",
        ]
        constraints: ClassVar[list[Any]] = [
            # Built concurrently before the window. A NULL key is an un-filled row.
            models.UniqueConstraint(fields=["key"], name="ext_source_key_uniq"),
        ]

    def __str__(self) -> str:
        return f"{self.source_name} ({self.get_status_display()})"
