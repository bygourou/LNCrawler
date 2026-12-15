"""
Novel split service.

Splitting is the inverse of merging: one ``Novel`` may actually hold two
different works (for example a light-novel and a web-novel version that were
folded together). A split extracts chosen sources into their own novel, either a
brand new one or an existing one, so the two works can be maintained separately.

The moved sources take their folders with them, which is what keeps the split
stable: the import pipeline identifies a novel by its folder name, so an update
of a moved source finds the new novel instead of re-joining the old one.
"""

import logging
import os
from dataclasses import dataclass, field
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import prefetch_related_objects

from lncrawler_api.models import Novel, NovelAlias, NovelFromSource, ReadingHistory
from lncrawler_api.services.folder_guard import locked_move
from lncrawler_api.services.novel_naming import refresh_naming
from lncrawler_api.services.novel_operations import (
    FileJournal,
    FileOperationError,
    dedupe_source,
    file_journal,
    find_duplicate,
    move_source_to_novel,
    recount_comment_count,
    source_completeness,
)
from lncrawler_api.utils.slug import slugify

logger = logging.getLogger(__name__)


class SplitError(Exception):
    """Raised when a split request is invalid."""


@dataclass
class SplitPlan:
    novel: Novel
    sources: list[NovelFromSource]
    remaining_sources: list[NovelFromSource]
    target_novel: Novel | None = None
    new_slug: str = ""
    moves: list[NovelFromSource] = field(default_factory=list)
    dedupes: list[tuple[NovelFromSource, NovelFromSource, NovelFromSource]] = field(
        default_factory=list
    )
    removed_aliases: list[str] = field(default_factory=list)
    reading_history: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def creates_novel(self) -> bool:
        return self.target_novel is None


def _validate_selection(
    novel: Novel, sources: list[NovelFromSource]
) -> list[NovelFromSource]:
    """Ensure the selection is coherent and leaves the original usable."""
    all_sources = list(novel.sources.all())  # ty: ignore[missing-attribute]  # reverse FK/M2M relation (django-stubs knows it; ty has no Django plugin)
    all_ids = {s.pk for s in all_sources}
    selected_ids = {s.pk for s in sources}

    if not sources:
        raise SplitError("Select at least one source to move.")
    if not selected_ids.issubset(all_ids):
        raise SplitError("All selected sources must belong to the novel being split.")

    remaining = [s for s in all_sources if s.pk not in selected_ids]
    if not remaining:
        raise SplitError("At least one source must stay on the original novel.")
    return remaining


def _resolve_new_slug(novel: Novel, new_slug: str | None) -> str:
    # The slug becomes the folder name, and imports re-derive it with
    # ``slugify``: normalizing here keeps the two from ever diverging.
    new_slug = slugify((new_slug or "").strip())
    if not new_slug:
        raise SplitError("Give the new novel a slug.")
    if new_slug == novel.slug:
        raise SplitError(
            "The new novel's slug must differ from the original novel's slug."
        )
    if Novel.objects.filter(slug=new_slug).exists():
        raise SplitError(f"A novel with slug '{new_slug}' already exists.")
    return new_slug


