"""Health of a site, written at the end of every download job.

The counters live on ``ExternalSource``. This module owns the rules that
turn a job's outcome into them: the pause that follows three failures in a row, the two dead
rules, and the reset a success performs. Harvest reads ``paused_until`` to stop queueing a
site (``harvest_service.enqueue_ready``); the registry alone sets ``disabled``
(``sync_source_registry``), never this module.

An anomaly is the one failure another writer already counted: the importer's guard records
it itself (``importer._record_anomaly``) because the write has to outlive its
rolled-back transaction. For that kind this module only applies the pause/dead rules to the
counters it finds, so one crawl counts once.
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Any, TypedDict, cast
from urllib.parse import urlsplit
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from ..models import ExternalSource, Job, NovelFromSource
from ..utils.lncrawler_paths import normalize_source_name

logger = logging.getLogger("lncrawler_api")

# The failure kinds; anything else is recorded as ``other``.
FAILURE_KINDS = tuple(kind for kind, _label in ExternalSource.FAILURE_CHOICES)

PAUSE_FROM_FAILURES = 3
PAUSE_BASE = timedelta(hours=1)
PAUSE_CAP = timedelta(days=7)
# The cap is reached at exponent 8 (1h * 2**8 = 256h > 7 days); capping the exponent
# there keeps timedelta arithmetic away from overflow on a huge failure count.
PAUSE_MAX_EXPONENT = 8

DEAD_DNS_AFTER = timedelta(days=7)
DEAD_NO_SUCCESS_AFTER = timedelta(days=30)

# The marker of the importer's anomaly guard: this failure is already counted.
ANOMALY_MARKER = "import skipped by the anomaly guard"

# A DNS failure as curl_cffi/the OS phrase it. A name that does not resolve never reaches the
# site, so it is the one failure that says something about the domain itself.
_DNS_RE = re.compile(
    r"could not resolve host|name or service not known|nodename nor servname|"
    r"temporary failure in name resolution|getaddrinfo|curl: \(6\)",
    re.IGNORECASE,
)
# curl_cffi raises an HTTPError whose text names the status ("HTTP Error 503: ..."), and a
# report may quote a `status_code`. Anchored on those shapes: a bare 4xx/5xx number appears
# in chapter URLs (`/chapter-404`) and in curl's throughput/timeout text ("Less than 400
# bytes/sec"), and neither says the site answered 4xx/5xx.
_HTTP_RE = re.compile(
    r"HTTP Error [45]\d\d\b|status_code[=: ]?[45]\d\d\b", re.IGNORECASE
)

# Failures that say nothing about the site: the user cancelled, the folder was busy, or no
# crawler serves the URL. They neither pause nor kill a source.
_NOT_A_SITE_FAILURE = (
    "Job cancelled by user",
    "This novel is busy",
    "No crawler found for URL",
    "No crawler available for host",
    "another attempt owns it",
)


class _JobHealthRow(TypedDict):
    attempt: int
    job_type: str
    status: str
    error_message: str | None
    target_url: str | None
    host: str | None
    novel_id: UUID | None
    output_slug: str | None
    selected_novel: dict[str, Any] | None


def pause_delay(failures: int) -> timedelta:
    """How long to pause a site after ``failures`` consecutive failures (0 before 3)."""
    if failures < PAUSE_FROM_FAILURES:
        return timedelta(0)
    exponent = min(failures - PAUSE_FROM_FAILURES, PAUSE_MAX_EXPONENT)
    return cast(timedelta, min(PAUSE_BASE * (2**exponent), PAUSE_CAP))


def is_dead(
    now: datetime,
    *,
    kind: str,
    failures: int,
    failing_since: datetime | None,
    last_success_at: datetime | None,
) -> bool:
    """The dead rule: a name that stopped resolving for a week, or 30 days of nothing."""
    if (
        kind == "dns"
        and failing_since is not None
        and now - failing_since > DEAD_DNS_AFTER
    ):
        return True
    if failures >= PAUSE_FROM_FAILURES:
        reference = last_success_at or failing_since
        if reference is not None and now - reference > DEAD_NO_SUCCESS_AFTER:
            return True
    return False


def record_success(source: ExternalSource) -> ExternalSource:
    """A finished import: reset the failure state and revive a dead site."""
    now = timezone.now()
    with transaction.atomic():
        row = ExternalSource.objects.select_for_update().get(pk=source.pk)
        fields: dict[str, Any] = {
            "last_success_at": now,
            "consecutive_failures": 0,
            "failing_since": None,
            "paused_until": None,
        }
        # `disabled` belongs to the registry alone, so a disabled site is not revived.
        if row.status == "dead":
            fields["status"] = "alive"
        ExternalSource.objects.filter(pk=row.pk).update(**fields)
        row.refresh_from_db()
        return row


def record_failure(
    source: ExternalSource, kind: str, *, already_counted: bool = False
) -> ExternalSource:
    """One failed crawl: the counter, the kind, the pause and possibly death.

    ``already_counted`` is for the anomaly guard, whose own writer has already
    incremented the counter: this call then only applies the rules to it.
    """
    if kind not in FAILURE_KINDS:
        kind = "other"
    now = timezone.now()
    with transaction.atomic():
        row = ExternalSource.objects.select_for_update().get(pk=source.pk)
        # `already_counted` trusts the guard's write only when it is really there: on the
        # `run_import` path that write shares an outer transaction and rolled back with it,
        # so the crawl would otherwise go unrecorded. A zero counter means nothing to trust,
        # and so does a streak some other kind of failure started.
        counted = (
            already_counted
            and row.consecutive_failures > 0
            and row.last_failure_kind == "anomaly"
        )
        if counted:
            failures = row.consecutive_failures
            failing_since = row.failing_since or now
            last_kind = row.last_failure_kind or kind
        else:
            failures = row.consecutive_failures + 1
            failing_since = row.failing_since or now
            last_kind = kind

        fields: dict[str, Any] = {
            "consecutive_failures": failures,
            "failing_since": failing_since,
            "last_failure_kind": last_kind,
        }
        delay = pause_delay(failures)
        if delay:
            fields["paused_until"] = now + delay
        if row.status != "disabled" and is_dead(
            now,
            kind=last_kind,
            failures=failures,
            failing_since=failing_since,
            last_success_at=row.last_success_at,
        ):
            fields["status"] = "dead"

        ExternalSource.objects.filter(pk=row.pk).update(**fields)
        row.refresh_from_db()
        return row


def classify_failure(
    message: str | None, selected_novel: dict[str, Any] | None = None
) -> tuple[str, bool]:
    """``(kind, already_counted)`` for a failed job's error message."""
    message = message or ""
    if ANOMALY_MARKER in message:
        # The importer's guard counted this crawl itself.
        return "anomaly", True
    if _DNS_RE.search(message):
        return "dns", False
    if _HTTP_RE.search(message):
        return "http", False
    chapters = (selected_novel or {}).get("chapters")
    if chapters == 0:
        return "zero_chapters", False
    return "other", False


