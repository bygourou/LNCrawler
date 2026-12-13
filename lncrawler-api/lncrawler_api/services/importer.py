"""The v3 importer: one crawl record → database rows.

Every ``meta.json`` goes through ``read_record`` (``services/record.py``), which only
reads a v3 record, so a v2 file is refused there and never reaches this module.
``NovelFromSource.from_meta_json`` is a one-line delegation, so callers do not choose a
version either.

What this module decides, and why:

- **One transaction per source**, with the ``NovelFromSource`` row locked for its whole length
  and, for a job path, the ``Job`` row: a job whose ``attempt`` was bumped has lost the job, so
  the import aborts before writing anything (the write half of the lease fencing).
- **Matching**: the chapter's ``key`` first; a row without one gets it from
  its URL with the source's own ``chapter_key`` override when it defines one, else
  ``lncrawl.core.keys.chapter_key`` (a keyless row fills its key on the next crawl).
  What is left is matched by two 1:1 fallbacks only — the fingerprint, then equal
  ``number`` **and** equal title.
- **Delta import**: the row and the record entry are both in hand, so the fields that
  would be written are compared and only the differing rows are updated, grouped by the fields
  that differ (a renumbered tail is one ``bulk_update`` of ``chapter_id``). No write over
  every chapter.
- **Renumbering**: positions are the record's order under the deferrable
  ``chapter_pos_uniq``. An unmatched row whose position an incoming chapter claims is a
  *stale* row: its comments and reading history move to the chapter now at that position and
  the row is deleted. A row no incoming chapter claims (an orphan) keeps its old position
  above N when it carries user data, and is deleted otherwise.
- **``body_ref``** comes from the record's ``body_file`` and is validated before
  it is written, so a bad record cannot store a name the read path would refuse.
- **``has_content``** from one streamed read of the bodies the record does not decide
  (``iter_source_chapters(wanted_names=...)``): key-named bodies are asked for by name. A read
  that fails is not "every body is empty": those entries stay undecided and the column keeps
  the value it has.
- **The anomaly guard** runs before anything is written: a table of contents that drops to
  0, a source of 20+ chapters coming back with fewer than half, or a median word count below
  30 % of the source's existing one skips the import, keeps the data, and records ``anomaly``
  on the ``ExternalSource``. It stands down when the record is ``rate_limited``. Its match is
  computed first (it writes nothing) and its ratios are measured against the rows the previous
  table of contents described, not every ``Chapter`` row.
- **``ChapterFingerprint``** is written for a new or changed body, left alone by a
  renumbering, and deleted when a chapter is no longer eligible (an entry with no
  fingerprint is not eligible).
- The overview image and the cover miniature are rebuilt only when the chapter count or the
  cover changed.

"""

import json
import logging
import os
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Case, DateTimeField, F, Q, Value, When
from django.utils import timezone

from auth_app.models import CustomUser

from ..models import (
    AlternativeTitle,
    Chapter,
    ChapterFingerprint,
    Editor,
    ExternalSource,
    Job,
    Novel,
    NovelFromSource,
    Translator,
    Volume,
    sources_models,
)
from ..models.source_helpers import truncate
from ..models.source_links import AuthorImportError, TagImportError, _set_source_authors
from ..models.sources_models import bulk_update_chunked
from ..services.chapter_stats import STAT_FIELDS, refresh_chapter_stats_sql
from ..services.novel_naming import refresh_naming
from ..utils import chapter_utils, lncrawler_paths
from ..utils.crawler_path import ensure_crawler_on_path
from ..utils.lncrawler_paths import normalize_source_name
from ..utils.slug import slugify
from ..utils.title_signals import edition_label_from_title, same_work
from .record import read_record

ensure_crawler_on_path()

from lncrawl.core.fingerprint import (
    from_signed,
    near_duplicate,
    to_signed,
)
from lncrawl.core.keys import chapter_key
from lncrawl.core.record import ChapterRecord, Record

# truncate is untyped in models.source_helpers (cross-group); this alias is the one boundary.
_truncate = cast(Callable[..., str], truncate)

logger = logging.getLogger("lncrawler_api")

# The anomaly guard's thresholds: no per-source override until a source needs one.
ANOMALY_MIN_CHAPTERS = 20
ANOMALY_WORD_SAMPLE = 5
ANOMALY_WORD_RATIO = 0.30

# The record's words -> the DB's SMALLINT codes (Chapter.KIND_CHOICES and
# Chapter.NUMBER_SOURCE_CHOICES, whose order these follow).
KIND_CODES = {
    "main": Chapter.KIND_MAIN,
    "side": 1,
    "prologue": 2,
    "epilogue": 3,
    "illustration": 4,
    "notice": 5,
}
NUMBER_SOURCE_CODES = {
    "none": Chapter.NUMBER_SOURCE_NONE,
    "parsed": Chapter.NUMBER_SOURCE_PARSED,
    "site": Chapter.NUMBER_SOURCE_SITE,
}

# A body name refused by validation: the stored body_ref is left alone.
_KEEP = object()


class ImportSkipped(RuntimeError):
    """The anomaly guard skipped this import: the data stays as it was.

    Not an error of the crawl: the caller reports it and the job is not retried for it. The
    source's health counters are written with kind ``anomaly``, and they outlive the rolled
    back transaction because the write happens after it unwinds.
    """

    def __init__(self, reason: str, external_source_pk: int | None = None) -> None:
        super().__init__(f"import skipped by the anomaly guard: {reason}")
        self.reason = reason
        self.external_source_pk = external_source_pk


class ImportAborted(RuntimeError):
    """This process no longer owns the job it is importing for (lease fencing)."""


@dataclass(slots=True)
class _Incoming:
    """One record entry as the import will write it.

    ``has_content`` is None while the record does not decide it (then one streamed read of
    the bodies settles every undecided entry at once) and also when that read failed:
    an undecided entry is not written at all.
    """

    position: int = 0
    key: str = ""
    url: str = ""
    title: str = ""
    volume: int = 0
    volume_title: str = ""
    body_ref: str | None | object = None
    number: Decimal | None = None
    number_source: int = 0
    number_in_volume: Decimal | None = None
    kind: int = 0
    published_at: datetime | None = None
    locked: bool = False
    word_count: int | None = None
    fingerprint: int | None = None
    norm_length: int | None = None
    has_content: bool | None = None


@dataclass
class _Target:
    """What the import resolves before it writes: the novel, its site, and the existing row."""

    novel: Novel
    novel_path: str
    output_path: str
    source_dir: str
    external_source: ExternalSource
    existing: NovelFromSource | None = None