def build_split_plan(
    novel: Novel,
    sources: list[NovelFromSource],
    new_slug: str = "",
    target_novel: Novel | None = None,
    novel_id: UUID | None = None,
) -> SplitPlan:
    """Inspect a split/move without changing anything, for the admin preview.

    ``novel_id``, when given, is the primary key the new novel will take: refused when a
    novel already has it.
    """
    remaining = _validate_selection(novel, sources)
    if novel_id and Novel.objects.filter(pk=novel_id).exists():
        raise SplitError("The novel's id is taken.")

    plan = SplitPlan(
        novel=novel,
        sources=list(sources),
        remaining_sources=remaining,
    )
    plan.reading_history = ReadingHistory.objects.filter(
        source__in=[s.pk for s in sources]
    ).count()
    plan.warnings.append(
        "Novel-level stats, comments, reviews and bookmarks stay on the original novel."
    )

    if target_novel is None:
        plan.new_slug = _resolve_new_slug(novel, new_slug)
        plan.removed_aliases = list(
            NovelAlias.objects.filter(slug=plan.new_slug).values_list("slug", flat=True)
        )
        if plan.removed_aliases:
            plan.warnings.append(
                f"Redirect '{plan.new_slug}' will be removed because it becomes a "
                f"real novel."
            )
        plan.moves = list(sources)
        return plan

    if target_novel.pk == novel.pk:
        raise SplitError("Choose a different novel to move the sources into.")
    plan.target_novel = target_novel
    for source in sources:
        duplicate = find_duplicate(target_novel, source)
        if duplicate is None:
            plan.moves.append(source)
            continue
        winner = (
            source
            if source_completeness(source) > source_completeness(duplicate)
            else duplicate
        )
        plan.dedupes.append((source, duplicate, winner))
        if winner is duplicate:
            plan.warnings.append(
                f"'{source.title}' has less content than '{duplicate.title}' in "
                f"'{target_novel}' and will be discarded."
            )
    return plan


def _is_newer(a: ReadingHistory, b: ReadingHistory) -> bool:
    if a.last_read_at is None:
        return False
    if b.last_read_at is None:
        return True
    return a.last_read_at > b.last_read_at


def _repoint_reading_history(original_novel: Novel, target_novel: Novel) -> None:
    """Follow sources that changed novel so reading history stays truthful.

    A history row is unique per (user, novel); when a user already has a row on
    the target novel we keep the most recently read one and drop the other.
    """
    rows = list(
        ReadingHistory.objects.filter(
            novel=original_novel, source__novel=target_novel
        ).select_related("source")
    )
    for row in rows:
        conflict = (
            ReadingHistory.objects.filter(user_id=row.user_id, novel=target_novel)
            .exclude(pk=row.pk)
            .first()
        )
        if conflict is None:
            row.novel = target_novel
            row.save(update_fields=["novel"])
        elif _is_newer(row, conflict):
            conflict.delete()
            row.novel = target_novel
            row.save(update_fields=["novel"])
        else:
            row.delete()


def _run_target_moves(
    plan: SplitPlan,
    files: FileJournal,
    *,
    old_novel_path: str | None = None,
    target_novel_path: str | None = None,
) -> None:
    """Move/dedupe plan.sources into plan.target_novel."""
    target_novel = plan.target_novel
    assert target_novel is not None  # noqa: S101 -- only called for target-novel plans
    for source in plan.sources:
        duplicate = find_duplicate(target_novel, source)
        if duplicate is None:
            move_source_to_novel(
                source,
                target_novel,
                files=files,
                old_novel_path=old_novel_path,
                target_novel_path=target_novel_path,
            )
        elif source_completeness(source) > source_completeness(duplicate):
            dedupe_source(
                duplicate,
                source,
                files=files,
                dest_novel=target_novel,
            )
            move_source_to_novel(
                source,
                target_novel,
                files=files,
                old_novel_path=old_novel_path,
                target_novel_path=target_novel_path,
            )
        else:
            dedupe_source(
                source,
                duplicate,
                files=files,
                dest_novel=target_novel,
            )


def _reload_sources(sources: list[NovelFromSource]) -> list[NovelFromSource]:
    """Reload the selected sources in place. Called under the folder lock.

    The objects are the caller's: the move updates them, and callers read their new folder
    afterwards. A source that no longer exists is left as it is, and the selection check in
    ``build_split_plan`` refuses it.
    """
    fresh_by_pk = NovelFromSource.objects.in_bulk(
        [source.pk for source in sources if source.pk is not None]
    )
    for source in sources:
        fresh = fresh_by_pk.get(source.pk)
        if fresh is None:
            continue  # gone (or unsaved): left as it is, as a failed refresh did
        # Copy the fresh concrete values onto the caller's object, then drop
        # its cached relations the way refresh_from_db does; the prefetch
        # below repopulates the two FK caches it needs.
        for f in NovelFromSource._meta.concrete_fields:
            setattr(source, f.attname, getattr(fresh, f.attname))
        cache = getattr(source, "_prefetched_objects_cache", None)
        if isinstance(cache, dict):
            cache.clear()
        relations = (
            *NovelFromSource._meta.fields,
            *NovelFromSource._meta.related_objects,
        )
        for rel in relations:
            is_cached = getattr(rel, "is_cached", None)
            delete_cached_value = getattr(rel, "delete_cached_value", None)
            if (
                callable(is_cached)
                and is_cached(source)
                and callable(delete_cached_value)
            ):
                delete_cached_value(source)
    # Repopulate the FK caches the reload dropped, in two grouped queries.
    prefetch_related_objects(sources, "novel", "external_source")
    return sources


