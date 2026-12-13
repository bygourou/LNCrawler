"""Enqueue the adapter sweep: one verify job per enabled source.

  python manage.py enqueue_verify_sweep [--date YYYY-MM-DD] [--source KEY ...] [--dry-run]

Every enabled source gets one `verify` job on the normal queue (the supervisor's
per-host claim rule applies, because each job's ``host`` is set at creation, as
download jobs do). The job's payload is JSON in ``query`` — the field the claim
returns as payload for every non-download type:

    {"source_key": ..., "sweep_date": "YYYY-MM-DD", "url": ...}
    {"source_key": ..., "sweep_date": "YYYY-MM-DD", "name": ...}

exactly one target: a novel URL from our own database when the source has one
(the lowest-pk ``NovelFromSource`` with a non-empty ``source_url``, alias rows of
the same site pooled the way ``live_check.best_crawled_novel`` matches them),
else the source key as ``name`` so `verify` picks its own novel (browse/search).
``sweep_date`` is fixed here, at enqueue, so a retried job rewrites the same
scorecard under ``reports/verify/<sweep_date>/``.

Enabled means what ``services.source_registry`` cuts: the row's crawler entry is
enabled, and the row is not itself ``disabled``/``dead``. A registry that cannot
load is fail-open (nothing marked disabled), as everywhere else that helper is
used. A source with a queued or running verify job is skipped and counted.
"""

import json
from datetime import date
from typing import Any, TypedDict

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Q
from django.utils import timezone

from lncrawler_api.models import ExternalSource, Job, NovelFromSource
from lncrawler_api.services.source_registry import entry_for, load_registry
from lncrawler_api.utils.lncrawler_paths import job_host, normalize_source_name

ACTIVE_STATUSES = (Job.STATUS_CREATED, Job.STATUS_SEARCHING, Job.STATUS_DOWNLOADING)

# `query` is varchar(255) and carries the payload; a novel URL longer than the
# remaining room rides in `target_url` instead (the dispatch reads it there).
QUERY_MAX_LENGTH = 255


class SourceEntry(TypedDict):
    source_key: str
    source: ExternalSource | None


def enabled_sources(registry: Any = None) -> list[SourceEntry]:
    """Every enabled source row, one entry per site, in row-pk order.

    Each entry is ``{"source_key": ..., "source": <ExternalSource>}`` where
    ``source_key`` is the crawler entry's key when the registry resolves the
    row, else the row's own key-or-name. Two rows of one site (one key, several
    alias hosts) collapse to the first row, so a sweep writes one scorecard
    per site. ``registry=None`` loads the real one (which may itself fail to
    load and come back None: then the DB status alone decides, fail-open).
    """
    if registry is None:
        registry = load_registry()
    sources: list[SourceEntry] = []
    seen: set[str] = set()
    for row in ExternalSource.objects.order_by("pk").iterator():
        if row.status in ("disabled", "dead"):
            continue
        identifier = (row.key or row.source_name or "").strip()
        if not identifier:
            continue
        entry = None
        if registry is not None:
            entry = entry_for(registry, row.source_name, row.key)
            if entry is None or not entry.enabled:
                continue
        source_key = ((entry.key if entry else None) or identifier).strip()
        normalized = normalize_source_name(source_key)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        sources.append({"source_key": source_key, "source": row})
    return sources


def _identifier_variants(entry: SourceEntry) -> set[str]:
    names: set[str] = {entry["source_key"]}
    row = entry.get("source")
    if row is not None:
        names.update(name for name in (row.key, row.source_name) if name)
    variants: set[str] = set()
    for name in names:
        bare = name.strip().lower()
        if not bare:
            continue
        variants.add(bare)
        if bare.startswith("www."):
            variants.add(bare[4:])
        else:
            variants.add(f"www.{bare}")
    return variants


def novel_url_for(entry: SourceEntry) -> str | None:
    """The deterministic DB novel URL of one source, or None (see docstring)."""
    match = Q()
    for variant in _identifier_variants(entry):
        match |= Q(external_source__key__iexact=variant)
        match |= Q(external_source__source_name__iexact=variant)
    novel = (
        NovelFromSource.objects.filter(match)
        .exclude(source_url="")
        .order_by("pk")
        .first()
    )
    return (novel.source_url or "").strip() or None if novel else None