# ---------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------


def import_source(
    meta_json_path: str | Path,
    added_by: CustomUser | None = None,
    job: Job | None = None,
) -> NovelFromSource:
    """Import one ``meta.json`` (a v3 record) into the database.

    Returns the ``NovelFromSource``; raises ``ImportSkipped`` when the anomaly guard fired
    (nothing written, the data kept) and ``ImportAborted`` when ``job`` is no longer this
    attempt. ``added_by`` is recorded on a newly created ``Novel`` only. A caller that wraps
    the call in a transaction of its own (``run_import``) rolls the guard's health counter back
    with it; the stored data is kept either way.
    """
    meta = _load_meta(meta_json_path)
    record = read_record(meta)
    # A file that states no chapter list states no table of contents at all (a meta.json written
    # before the first chapter was listed): it imports the metadata and touches no chapter,
    # exactly as today, and the guard has nothing to compare. ``Record.chapters`` defaults to
    # ``[]``, so the check is on the raw file, where an absent key means "not described".
    chapter_list_stated = "chapters" in meta

    source_dir = os.path.dirname(meta_json_path)
    incoming = _incoming(record)
    _resolve_has_content(incoming, _read_bodies(source_dir, incoming))

    try:
        with transaction.atomic():
            _fence_job(job)
            target = _resolve_target(record, source_dir, added_by)
            existing_rows = _existing_chapters(target.existing)
            if chapter_list_stated:
                _check_anomaly(existing_rows, incoming, record, target)
            novel_from_source, chapters_before, cover_changed = _write_source(
                target, record, incoming
            )
            if chapter_list_stated:
                # Re-read: writing the row can delete a duplicate row that held chapters, and
                # the delta must not move rows that are gone.
                existing_rows = _existing_chapters(target.existing)
                _write_chapters(novel_from_source, incoming, existing_rows)
            with connection.cursor() as cursor:
                # Last write of the transaction: the stored stats commit with the chapters, or
                # the import fails with them (the chapter list trusts chapters_count).
                refresh_chapter_stats_sql(cursor, [novel_from_source.pk])
            novel_from_source.refresh_from_db(fields=STAT_FIELDS)
    except ImportSkipped as skipped:
        _record_anomaly(skipped.external_source_pk)
        raise

    # An image costs a render, so only a changed count or cover rebuilds it.
    if novel_from_source.chapters_count != chapters_before:
        novel_from_source.generate_overview_image()  # type: ignore[no-untyped-call]  # generate_overview_image is untyped in models (cross-group)
    if cover_changed or not novel_from_source.cover_min_file:
        novel_from_source.generate_cover_min()  # type: ignore[no-untyped-call]  # generate_cover_min is untyped in models (cross-group)
    return novel_from_source


def _load_meta(meta_json_path: str | Path) -> dict[str, Any]:
    with open(meta_json_path, encoding="utf-8") as handle:
        return cast(dict[str, Any], json.load(handle))


def _existing_chapters(
    novel_from_source: NovelFromSource | None,
) -> list[Chapter]:
    """The row's chapters as they stand now (empty for a row this import creates)."""
    if novel_from_source is None:
        return []
    return list(Chapter.objects.filter(novel_from_source=novel_from_source))


def _fence_job(job: Job | None) -> None:
    """Abort the import when the job is no longer the attempt that started it.

    The ``Job`` row stays locked for the rest of the transaction, so the supervisor's requeue
    either waits for the import to commit or bumps ``attempt`` first and this check sees it.
    """
    if job is None or job.pk is None:
        return
    attempt = (
        Job.objects.select_for_update()
        .filter(pk=job.pk)
        .values_list("attempt", flat=True)
        .first()
    )
    if attempt != job.attempt:
        raise ImportAborted(
            f"job {job.pk} is at attempt {attempt!r}, not {job.attempt!r}: "
            "another attempt owns it, so this one must not import"
        )


# ---------------------------------------------------------------------------------------
# The record as rows of the import
# ---------------------------------------------------------------------------------------


def _incoming(record: Record) -> list[_Incoming]:
    """The record's chapters in the order they will be numbered, de-duplicated."""
    volume_titles: dict[Any, str] = {
        volume.id: volume.title for volume in record.volumes if volume.id is not None
    }
    items: list[_Incoming] = []
    taken_keys: set[str] = set()
    for index, chapter in enumerate(record.chapters):
        # A v3 record has no positions: the import numbers the chapters 1..N itself,
        # in the order the record lists them.
        position = index + 1
        key = chapter.key
        if key in taken_keys:
            # The collision rule, applied to the incoming list: the unique key index
            # allows one row per key, and dropping a chapter would lose it.
            key = f"{key}#{position}"
            logger.warning(
                "Import: two chapter entries for key %r, position %s suffixed",
                chapter.key,
                position,
            )
        taken_keys.add(key)

        item = _Incoming()
        item.position = position
        item.key = key
        item.url = _truncate(chapter.url or "")
        item.title = _truncate(chapter.title or f"Chapter {position}")
        item.volume = chapter.volume or 0
        item.volume_title = _truncate(volume_titles.get(chapter.volume, "") or "")
        item.body_ref = _body_ref(chapter.body_file)
        item.number = chapter.number
        item.number_source = NUMBER_SOURCE_CODES[chapter.number_source]
        item.number_in_volume = chapter.number_in_volume
        item.kind = KIND_CODES[chapter.kind]
        item.published_at = chapter.published_at
        item.locked = bool(chapter.locked)
        item.word_count = chapter.word_count
        item.fingerprint = chapter.fingerprint
        item.norm_length = chapter.norm_length
        item.has_content = _decided_has_content(chapter)
        items.append(item)
    return items


def _decided_has_content(chapter: ChapterRecord) -> bool | None:
    """``has_content`` when the record decides it, else None (the fingerprint eligibility rule).

    The crawler sets ``word_count``/``fingerprint`` only for a complete body, so either
    one means content without reading the file; with neither, only the body can answer.
    """
    if chapter.word_count is not None or chapter.fingerprint is not None:
        return True
    return None