def _is_site_failure(message: str | None) -> bool:
    message = message or ""
    return not any(marker in message for marker in _NOT_A_SITE_FAILURE)


def external_source_for(job: _JobHealthRow) -> ExternalSource | None:
    """The ``ExternalSource`` of the job's ``NovelFromSource``, or None.

    The job knows the URL it was asked to crawl (``target_url``) and, once a crawl has
    registered, the novel. The URL is the strongest link: the import writes the source with
    the crawler's own URL, which is the job's URL after a redirect at most. The host is the
    last resort, for a first crawl of a site that already has a row.
    """
    url = job["target_url"] or ""
    for candidate in (url, url.rstrip("/")):
        if not candidate:
            continue
        row = (
            NovelFromSource.objects.filter(source_url=candidate)
            .select_related("external_source")
            .order_by("-chapters_count", "pk")
            .first()
        )
        if row is not None:
            return row.external_source

    output_slug = job["output_slug"]
    if output_slug and "/" in output_slug:
        novel_slug, source_slug = output_slug.split("/", 1)
        row = (
            NovelFromSource.objects.filter(
                novel__slug=novel_slug, source_slug=source_slug
            )
            .select_related("external_source")
            .first()
        )
        if row is not None:
            return row.external_source

    if job["novel_id"]:
        row = (
            NovelFromSource.objects.filter(novel_id=job["novel_id"])
            .select_related("external_source")
            .order_by("-chapters_count", "pk")
            .first()
        )
        if row is not None:
            return row.external_source

    host = job["host"] or ""
    if host:
        ext_row = ExternalSource.objects.filter(source_name=host).first()
        if ext_row is None:
            ext_row = ExternalSource.objects.filter(
                key=normalize_source_name(host)
            ).first()
        if ext_row is not None:
            return ext_row
    return None


def finish_download_job(
    job_id: UUID | str, attempt: int | None = None
) -> ExternalSource | None:
    """Write the site's health for a download job that has just ended.

    Called by ``run_crawler_job`` in the job process, after the job row holds its final
    status. Returns the updated ``ExternalSource``, or None when the job is not this
    attempt's, not a download job, not finished, or belongs to no site.
    """
    job = (
        Job.objects.filter(pk=job_id)
        .values(
            "attempt",
            "job_type",
            "status",
            "error_message",
            "target_url",
            "host",
            "novel_id",
            "output_slug",
            "selected_novel",
        )
        .first()
    )
    if job is None:
        return None
    if attempt is not None and job["attempt"] != attempt:
        # A newer attempt owns the row: this process's outcome is the zombie's.
        logger.info("Skipping health of job %s: attempt %s is stale", job_id, attempt)
        return None
    if job["job_type"] != Job.JOB_TYPE_DOWNLOAD:
        return None
    if job["status"] not in Job.TERMINAL_STATUSES:
        return None

    source = external_source_for(job)
    if source is None:
        logger.debug("No site to record health for job %s", job_id)
        return None

    message = job["error_message"] or ""
    if job["status"] == Job.STATUS_DOWNLOAD_COMPLETED:
        chapters = (job["selected_novel"] or {}).get("chapters")
        if chapters == 0:
            # The import finished but the site served an empty table of contents.
            return record_failure(source, "zero_chapters")
        return record_success(source)

    if not _is_site_failure(message):
        return None
    kind, already_counted = classify_failure(message, job["selected_novel"])
    logger.info(
        "Recording a %s failure for %s (job %s)", kind, source.source_name, job_id
    )
    if kind == "dns":
        # The host that did not resolve is logged, not stored. A column only held the
        # normalized guess, and a maintainer needs the real name to check whether the site
        # moved and update the crawler's base_url.
        logger.info(
            "DNS failure for %s: %s did not resolve; check whether the site moved (job %s)",
            source.source_name,
            urlsplit(job["target_url"] or "").hostname or job["host"],
            job_id,
        )
    return record_failure(source, kind, already_counted=already_counted)