def split_novel(
    novel: Novel,
    sources: list[NovelFromSource],
    new_slug: str = "",
    novel_id: UUID | None = None,
) -> Novel:
    """Extract ``sources`` into a brand new novel and return it.

    ``novel_id`` gives the new novel that primary key: a merge undo restores the
    merged-away novel under its old id.
    """
    try:
        # Folder lock first: a crawl or another move of this novel waits or fails with FolderBusy.
        with locked_move(novel):
            # Re-read under the lock, so the plan and the folder names are current.
            novel.refresh_from_db(fields=["novel_path"])
            plan = build_split_plan(
                novel,
                _reload_sources(sources),
                new_slug=new_slug,
                novel_id=novel_id,
            )
            with file_journal() as files, transaction.atomic():
                # A real novel may not share a name with a merge redirect: imports check
                # aliases before the novel table, so a stale alias would re-join them.
                NovelAlias.objects.filter(slug=plan.new_slug).delete()
                target = Novel.objects.create(
                    **({"pk": novel_id} if novel_id else {}),
                    slug=plan.new_slug,
                    novel_path=plan.new_slug,
                )
                # The new novel folder is created here, explicitly and undoably: moves never create parents.
                files.mkdir(os.path.join(settings.LNCRAWL_OUTPUT_PATH, plan.new_slug))
                for source in plan.sources:
                    move_source_to_novel(
                        source,
                        target,
                        files=files,
                        old_novel_path=novel.novel_path,
                        target_novel_path=target.novel_path,
                    )

                _repoint_reading_history(novel, target)
                refresh_naming(novel)
                refresh_naming(target)
                recount_comment_count(novel)
                recount_comment_count(target)
                files.schedule()
    except FileOperationError as exc:
        raise SplitError(str(exc)) from exc

    # Slugs, not the novels: formatting a Novel lazily loads its canonical
    # source (__str__), one query per novel just to write a log line.
    logger.info(
        "Split %d source(s) from novel %s into new novel %s",
        len(plan.sources),
        novel.slug,
        target.slug,
    )
    return target


def move_sources(
    novel: Novel, sources: list[NovelFromSource], target_novel: Novel
) -> Novel:
    """Move ``sources`` from ``novel`` into an existing novel."""
    try:
        # Folder lock first: both novels, since their folders change.
        with locked_move(novel, target_novel):
            # Re-read under the lock, so the plan and the folder names are current.
            novel.refresh_from_db(fields=["novel_path"])
            target_novel.refresh_from_db(fields=["novel_path"])
            plan = build_split_plan(
                novel,
                _reload_sources(sources),
                target_novel=target_novel,
            )
            with file_journal() as files, transaction.atomic():
                _run_target_moves(
                    plan,
                    files,
                    old_novel_path=novel.novel_path,
                    target_novel_path=target_novel.novel_path,
                )
                _repoint_reading_history(novel, target_novel)
                refresh_naming(novel)
                refresh_naming(target_novel)
                recount_comment_count(novel)
                recount_comment_count(target_novel)
                files.schedule()
    except FileOperationError as exc:
        raise SplitError(str(exc)) from exc

    logger.info(
        "Moved %d source(s) from novel %s into novel %s",
        len(plan.sources),
        novel.slug,
        target_novel.slug,
    )
    return target_novel