def _body_ref(name: Any) -> str | None | object:
    """The folder-relative body name to store, validated before it is written.

    ``body_file`` comes from the crawl record and is later joined to the source folder and
    handed to 7z, so an absolute name, a Windows drive, a ``..`` segment, a leading ``-``
    (7z's own option parser) or a name outside ``json/`` is refused here: it is not written,
    and the row's stored ``body_ref`` is left alone. The read path (``chapter_utils``) refuses
    the same shapes, but a bad name must never reach the database in the first place.
    """
    if not name:
        return None
    raw = str(name).strip().replace("\\", "/")
    if raw.startswith(("/", "-")) or _has_drive(raw):
        return _refused(name)
    body = raw if raw.startswith("json/") else f"json/{raw}"
    if ".." in body.split("/"):
        return _refused(name)
    return body


def _has_drive(name: str) -> bool:
    return len(name) > 1 and name[1] == ":" and name[0].isalpha()


def _refused(name: Any) -> object:
    logger.error(
        'Import: refused body name %r (it must be relative, under json/, and free of "..")',
        name,
    )
    return _KEEP


def _resolve_has_content(
    incoming: list[_Incoming], bodies: dict[str, Any] | None
) -> None:
    """Settle the entries the record does not decide, from the bodies a read returned.

    ``bodies`` is ``None`` when the source could not be read at all (busy or unreadable): that
    is not "every body is empty", so nothing is decided here and the import writes no
    ``has_content`` at all — overwriting a readable chapter's True with a False would make the
    reader, the epub and prune (phase 2) believe the source has no content.
    """
    if bodies is None:
        return
    for item in incoming:
        if item.has_content is not None or item.body_ref is _KEEP:
            # A refused body name names no file, so it cannot say the body is empty either.
            continue
        body = (
            bodies.get(item.body_ref)
            if isinstance(item.body_ref, str) and item.body_ref
            else None
        )
        item.has_content = bool(body) and chapter_utils.chapter_dict_has_content(
            cast(dict[str, Any], body)
        )


def _read_bodies(source_dir: str, incoming: list[_Incoming]) -> dict[str, Any] | None:
    """The bodies the record does not decide, in one streamed read.

    Asked for by ``body_ref``, not by position: a v3 body is ``json/<sha1(key)[:16]>.json``,
    so a position-named lookup would read nothing. Returns ``None`` when the source could not
    be read: a busy or unreadable source must not fail the import, and must not be taken for a
    source whose bodies are all empty.
    """
    wanted = {
        item.body_ref
        for item in incoming
        if item.has_content is None and isinstance(item.body_ref, str)
    }
    if not wanted:
        return {}
    try:
        return dict(chapter_utils.iter_source_chapters(source_dir, wanted_names=wanted))  # type: ignore[no-untyped-call]  # iter_source_chapters is untyped in utils.chapter_utils (cross-group)
    except chapter_utils.SourceLockTimeout as error:
        # A crawl is compressing the source: transient, so not an issue report.
        logger.warning(
            "Import: source busy, no bodies used for %s: %s", source_dir, error
        )
    except (chapter_utils.ChapterReadError, OSError) as error:
        # A failed archive read is not an empty source: the stored flags stand, and the next
        # import recomputes them.
        logger.error("Import: body read gave nothing for %s: %s", source_dir, error)
    return None


# ---------------------------------------------------------------------------------------
# Anomaly guard
# ---------------------------------------------------------------------------------------


def _check_anomaly(
    existing_rows: list[Chapter],
    incoming: list[_Incoming],
    record: Record,
    target: _Target,
) -> None:
    """Raise ``ImportSkipped`` when this crawl's table of contents looks wrong.

    Three rules, no per-source threshold: the table of contents drops to 0; a source of 20+
    chapters comes back with fewer than half; the median ``word_count`` of the chapters this
    crawl downloaded is below 30 % of the source's existing median. The word rule needs 5
    counted chapters on each side to mean anything. A rate-limited crawl stands the guard down
    — a burst of 429s is not a broken site.

    The half ratio and the medians are measured against **the rows the previous table of
    contents described**, never against every ``Chapter`` row: a kept orphan carries user
    data and sits at its old position above N on every later crawl, so counting it would make a
    source that once dropped a chapter be skipped for good, silently. Those rows are what this
    crawl matched or collided with, plus the rows it drops (the unmatched ones no user data
    holds on to). That is why the match is computed here, before anything is written: it is a
    read, and nothing else in this module needs it earlier.
    """
    if record.crawl.rate_limited:
        return
    if not existing_rows:
        return  # nothing to protect: a first import cannot lose data
    if not incoming:
        raise ImportSkipped(
            "the table of contents came back empty", target.external_source.pk
        )
    pairs, _key_of, stale = _match_rows(incoming, existing_rows, target.existing)
    matched_pks = {row.pk for row in pairs.values()}
    stale_pks = {row.pk for row in stale}
    orphans = [
        row
        for row in existing_rows
        if row.pk not in matched_pks and row.pk not in stale_pks
    ]
    kept = _protected_by_user_data([row.pk for row in orphans])
    described = (
        list(pairs.values()) + stale + [row for row in orphans if row.pk not in kept]
    )
    if (
        len(existing_rows) >= ANOMALY_MIN_CHAPTERS
        and len(incoming) < len(described) / 2
    ):
        raise ImportSkipped(
            f"{len(incoming)} chapters for the {len(described)} the previous table of "
            "contents described (under half)",
            target.external_source.pk,
        )
    downloaded = [item.word_count for item in incoming if item.word_count is not None]
    existing_counts = [
        row.word_count for row in described if row.word_count is not None
    ]
    if (
        len(downloaded) < ANOMALY_WORD_SAMPLE
        or len(existing_counts) < ANOMALY_WORD_SAMPLE
    ):
        return
    # An incremental crawl carries `word_count` over for every reused body, so this rule
    # can only fire on a crawl that re-fetched the bodies.
    downloaded_median = statistics.median(downloaded)
    existing_median = statistics.median(existing_counts)
    if downloaded_median < ANOMALY_WORD_RATIO * existing_median:
        raise ImportSkipped(
            f"median word count {downloaded_median:g} against {existing_median:g} existing "
            f"(under {ANOMALY_WORD_RATIO:.0%})",
            target.external_source.pk,
        )


def _record_anomaly(external_source_pk: int | None) -> None:
    """Record the guard's decision on the site's health counters.

    Written after the import's transaction unwound, so it survives the rollback that keeps the
    old data. A caller that wraps the import in a transaction of its own (``run_import``) loses
    the write with it: the data is kept either way, and the next crawl repeats the anomaly.
    This writes the counter and the failure kind the guard itself knows.
    """
    if external_source_pk is None:
        return
    now = timezone.now()
    ExternalSource.objects.filter(pk=external_source_pk).update(
        consecutive_failures=F("consecutive_failures") + 1,
        failing_since=Case(
            When(failing_since__isnull=True, then=Value(now)),
            default=F("failing_since"),
            output_field=DateTimeField(),
        ),
        last_failure_kind="anomaly",
    )