def _payload_source_key(query: str | None) -> Any:
    try:
        data = json.loads(query or "")
    except ValueError:
        return None
    if isinstance(data, dict):
        return data.get("source_key")
    return None


def active_verify_source_keys() -> set[str]:
    """Normalized source keys that already have a queued or running verify job."""
    keys: set[str] = set()
    rows = Job.objects.filter(
        job_type=Job.JOB_TYPE_VERIFY, status__in=ACTIVE_STATUSES
    ).values_list("query", flat=True)
    for query in rows:
        source_key = _payload_source_key(query)
        if source_key:
            normalized = normalize_source_name(str(source_key))
            if normalized:
                keys.add(normalized)
    return keys


def filter_subset(
    sources: list[SourceEntry], requested: list[str]
) -> list[SourceEntry]:
    """Keep only the entries `--source` names (key or row name, normalized)."""
    if not requested:
        return sources
    wanted = {
        normalize_source_name(name) for name in requested if normalize_source_name(name)
    }

    def matches(entry: SourceEntry) -> bool:
        names: list[str | None] = [entry["source_key"]]
        row = entry.get("source")
        if row is not None:
            names += [row.key, row.source_name]
        return any(normalize_source_name(name or "") in wanted for name in names)

    return [entry for entry in sources if matches(entry)]


def build_payload(
    entry: SourceEntry, sweep_date: str, url: str | None
) -> tuple[dict[str, Any], str]:
    """The job's JSON payload dict and the string stored in `query`."""
    payload = {"source_key": entry["source_key"], "sweep_date": sweep_date}
    if url:
        payload["url"] = url
    else:
        payload["name"] = entry["source_key"]
    stored = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(stored) > QUERY_MAX_LENGTH and url:
        # The URL rides in `target_url`; the stored payload keeps the fallback
        # name, which the dispatch lets the URL win over.
        stored_payload = dict(payload)
        del stored_payload["url"]
        stored_payload["name"] = entry["source_key"]
        stored = json.dumps(stored_payload, ensure_ascii=False, separators=(",", ":"))
    return payload, stored


class Command(BaseCommand):
    help = "Enqueue one verify job per enabled source (the adapter sweep)."
    requires_system_checks = ()

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--date", default=None, help="sweep date YYYY-MM-DD (default: today)"
        )
        parser.add_argument(
            "--source",
            action="append",
            default=[],
            help="only this source key (repeatable)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="print the would-enqueue list, create nothing",
        )

    def handle(self, *args: str, **options: Any) -> None:
        if options["date"]:
            try:
                day = date.fromisoformat(options["date"])
            except ValueError:
                raise CommandError(
                    f"--date must be YYYY-MM-DD, not {options['date']!r}"
                )
        else:
            day = timezone.localdate()
        sweep_date = day.isoformat()

        sources = filter_subset(enabled_sources(), options["source"])
        active = active_verify_source_keys()
        enqueued = skipped_active = no_target = 0

        for entry in sources:
            source_key = entry["source_key"]
            if normalize_source_name(source_key) in active:
                skipped_active += 1
                continue
            url = novel_url_for(entry)
            if not url and not source_key:
                no_target += 1
                continue
            payload, stored = build_payload(entry, sweep_date, url)
            host = job_host(url) if url else (normalize_source_name(source_key) or None)
            if options["dry_run"]:
                target = payload.get("url") or payload.get("name")
                self.stdout.write(
                    f"would enqueue {source_key} host={host} target={target}"
                )
            else:
                Job.objects.create(
                    status=Job.STATUS_CREATED,
                    job_type=Job.JOB_TYPE_VERIFY,
                    # The URL and its host from the start, as a download job does:
                    # a NULL host is exempt from the one-running-job-per-host rule.
                    query=stored,
                    target_url=url,
                    host=host,
                )
                # A second entry for the same site, or a repeated run in this
                # process, must see this job as active.
                active.add(normalize_source_name(source_key))
            enqueued += 1

        label = "would-enqueue" if options["dry_run"] else "enqueued"
        self.stdout.write(
            f"enqueue_verify_sweep: {label}={enqueued} "
            f"skipped-active={skipped_active} no-target={no_target} date={sweep_date}"
            + (" (dry-run)" if options["dry_run"] else "")
        )