# ---------------------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------------------


def _resolve_target(
    record: Record, source_dir: str, added_by: CustomUser | None
) -> _Target:
    """The novel, its ``ExternalSource`` and the row this import updates (or None).

    Lookup rule: an existing ``NovelFromSource`` keeps its ``ExternalSource``; only a new
    row looks one up, by the record's ``source_key`` (normalized, as ``sync_source_registry``
    compares keys).
    """
    output_path = settings.LNCRAWL_OUTPUT_PATH
    if not output_path.endswith(os.path.sep):
        output_path += os.path.sep
    novel_path = os.path.relpath(os.path.dirname(source_dir), output_path)
    novel_slug = slugify(os.path.basename(novel_path), max_length=255)

    novel = NovelFromSource.resolve_existing_novel(novel_path)  # type: ignore[no-untyped-call]  # resolve_existing_novel is untyped in models (cross-group)
    if novel is None:
        novel, _created = Novel.objects.get_or_create(
            slug=novel_slug,
            defaults={"novel_path": novel_path, "added_by": added_by},
        )

    source_url = _truncate(record.novel.url)
    site = lncrawler_paths.site_name_from_folder(os.path.basename(source_dir))
    lookup = Q(external_source__source_name=site)
    source_key = normalize_source_name(record.novel.source_key)
    if source_key:
        lookup |= Q(external_source__key=source_key)

    existing = (
        NovelFromSource.objects.select_for_update()
        .filter(novel=novel, source_url=source_url)
        .order_by("pk")
        .first()
    )
    if existing is None:
        # The same site may already list this work under another URL: one site can carry a web
        # novel and a light novel of one title, so the title's edition decides between them.
        title = record.novel.title
        crawled_edition = _edition(record)
        for candidate in (
            NovelFromSource.objects.select_for_update()
            .filter(novel=novel)
            .filter(lookup)
            .order_by("pk")
        ):
            # The title's own edition comes before the stored one: an LN title must not adopt
            # the WN row's label (``title_signals.same_work``).
            incoming_edition = (
                crawled_edition or edition_label_from_title(title) or candidate.edition  # type: ignore[no-untyped-call]  # edition_label_from_title is untyped in utils.title_signals (cross-group)
            )
            if same_work(candidate.title, candidate.edition, title, incoming_edition):  # type: ignore[no-untyped-call]  # same_work is untyped in utils.title_signals (cross-group)
                existing = candidate
                break

    external_source = (
        existing.external_source
        if existing is not None
        else _external_source_for(source_key)
    )
    return _Target(
        novel=novel,
        novel_path=novel_path,
        output_path=output_path,
        source_dir=source_dir,
        external_source=external_source,
        existing=existing,
    )


def _external_source_for(source_key: str) -> ExternalSource:
    """The ``ExternalSource`` of a brand-new row.

    A v3 record gives the site's identity (``NovelRecord.source_key`` is non-empty), so the
    row is looked up by ``key`` and created under it; a site that already has a row under
    that name but with no key (filled once) is reused rather than duplicated. There is
    no folder-name resolution: a v2 file, the only record without a key, is refused by
    ``read_record`` and never reaches here.
    """
    row = ExternalSource.objects.filter(key=source_key).first()
    if row is not None:
        return row
    try:
        with transaction.atomic():
            return ExternalSource.objects.get_or_create(
                key=source_key, defaults={"source_name": source_key}
            )[0]
    except Exception:
        row = ExternalSource.objects.filter(source_name=source_key).first()
        if row is None:
            raise
        logger.warning(
            "The site %r already exists under that name with no key; the import reuses it",
            source_key,
        )
        return row


def _edition(record: Record) -> str:
    """The crawler's own edition label."""
    return str(record.novel.edition or "").strip()[:100]


def _editors(record: Record) -> list[str]:
    """The crawler's editors."""
    return [str(name).strip() for name in record.novel.editors if str(name).strip()]


def _status(record: Record) -> str:
    """``NovelFromSource.status``: the state readers filter on, from the two statuses.

    The record may state the original's status and the translation's; the translation
    goes first. The crawler's own ``Hiatus`` maps to ``On Hiatus``, here too so no
    hand-written file can slip through.
    """
    for value in (record.novel.translation_status, record.novel.original_status):
        if value:
            return "On Hiatus" if value == "Hiatus" else value
    return "Unknown"


def _write_source(
    target: _Target, record: Record, incoming: list[_Incoming]
) -> tuple[NovelFromSource, int, bool]:
    """Write the ``NovelFromSource`` row and its metadata; return ``(row, count before, cover changed)``.

    The chapter rows are written separately and last-but-one: this is everything else the
    record states — the row, its people, tags, titles and volumes.
    """
    novel_meta = record.novel
    title = novel_meta.title
    if not title:
        raise ValueError("The meta.json file does not contain a novel title")

    crawled_edition = _edition(record)
    edition = crawled_edition or edition_label_from_title(title)  # type: ignore[no-untyped-call]  # edition_label_from_title is untyped in utils.title_signals (cross-group)
    novel_from_source = target.existing
    if novel_from_source is None:
        novel_from_source = NovelFromSource(novel=target.novel)
    count_before = novel_from_source.chapters_count or 0
    cover_before = (novel_from_source.cover_file, novel_from_source.cover_url)

    if not crawled_edition and novel_from_source.pk and novel_from_source.edition:
        # A meta.json without an edition says nothing against the label the row already carries.
        edition = novel_from_source.edition

    # Store the files under the canonical novel folder (and keep an update in the folder it
    # already lives in). Runs before any row is deleted: a folder owned by another source
    # refuses the import outright.
    source_dir, source_folder = NovelFromSource._consolidate_source_directory(  # type: ignore[no-untyped-call]  # _consolidate_source_directory is untyped in models (cross-group)
        source_dir=target.source_dir,
        output_path=target.output_path,
        novel=target.novel,
        existing_source=novel_from_source if novel_from_source.pk else None,
        title=title,
        edition=edition,
    )

    source_url = _truncate(novel_meta.url)
    if novel_from_source.pk:
        # Drop a legacy duplicate alias row that would violate (novel, source_url).
        for duplicate in NovelFromSource.objects.filter(
            novel=target.novel, source_url=source_url
        ).exclude(pk=novel_from_source.pk):
            duplicate.delete()
    source_slug = slugify(os.path.basename(source_dir))

    age_rating = novel_meta.age_rating or "all"
    novel_from_source.novel = target.novel
    novel_from_source.source_url = source_url
    novel_from_source.external_source = target.external_source
    novel_from_source.title = _truncate(title)
    novel_from_source.edition = edition
    novel_from_source.source_slug = NovelFromSource.unique_source_slug(  # type: ignore[no-untyped-call]  # unique_source_slug is untyped in models (cross-group)
        target.novel, _truncate(source_slug, 100), exclude_pk=novel_from_source.pk
    )
    novel_from_source.source_folder = _truncate(source_folder)
    # Only keep the cover if the file actually exists: the crawler no longer writes a
    # placeholder cover, so a missing cover.jpg must stay NULL.
    novel_from_source.cover_file = None
    if os.path.isfile(os.path.join(source_dir, "cover.jpg")):
        novel_from_source.cover_file = "cover.jpg"
    novel_from_source.cover_url = _truncate(novel_meta.cover_url or "")
    novel_from_source.language = novel_meta.language or "en"
    novel_from_source.status = _status(record)
    novel_from_source.synopsis = novel_meta.synopsis or ""
    novel_from_source.adult_from_source = age_rating == "r18"
    # Effective flag; _set_source_tags recomputes it once the new tags are linked.
    novel_from_source.is_adult = novel_from_source.adult_from_source or (
        novel_from_source.pk is not None
        and novel_from_source.tags.filter(is_adult=True).exists()
    )
    novel_from_source.original_publisher = _truncate(
        novel_meta.original_publisher or ""
    )
    novel_from_source.english_publisher = _truncate(novel_meta.english_publisher or "")
    novel_from_source.novelupdates_url = _truncate(novel_meta.novelupdates_url or "")
    novel_from_source.last_chapter_update = timezone.now()
    novel_from_source.source_version = novel_meta.source_version
    novel_from_source.work_type = novel_meta.work_type
    novel_from_source.translation_type = novel_meta.translation_type
    novel_from_source.original_language = novel_meta.original_language or None
    novel_from_source.original_status = novel_meta.original_status or None
    novel_from_source.translation_status = novel_meta.translation_status or None
    novel_from_source.age_rating = age_rating
    novel_from_source.year = novel_meta.year
    novel_from_source.source_rating = novel_meta.source_rating
    novel_from_source.source_views = novel_meta.source_views or 0
    # The content upgrade is what makes the row v3.
    novel_from_source.model_version = 3
    if novel_from_source.pk is None:
        novel_from_source.save()
    else:
        # Not the chapter stats: this row was loaded before the chapters below change, so a
        # full save would write their old values back.
        novel_from_source.save(
            update_fields=[
                "novel",
                "source_url",
                "external_source",
                "title",
                "edition",
                "source_slug",
                "source_folder",
                "cover_file",
                "cover_url",
                "language",
                "status",
                "synopsis",
                "adult_from_source",
                "is_adult",
                "original_publisher",
                "english_publisher",
                "novelupdates_url",
                "last_chapter_update",
                "source_version",
                "work_type",
                "translation_type",
                "original_language",
                "original_status",
                "translation_status",
                "age_rating",
                "year",
                "source_rating",
                "source_views",
                "model_version",
                "updated_at",
            ]
        )
    # The flag just saved decides the novel's: refresh it now, not only once the tags are linked.
    sources_models.refresh_novel_adult([target.novel.pk])  # type: ignore[no-untyped-call]  # refresh_novel_adult is untyped in models (cross-group)
    refresh_naming(target.novel)

    _write_people(novel_from_source, record)
    _write_titles(novel_from_source, record)
    _write_volumes(novel_from_source, record, incoming)

    cover_after = (novel_from_source.cover_file, novel_from_source.cover_url)
    return novel_from_source, count_before, cover_after != cover_before


def _write_people(novel_from_source: NovelFromSource, record: Record) -> None:
    """Authors, editors, translators and tags (the record's ``groups[]`` are the translators)."""
    novel_meta = record.novel
    try:
        _set_source_authors(novel_from_source, novel_meta.authors)

    except AuthorImportError:
        # Authors are metadata: never let them block the chapters and titles.
        logger.warning(
            "Skipped authors for source %s: they kept changing during import",
            novel_from_source.pk,
        )

    _set_names(novel_from_source.editors, Editor, _editors(record))
    _set_names(novel_from_source.translators, Translator, novel_meta.groups)

    # Every name the site showed is a tag; the record's genres[] additionally links
    # the subset the site put in its genre box (genres ⊆ tags, resolved in the same attempt).
    tags = list(novel_meta.tags)
    tags.extend(name for name in novel_meta.genres if name not in tags)
    try:
        sources_models._set_source_tags(
            novel_from_source, tags, genre_names=list(novel_meta.genres)
        )
    except TagImportError:
        logger.warning(
            "Skipped tags for source %s: they kept changing during import",
            novel_from_source.pk,
        )
    # The source's flag is final now; its duplicates, if any, were deleted from this novel.
    sources_models.refresh_novel_adult([novel_from_source.novel_id])  # type: ignore[no-untyped-call]  # refresh_novel_adult is untyped in models (cross-group)


def _set_names(manager: Any, model: Any, names: Iterable[str]) -> None:
    """Replace a name-only M2M with ``names``, writing nothing when the set is unchanged."""
    names = [name for name in names if name]
    current = sorted(manager.values_list("name", flat=True))
    if current == sorted(set(names)):
        return
    manager.clear()
    for name in names:
        obj, _created = model.objects.get_or_create(name=name)
        manager.add(obj)


def _write_titles(novel_from_source: NovelFromSource, record: Record) -> None:
    """The alternative titles (a plain list in the record, one row per name)."""
    manager = novel_from_source.alternative_titles
    names = [_truncate(name) for name in record.novel.alternative_titles if name]
    current = sorted(manager.values_list("name", flat=True))
    if current == sorted(set(names)):
        return
    manager.clear()
    for name in names:
        title, _created = AlternativeTitle.objects.get_or_create(name=name)
        manager.add(title)


def _write_volumes(
    novel_from_source: NovelFromSource, record: Record, incoming: list[_Incoming]
) -> None:
    """The volumes the record states, and the ones it no longer lists.

    ``start_chapter``/``final_chapter``/``chapter_count`` have no record field (like the
    chapter images): they are derived from the incoming chapter list, which states the same
    thing, so the columns stay filled.
    """
    spans = _volume_spans(incoming)
    volume_ids: list[int] = []
    for volume in record.volumes:
        if volume.id is None:
            # A volume row is identified by the id its chapters point at; without one it can
            # never be reached by a chapter.
            continue
        start, final, count = spans.get(volume.id, (None, None, 0))
        Volume.objects.update_or_create(
            novel_from_source=novel_from_source,
            volume_id=volume.id,
            defaults={
                "title": _truncate(volume.title or f"Volume {volume.id}"),
                "number": volume.number,
                "synopsis": volume.synopsis,
                "release_date": volume.release_date,
                "isbn": volume.isbn,
                "start_chapter": start,
                "final_chapter": final,
                "chapter_count": count,
            },
        )
        volume_ids.append(volume.id)
    if volume_ids:
        Volume.objects.filter(novel_from_source=novel_from_source).exclude(
            volume_id__in=volume_ids
        ).delete()


def _volume_spans(
    incoming: list[_Incoming],
) -> dict[int, tuple[int, int, int]]:
    """``{volume id: (first position, last position, chapter count)}`` from the incoming list."""
    spans: dict[int, tuple[int, int, int]] = {}
    for item in incoming:
        if not item.volume:
            continue
        start, final, count = spans.get(item.volume, (item.position, item.position, 0))
        spans[item.volume] = (
            min(start, item.position),
            max(final, item.position),
            count + 1,
        )
    return spans


# ---------------------------------------------------------------------------------------
# Chapters
# ---------------------------------------------------------------------------------------


def _write_chapters(
    novel_from_source: NovelFromSource,
    incoming: list[_Incoming],
    existing_rows: list[Chapter],
) -> None:
    """Match, renumber, repoint and delete the source's chapters."""
    pairs, key_of, stale = _match_rows(incoming, existing_rows, novel_from_source)
    matched_pks = {row.pk for row in pairs.values()}
    stale_pks = {row.pk for row in stale}
    orphans = [
        row
        for row in existing_rows
        if row.pk not in matched_pks and row.pk not in stale_pks
    ]
    # Rows no incoming chapter claims (a chapter removed from the tail of the source). They
    # keep their old position above N when they carry user data, and are deleted when they do
    # not: the anomaly guard above already kept a source that shrank by more than half intact.

    new_rows: list[Chapter] = []
    created: dict[int, int] = {}
    for index, item in enumerate(incoming):
        if index in pairs:
            continue
        fields = _desired_fields(None, item)
        created[index] = len(new_rows)
        new_rows.append(Chapter(novel_from_source=novel_from_source, **fields))
    if new_rows:
        Chapter.objects.bulk_create(new_rows)

    written = {index: row for index, row in pairs.items()}
    for index, offset in created.items():
        written[index] = new_rows[offset]

    if stale:
        _repoint_stale(stale, incoming, written)
    if orphans:
        _prune_orphans(orphans, key_of)
    _update_matched(pairs, incoming)
    _write_fingerprints(novel_from_source, incoming, written)


def _match_rows(
    incoming: list[_Incoming],
    existing_rows: list[Chapter],
    novel_from_source: NovelFromSource | None,
) -> tuple[dict[int, Chapter], dict[int, str], list[Chapter]]:
    """``(pairs, key_of, stale)`` for this crawl against ``existing_rows``.

    ``stale`` is an unmatched row whose position an incoming chapter claims. Nothing is
    written, so the anomaly guard can ask before the import writes anything and
    ``_write_chapters`` can ask again on the rows as they stand after the metadata write.
    """
    key_of: dict[int, str] = {row.pk: row.key for row in existing_rows if row.key}
    key_of.update(_keyless_keys(existing_rows, novel_from_source))
    pairs = _match(incoming, existing_rows, key_of, novel_from_source)
    matched_pks = {row.pk for row in pairs.values()}
    incoming_positions = {item.position for item in incoming}
    stale = [
        row
        for row in existing_rows
        if row.pk not in matched_pks and row.chapter_id in incoming_positions
    ]
    return pairs, key_of, stale


def _source_key_builder(
    novel_from_source: NovelFromSource | None,
) -> Callable[[str], str | None]:
    """The chapter-key builder of a source: its own ``chapter_key`` override, else the default.

    The class is resolved the way ``verify`` resolves one by key
    (``verify.sources.build_crawler_class``, which goes through
    ``lncrawl.core.sources.get_crawler_by_url``/``load_sources``) — no second registry path.
    The instance is made without ``__init__``: ``chapter_key`` is a class-level hook (a
    bound instance method, a ``staticmethod``, or the default), and running a crawl's
    constructor/`initialize` just to read it could touch the network. Any resolution
    failure (a disabled or unregistered source, a class that cannot be made) falls back to
    the module default silently: keyless rows of such sources are never re-crawled, and the
    import must never fail on this.
    """
    if novel_from_source is None:
        return chapter_key
    try:
        external_source = getattr(novel_from_source, "external_source", None)
        if external_source is None:
            return chapter_key
        spec = getattr(external_source, "key", "") or getattr(
            external_source, "source_name", ""
        )
        if not spec:
            return chapter_key
        from ..verify.sources import build_crawler_class

        cls = build_crawler_class(spec)
        builder = getattr(object.__new__(cls), "chapter_key", None)
    except Exception:  # noqa: BLE001 -- any resolution failure falls back to the default builder, per docstring
        return chapter_key
    return cast(Callable[[str], str | None], builder) if builder else chapter_key


def _keyless_keys(
    rows: list[Chapter], novel_from_source: NovelFromSource | None = None
) -> dict[int, str]:
    """The key of every row that has none yet, computed from its URL.

    The source's own ``chapter_key`` override when it defines one (``_source_key_builder``),
    else the module-level ``lncrawl.core.keys.chapter_key``: a keyless row
    fills its key on the next crawl, computed exactly as a crawl computes it, so the
    incoming chapter then matches by key. Two rows can compute the same key: the higher
    position gets ``<key>#<position>``, as the collision rule says, so the unique
    index holds and no source is blocked.
    """
    keyless = [row for row in rows if not row.key]
    if not keyless:
        return {}
    builder = _source_key_builder(novel_from_source)
    taken: set[str] = {row.key for row in rows if row.key}
    computed: dict[int, str] = {}
    for row in sorted(keyless, key=lambda row: row.chapter_id):
        if not row.url:
            continue
        try:
            key = builder(row.url) or None
        except Exception:  # noqa: BLE001 -- a source hook that cannot key this URL falls back to the default, per comment below
            # A source hook that cannot key this URL must not fail the import: the default
            # builder keys it exactly as a crawl without the override would have.
            key = chapter_key(row.url) or None
        if key is None:
            continue
        if key in taken:
            key = f"{key}#{row.chapter_id}"
        taken.add(key)
        computed[row.pk] = key
    return computed


def _match(
    incoming: list[_Incoming],
    rows: list[Chapter],
    key_of: dict[int, str],
    novel_from_source: NovelFromSource | None,
) -> dict[int, Chapter]:
    """``{incoming index: row}`` for the chapters this crawl recognised.

    ``key`` first, then the fingerprint, then equal number and title. Every fallback
    matches 1:1 both ways, so a signal that leaves a choice matches nothing.
    """
    used: set[int] = set()
    pairs: dict[int, Chapter] = {}
    by_key: dict[str, list[Chapter]] = defaultdict(list)
    for row in rows:
        key = key_of.get(row.pk)
        if key:
            by_key[key].append(row)
    for index, item in enumerate(incoming):
        free = [row for row in by_key.get(item.key, ()) if row.pk not in used]
        if len(free) == 1:
            pairs[index] = free[0]
            used.add(free[0].pk)

    def remaining() -> tuple[list[int], list[Chapter]]:
        indexes = [index for index in range(len(incoming)) if index not in pairs]
        rows_left = [row for row in rows if row.pk not in used]
        return indexes, rows_left

    indexes, rows_left = remaining()
    if indexes:
        _take(
            _fingerprint_candidates(incoming, indexes, rows_left, novel_from_source),
            rows_left,
            pairs,
            used,
        )

    indexes, rows_left = remaining()
    if indexes:
        _take(
            _number_title_candidates(incoming, indexes, rows_left),
            rows_left,
            pairs,
            used,
        )
    return pairs


def _take(
    candidates: dict[int, set[int]],
    rows: list[Chapter],
    pairs: dict[int, Chapter],
    used: set[int],
) -> None:
    """Match the 1:1 pairs of ``{index: {row pks}}`` into ``pairs``."""
    reverse: dict[int, set[int]] = defaultdict(set)
    for index, pks in candidates.items():
        for pk in pks:
            reverse[pk].add(index)
    by_pk: dict[int, Chapter] = {row.pk: row for row in rows}
    for index, pks in candidates.items():
        if len(pks) != 1:
            continue
        pk = next(iter(pks))
        if len(reverse[pk]) != 1:
            continue
        pairs[index] = by_pk[pk]
        used.add(pk)


def _fingerprint_candidates(
    incoming: list[_Incoming],
    indexes: list[int],
    rows: list[Chapter],
    novel_from_source: NovelFromSource | None,
) -> dict[int, set[int]]:
    """The fingerprint match: distance ≤ 3 and the length rule, 1:1 both ways."""
    stored: dict[int, tuple[int, int]] = {
        fingerprint.chapter_id: (
            cast(int, from_signed(fingerprint.fingerprint)),  # type: ignore[no-untyped-call]  # from_signed is untyped in lncrawl.core.fingerprint (cross-group)
            fingerprint.norm_length,
        )
        for fingerprint in ChapterFingerprint.objects.filter(
            chapter_id__in=[row.pk for row in rows]
        )
    }
    volume_numbers = _volume_numbers(novel_from_source)
    candidates: dict[int, set[int]] = {}
    for index in indexes:
        item = incoming[index]
        if item.fingerprint is None:
            continue
        pks = {
            row.pk
            for row in rows
            if row.pk in stored
            and near_duplicate(  # type: ignore[no-untyped-call]  # near_duplicate is untyped in lncrawl.core.fingerprint (cross-group)
                item.fingerprint, item.norm_length, stored[row.pk][0], stored[row.pk][1]
            )
        }
        if len(pks) > 1:
            # Several candidates are narrowed to those with the same (Volume.number,
            # number) when both chapters have them.
            pks = {
                row.pk
                for row in rows
                if row.pk in pks and _same_number(item, row, volume_numbers)
            }
        if pks:
            candidates[index] = pks
    return candidates


def _number_title_candidates(
    incoming: list[_Incoming], indexes: list[int], rows: list[Chapter]
) -> dict[int, set[int]]:
    """Equal ``number`` **and** equal title (lowercased, whitespace collapsed), 1:1 both ways."""
    candidates: dict[int, set[int]] = {}
    for index in indexes:
        item = incoming[index]
        if item.number is None:
            continue
        title = _norm_title(item.title)
        pks = {
            row.pk
            for row in rows
            if row.number is not None
            and row.number == item.number
            and _norm_title(row.title) == title
        }
        if pks:
            candidates[index] = pks
    return candidates


def _norm_title(title: str | None) -> str:
    return " ".join(str(title or "").lower().split())


def _volume_numbers(
    novel_from_source: NovelFromSource | None,
) -> dict[int, Decimal]:
    """``{volume id: Volume.number}`` for the narrowing rule."""
    return {
        volume_id: cast(Decimal, number)
        for volume_id, number in Volume.objects.filter(
            novel_from_source=novel_from_source, number__isnull=False
        ).values_list("volume_id", "number")
    }


def _same_number(
    item: _Incoming, row: Chapter, volume_numbers: dict[int, Decimal]
) -> bool:
    if item.number is None or row.number is None or row.number != item.number:
        return False
    return volume_numbers.get(item.volume or 0) is not None and (
        volume_numbers.get(item.volume or 0) == volume_numbers.get(row.volume or 0)
    )


def _desired_fields(row: Chapter | None, item: _Incoming) -> dict[str, Any]:
    """The fields this import wants on ``row`` (or on a new chapter), compared field by field.

    With ``row`` given, only the fields whose value differs are returned: that is the delta
    import, and a renumbering shows up here as a changed ``chapter_id``.
    """
    fields = {
        "chapter_id": item.position,
        "key": item.key,
        "url": item.url,
        "title": item.title,
        "volume": item.volume,
        "volume_title": item.volume_title,
        "number": item.number,
        "number_source": item.number_source,
        "kind": item.kind,
        "number_in_volume": item.number_in_volume,
        "published_at": item.published_at,
        "locked": item.locked,
        "word_count": _desired_word_count(row, item),
    }
    if item.has_content is not None:
        # Left out when neither the record nor a body read decided it (a failed read, a refused
        # body name): the stored value stands, and a new row takes the column's default.
        fields["has_content"] = bool(item.has_content)
    if item.body_ref is not _KEEP:
        fields["body_ref"] = item.body_ref
    if row is None:
        return fields
    return {
        name: value for name, value in fields.items() if getattr(row, name) != value
    }


def _desired_word_count(row: Chapter | None, item: _Incoming) -> int | None:
    """The count the crawler stored, or the stored one when the text it counted did not move.

    The position is not part of that: the count describes the body, and the body no longer
    moves with the position (``body_ref``), so renumbering a row must not drop its count
    — nothing would recount it once ``fingerprinted_at`` is set. Only a body that arrived
    (``has_content`` False, now True) invalidates the old count.
    """
    if item.word_count is not None:
        return item.word_count
    if row is None:
        return None
    moved = row.url != item.url or (not row.has_content and bool(item.has_content))
    return None if moved else row.word_count


def _update_matched(pairs: dict[int, Chapter], incoming: list[_Incoming]) -> None:
    """Update only the matched rows that changed, one statement per set of changed fields."""
    groups: dict[tuple[str, ...], list[tuple[Chapter, dict[str, Any]]]] = defaultdict(
        list
    )
    for index, row in pairs.items():
        changed = _desired_fields(row, incoming[index])
        if changed:
            groups[tuple(sorted(changed))].append((row, changed))
    for names, entries in groups.items():
        for row, changed in entries:
            for name, value in changed.items():
                setattr(row, name, value)
        bulk_update_chunked([row for row, _ in entries], list(names))


def _repoint_stale(
    stale: list[Chapter], incoming: list[_Incoming], written: dict[int, Chapter]
) -> None:
    """Move a stale row's user data to the chapter that took its position, then drop it.

    ``Comment.chapter`` is CASCADE and ``ReadingHistory.current_chapter`` SET_NULL, so deleting
    first would silently drop comments and wipe reading progress. The map is built from every
    chapter this import wrote — updated **and** new ones: under key matching, a new
    chapter really can take a stale row's position.

    """
    # Every stale row's position is claimed by an incoming chapter (that is how
    # ``_match_rows`` defines stale), and ``written`` holds a row for every incoming
    # index, so the lookups below always hit.
    by_position = {item.position: index for index, item in enumerate(incoming)}
    for row in stale:
        _repoint_user_data(row, written[by_position[row.chapter_id]])
    Chapter.objects.filter(pk__in=[row.pk for row in stale]).delete()


def _repoint_user_data(old: Chapter, new: Chapter) -> None:
    """Move the user data of ``old`` onto ``new`` (the two relations that cascade or nullify)."""
    from ..models import Comment, ReadingHistory

    Comment.objects.filter(chapter=old).update(chapter=new)
    ReadingHistory.objects.filter(current_chapter=old).update(current_chapter=new)


def _prune_orphans(orphans: list[Chapter], key_of: dict[int, str]) -> None:
    """Delete the orphans with no user data, keep the rest at their old position above N.

    The kept rows get their key filled from their URL but nothing else.
    """
    orphan_pks = [row.pk for row in orphans]
    with_user_data = _protected_by_user_data(orphan_pks)
    removable = [pk for pk in orphan_pks if pk not in with_user_data]
    kept = len(orphan_pks) - len(removable)
    if kept:
        logger.debug("Kept %s orphan chapters with user data", kept)
    if removable:
        Chapter.objects.filter(pk__in=removable).delete()
    written = []
    for row in orphans:
        if row.pk in removable:
            continue
        key = key_of.get(row.pk)
        if key and row.key != key:
            row.key = key
            written.append(row)
    if written:
        bulk_update_chunked(written, ["key"])


def _protected_by_user_data(pks: list[Any]) -> set[int]:
    """Which of ``pks`` some row a person wrote points at (the orphans the import keeps).

    Every reverse relation of ``Chapter`` protects a row, as today, except the fingerprint: it
    is derived data (``ChapterFingerprint``), not something a person wrote, and keeping an
    orphan for it would keep every chapter a source ever dropped once fingerprints exist.
    """
    if not pks:
        return set()
    protected: set[Any] = set()
    for relation in Chapter._meta.related_objects:
        if relation.related_model is ChapterFingerprint:
            continue
        field = relation.field.name
        protected.update(
            relation.related_model._default_manager.filter(
                **{f"{field}__in": pks}
            ).values_list(field, flat=True)
        )
    return cast(set[int], protected)


def _write_fingerprints(
    novel_from_source: NovelFromSource,
    incoming: list[_Incoming],
    written: dict[int, Chapter],
) -> None:
    """Insert, update or delete ``ChapterFingerprint`` rows.

    The trigger is the record's fingerprint against the stored one: a new chapter gets a row, a
    changed body upserts it, an unchanged one writes nothing, and a chapter that is no longer
    eligible has its row deleted. A renumbering never reaches here, because the chapter's pk
    does not change.
    """
    stored = {
        # `fingerprint.chapter_id` is ChapterFingerprint's **pk** (the attname of its one-to-one
        # to Chapter), not the position that `Chapter.chapter_id` holds everywhere else.
        fingerprint.chapter_id: fingerprint
        for fingerprint in ChapterFingerprint.objects.filter(
            chapter__novel_from_source=novel_from_source
        )
    }
    create: list[ChapterFingerprint] = []
    update: list[ChapterFingerprint] = []
    delete: list[Any] = []
    for index, row in written.items():
        item = incoming[index]
        current = stored.pop(row.pk, None)
        if item.fingerprint is None:
            if current is not None:
                delete.append(current.pk)
            continue
        signed = to_signed(item.fingerprint)  # type: ignore[no-untyped-call]  # to_signed is untyped in lncrawl.core.fingerprint (cross-group)
        if current is None:
            create.append(
                ChapterFingerprint(
                    chapter=row,
                    fingerprint=signed,
                    norm_length=cast(int, item.norm_length),
                )
            )
        elif (current.fingerprint, current.norm_length) != (signed, item.norm_length):
            current.fingerprint = signed
            current.norm_length = cast(int, item.norm_length)
            update.append(current)
    # Whatever is left belongs to orphans and stale rows: a stale row's row goes with its
    # cascade, an orphan's fingerprint is still true.
    if delete:
        ChapterFingerprint.objects.filter(pk__in=delete).delete()
    if create:
        ChapterFingerprint.objects.bulk_create(create)
    if update:
        ChapterFingerprint.objects.bulk_update(update, ["fingerprint", "norm_length"])
