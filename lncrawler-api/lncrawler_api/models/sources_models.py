import logging
import os
from collections.abc import Collection, Iterable, Sequence
from contextlib import nullcontext
from functools import partial
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models, transaction
from django.db.models import Case, Count, Exists, F, OuterRef, Q, QuerySet, Value, When
from django.db.models.functions import Upper
from django.utils.text import slugify as django_slugify

from lncrawler_api.models.novels_models import (
    AlternativeTitle,
    Author,
    Editor,
    Novel,
    NovelAlias,
    Tag,
    Translator,
)

logger = logging.getLogger("lncrawler_api")
from lncrawler_api.db_functions import search_norm
from lncrawler_api.db_locks import lock_pks
from lncrawler_api.models.chapter_models import Chapter as Chapter  # noqa: PLC0414 -- explicit re-export for mypy
from lncrawler_api.models.chapter_models import Volume as Volume  # noqa: PLC0414 -- explicit re-export for mypy
from lncrawler_api.models.external_source_models import ExternalSource
from lncrawler_api.models.source_helpers import resolve_output_path
from lncrawler_api.utils import lncrawler_paths
from lncrawler_api.utils.slug import slugify
from lncrawler_api.utils.title_signals import edition_label_from_title

if TYPE_CHECKING:
    from auth_app.models import CustomUser
    from lncrawler_api.models.downloader_models import Job
from lncrawler_api.models.source_links import (
    TAG_IMPORT_ATTEMPTS,
    AuthorImportError,  # noqa: F401 -- accessed as sources_models.AuthorImportError by services.importer
    TagImportError,
    TagImportRetry,
    _set_source_authors,  # noqa: F401 -- accessed as sources_models._set_source_authors by services.importer
)

CHAPTER_BULK_CHUNK = 500


class SourceFolderConflict(Exception):
    """A source folder belongs to another source, so its import is refused."""


def _set_source_tags(
    novel_from_source: NovelFromSource,
    names: Iterable[str],
    genre_names: Iterable[str] | None = None,
) -> None:
    """Replace ``novel_from_source``'s tags with the tags named ``names``.

    ``genre_names`` (when given, possibly empty) also replaces the source's genres:
    resolved through the same tags in the same attempt, intersected with ``names``
    so ``genres ⊆ tags`` holds and merges are followed.

    Each attempt is its own transaction when called without an outer atomic, or a
    savepoint when called inside one: resolve the names, lock the sorted union of
    their tags in one statement, then link. If a tag was merged away in the
    meantime it is missing from the lock result; that attempt rolls back
    (releasing its locks) and the names are resolved again. Locks are never taken
    in two rounds, so two imports cannot wait on each other.

    Raises ``TagImportError`` when every attempt failed; the caller decides
    whether the rest of the import continues.
    """
    names = [name for name in names if name]
    for _ in range(TAG_IMPORT_ATTEMPTS):
        try:
            with transaction.atomic():
                tags = {}
                for name in names:
                    tag = Tag.resolve(name)
                    tags[tag.pk] = tag
                genre_tags = {}
                if genre_names is not None:
                    for name in genre_names:
                        if name:
                            tag = Tag.resolve(name)
                            genre_tags[tag.pk] = tag
                pks = sorted(tags)
                if lock_pks(Tag, sorted(set(tags) | set(genre_tags))) != set(  # ty: ignore[invalid-argument-type] -- concrete model class satisfies the _LockableModel protocol under django-stubs (mypy); ty does not
                    tags
                ) | set(genre_tags):
                    raise TagImportRetry()
                novel_from_source.tags.set([tags[pk] for pk in pks])
                if genre_names is not None:
                    genre_pks = sorted(set(genre_tags) & set(tags))
                    novel_from_source.genres.set([genre_tags[pk] for pk in genre_pks])
                is_adult = novel_from_source.adult_from_source or any(
                    tags[pk].is_adult for pk in pks
                )
                if is_adult != novel_from_source.is_adult:
                    novel_from_source.is_adult = is_adult
                    NovelFromSource.objects.filter(pk=novel_from_source.pk).update(
                        is_adult=is_adult
                    )
                    refresh_novel_adult([novel_from_source.novel_id])
                return
        except TagImportRetry:
            continue
    raise TagImportError(
        f"tags kept changing during import after {TAG_IMPORT_ATTEMPTS} attempts"
    )


def refresh_adult(
    queryset: QuerySet[NovelFromSource] | None = None,
) -> tuple[int, int]:
    """Recompute the effective ``is_adult`` of sources (all of them by default).

    A source is adult when its own flag (``adult_from_source``: meta.json or an
    admin) is set, or when it carries an R18 tag. Both directions are applied,
    so unflagging a tag clears the sources it alone made adult. The novels of
    the sources are then re-derived (see ``refresh_novel_adult``). Returns
    ``(flagged, cleared)``.
    """
    queryset = NovelFromSource.objects.all() if queryset is None else queryset
    novel_ids = set(queryset.order_by().values_list("novel_id", flat=True).distinct())
    r18_tag = NovelFromSource.tags.through.objects.filter(
        novelfromsource_id=OuterRef("pk"), tag__is_adult=True
    )
    computed = queryset.annotate(
        computed_adult=Case(
            When(adult_from_source=True, then=Value(True)),
            When(Exists(r18_tag), then=Value(True)),
            default=Value(False),
            output_field=models.BooleanField(),
        )
    )
    flagged = NovelFromSource.objects.filter(
        pk__in=computed.filter(computed_adult=True, is_adult=False).values("pk")
    ).update(is_adult=True)
    cleared = NovelFromSource.objects.filter(
        pk__in=computed.filter(computed_adult=False, is_adult=True).values("pk")
    ).update(is_adult=False)
    refresh_novel_adult(novel_ids)
    return flagged, cleared


def refresh_adult_for_tags(tag_pks: Collection[int]) -> tuple[int, int]:
    """``refresh_adult`` for the sources carrying any of ``tag_pks``, after
    those tags were flagged or unflagged R18 (or merged)."""
    if not tag_pks:
        return 0, 0
    return refresh_adult(NovelFromSource.objects.filter(tags__pk__in=tag_pks))


def _majority_adult_novels(
    novel_ids: Iterable[UUID] | None = None,
) -> QuerySet[NovelFromSource, Any]:
    """Subquery of the ids of the novels more than half of whose sources are adult.

    Restricted to ``novel_ids`` when given, so a refresh of a few novels does not
    group every source of the library.
    """
    sources = NovelFromSource.objects.order_by()
    if novel_ids is not None:
        sources = sources.filter(novel_id__in=novel_ids)
    return (
        sources.values("novel_id")
        .annotate(adult=Count("pk", filter=Q(is_adult=True)), total=Count("pk"))
        .filter(total__lt=2 * F("adult"))
        .values("novel_id")
    )


def refresh_novel_adult(novel_ids: Iterable[UUID] | None = None) -> int:
    """Recompute ``Novel.is_adult`` of ``novel_ids`` (all novels when None).

    The only place the adult rule of novels lives: a novel is adult when more
    than half of its sources are adult (their ``is_adult``, see ``refresh_adult``).
    Only the rows whose value changes are written. The writes that change a
    source's ``is_adult``, its novel or its existence call this for the novels
    they touch, synchronously; the hourly scheduler task (reconcile_novel_adult)
    repairs any drift a write missed. Returns the number of novels updated.
    """
    if novel_ids is not None:
        novel_ids = list(novel_ids)
        if not novel_ids:
            return 0
    novels = (
        Novel.objects.all()
        if novel_ids is None
        else Novel.objects.filter(pk__in=novel_ids)
    )
    adult = _majority_adult_novels(novel_ids)
    flagged = novels.filter(is_adult=False, pk__in=adult).update(is_adult=True)
    cleared = novels.filter(is_adult=True).exclude(pk__in=adult).update(is_adult=False)
    return flagged + cleared


def bulk_update_chunked(
    objects: Sequence[Chapter],
    fields: Iterable[str],
    chunk_size: int = CHAPTER_BULK_CHUNK,
) -> None:
    # Django's bulk_update builds one statement with a CASE/WHEN per row per
    # field; a large chapter list becomes a single multi-MB query that can OOM
    # the postgres backend. Chunk it. bulk_update has no batch_size argument.
    for start in range(0, len(objects), chunk_size):
        Chapter.objects.bulk_update(objects[start : start + chunk_size], list(fields))


class NovelFromSource(models.Model):
    """
    Represents a novel from a specific source with its metadata
    Maps directly to the structure found in meta.json files
    """

    STATUS_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("Ongoing", "Ongoing"),
        ("Completed", "Completed"),
        ("Unknown", "Unknown"),
        ("On Hiatus", "On Hiatus"),
        ("Cancelled", "Cancelled"),
    ]

    id = models.BigAutoField(primary_key=True)
    novel = models.ForeignKey(Novel, on_delete=models.CASCADE, related_name="sources")

    # Basic metadata
    title = models.CharField(max_length=500)
    # Accent/case-folded title for search (see utils/search.py).
    search_title = models.GeneratedField(
        expression=search_norm("title"),
        output_field=models.TextField(),
        db_persist=True,
    )
    # Free-form edition label supplied by the crawler (e.g. "Web Novel",
    # "Official translation"). Blank when unknown; see title_signals.effective_edition.
    edition = models.CharField(max_length=100, blank=True, default="")
    source_url = models.CharField(max_length=500)
    external_source = models.ForeignKey(
        ExternalSource, on_delete=models.CASCADE, related_name="novels"
    )
    source_slug = models.SlugField(max_length=100, blank=True)
    cover_url = models.CharField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Storage, as names only: the novel folder is Novel.novel_path, so a rename of
    # the novel folder changes that one field. The full paths are the read-only
    # properties source_path, cover_path, cover_min_path and overview_picture_path.
    source_folder = models.CharField(  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
        max_length=500, null=True, blank=True
    )  # folder name inside the novel folder
    cover_file = models.CharField(  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
        max_length=500, null=True, blank=True
    )  # file name inside the source folder
    cover_min_file = models.CharField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    overview_picture_file = models.CharField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # 64-bit dHash (16 hex chars) of the cover image, used to group the same
    # cover across sources/languages. Computed from cover.min.webp only for real
    # (non-placeholder) covers; NULL when there is no cover.
    cover_phash = models.CharField(max_length=16, null=True, blank=True, db_index=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # People relationships (many-to-many)
    authors = models.ManyToManyField(Author, related_name="novels", blank=True)
    editors = models.ManyToManyField(Editor, related_name="novels", blank=True)
    translators = models.ManyToManyField(Translator, related_name="novels", blank=True)

    # Additional metadata
    language = models.CharField(max_length=100, default="en")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="Unknown")
    synopsis = models.TextField(blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Categories (many-to-many)
    tags = models.ManyToManyField(Tag, related_name="novels", blank=True)
    # The record's genres[]: the subset of `tags` this site put in its genre box.
    # Invariant: genres ⊆ tags (the importer writes both from the same resolved tags).
    genres = models.ManyToManyField(Tag, related_name="genre_sources", blank=True)
    alternative_titles = models.ManyToManyField(
        AlternativeTitle, related_name="novels", blank=True
    )

    # Extra metadata fields that may be in the JSON
    # Effective adult flag, the one every query filters on. Derived: the
    # source's own flag OR any R18 tag (see refresh_adult). Never edit it directly.
    is_adult = models.BooleanField(default=False)
    # The source's own adult flag: the crawler's meta.json value, or an admin's.
    adult_from_source = models.BooleanField(default=False)
    original_publisher = models.CharField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    english_publisher = models.CharField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    novelupdates_url = models.URLField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    # Tracking
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_chapter_update = models.DateTimeField(null=True, blank=True)
    # Crawler source version of the last import (see Crawler.version).
    source_version = models.PositiveIntegerField(default=1)

    # --- v3 metadata ---------------------------------------------------
    # 2 = a row the structural upgrade has not rewritten yet, 3 = upgraded. The rows already
    # in the table read 2 with no rewrite (the migration adds the column with a temporary
    # default of 2 and drops it again); rows written from now on get 3 from Django — the v3
    # importer writes them, and `3.4` is only what rewrites the pre-window ones.
    model_version = models.SmallIntegerField(default=3)

    WORK_TYPE_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("web_novel", "Web novel"),
        ("light_novel", "Light novel"),
        ("published_novel", "Published novel"),
        ("fanfic", "Fanfic"),
        ("unknown", "Unknown"),
    ]
    TRANSLATION_TYPE_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("original", "Original"),
        ("fan_tl", "Fan translation"),
        ("official_tl", "Official translation"),
        ("mtl", "Machine translation"),
        ("unknown", "Unknown"),
    ]
    AGE_RATING_CHOICES: ClassVar[list[tuple[str, str]]] = [
        ("all", "All"),
        ("r15", "15+"),
        ("r18", "18+"),
    ]

    work_type = models.CharField(
        max_length=20, choices=WORK_TYPE_CHOICES, default="unknown"
    )
    translation_type = models.CharField(
        max_length=20, choices=TRANSLATION_TYPE_CHOICES, default="unknown"
    )
    # The language the work was written in, when the site says it (the served text's
    # language is `language`).
    original_language = models.CharField(max_length=100, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    # The work's and the translation's status, from the same values as `status` above; NULL
    # when the source says nothing (a source that reports one status leaves the other NULL).
    original_status = models.CharField(  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
        max_length=20, choices=STATUS_CHOICES, null=True, blank=True
    )
    translation_status = models.CharField(  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
        max_length=20, choices=STATUS_CHOICES, null=True, blank=True
    )
    age_rating = models.CharField(
        max_length=10, choices=AGE_RATING_CHOICES, default="all"
    )
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    # What the site itself shows: its rating and its own view counter (`total_views` below is
    # ours, and must stay the one every query reads).
    source_rating = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    source_views = models.BigIntegerField(default=0)
    # The fingerprint backfill's cursor: set when the pass has finished this
    # source, so a re-run skips it. `fingerprint_attempts` counts its failed reads; after a
    # few the source is marked done anyway and reported as unreadable.
    fingerprinted_at = models.DateTimeField(null=True, blank=True)
    fingerprint_attempts = models.PositiveSmallIntegerField(default=0)

    # All-time view count for this source. A rebuildable projection of
    # WeeklySourceView rows (incremented alongside the daily bucket on read),
    # kept as a column so lifetime totals are O(1) to read instead of a full
    # aggregation over the event table.
    total_views = models.BigIntegerField(default=0)

    # Voting fields
    upvotes = models.IntegerField(default=0)
    downvotes = models.IntegerField(default=0)

    # Chapter stats, written only by services/chapter_stats.py: readers use these
    # instead of counting chapters per request. Never set them directly.
    chapters_count = models.PositiveIntegerField(default=0)
    available_chapters_count = models.PositiveIntegerField(default=0)
    first_available_chapter = models.ForeignKey(
        "lncrawler_api.Chapter",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    latest_available_chapter = models.ForeignKey(
        "lncrawler_api.Chapter",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        unique_together = ("novel", "source_url")
        constraints: ClassVar[list[Any]] = [
            # Views look sources up by (novel, source_slug); two rows sharing a
            # slug would make that lookup raise MultipleObjectsReturned.
            models.UniqueConstraint(
                fields=["novel", "source_slug"],
                condition=~models.Q(source_slug=""),
                name="unique_source_slug_per_novel",
            ),
        ]
        indexes: ClassVar[list[Any]] = [
            models.Index(
                fields=["-last_chapter_update"], name="nfs_last_chapter_upd_idx"
            ),
            models.Index(fields=["language"], name="nfs_language_idx"),
            models.Index(fields=["-total_views"], name="nfs_total_views_idx"),
            GinIndex(
                OpClass(Upper("synopsis"), name="gin_trgm_ops"),
                name="nfs_synopsis_trgm_idx",
            ),
            GinIndex(
                fields=["search_title"],
                opclasses=["gin_trgm_ops"],
                name="nfs_search_title_trgm_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.title} ({self.external_source.source_name})"

    @property
    def source_path(self) -> str | None:
        """The source folder, relative to LNCRAWL_OUTPUT_PATH: ``<novel folder>/<source folder>``.

        None when the source has no folder. Computed, so it follows ``novel.novel_path``.
        """
        if not self.source_folder or self.novel_id is None or not self.novel.novel_path:
            return None
        return os.path.join(self.novel.novel_path, self.source_folder)

    def _in_source_folder(self, name: str | None) -> str | None:
        """A file name inside the source folder, relative to LNCRAWL_OUTPUT_PATH, or None."""
        folder = self.source_path
        return os.path.join(folder, name) if folder and name else None

    @property
    def cover_path(self) -> str | None:
        return self._in_source_folder(self.cover_file)

    @property
    def cover_min_path(self) -> str | None:
        return self._in_source_folder(self.cover_min_file)

    @property
    def overview_picture_path(self) -> str | None:
        return self._in_source_folder(self.overview_picture_file)

    @property
    def absolute_source_path(self) -> str | None:
        """
        Returns the absolute path to the source directory
        """
        if self.source_path:
            return resolve_output_path(self.source_path)
        return None

    @property
    def vote_score(self) -> int:
        return self.upvotes - self.downvotes

    @classmethod
    def unique_source_slug(
        cls, novel: Novel, base: str | None, exclude_pk: int | None = None
    ) -> str:
        """Return a slug that no other source of ``novel`` already uses.

        The first claimant keeps ``base``; later ones get ``-2``, ``-3`` ...
        appended, with ``base`` shortened so the result stays within the 100
        character column. ``exclude_pk`` is the row being named, so it does not
        collide with its own current slug. A blank slug is never suffixed: the
        unique constraint does not apply to blanks.
        """
        base = (base or "")[:100]
        if not base:
            return base
        taken = set(
            cls.objects.filter(novel=novel)
            .exclude(pk=exclude_pk)
            .values_list("source_slug", flat=True)
        )
        if base not in taken:
            return base
        n = 2
        while True:
            suffix = f"-{n}"
            candidate = base[: 100 - len(suffix)] + suffix
            if candidate not in taken:
                return candidate
            n += 1

    @classmethod
    def _taken_folder_names(
        cls, novel: Novel, exclude_pk: int | None = None
    ) -> set[str]:
        """Folder names already used by the sources of ``novel``."""
        rows = (
            cls.objects.filter(novel=novel)
            .exclude(source_folder__isnull=True)
            .exclude(source_folder="")
        )
        if exclude_pk is not None:
            rows = rows.exclude(pk=exclude_pk)
        return set(rows.values_list("source_folder", flat=True))

    @classmethod
    def _folder_owner(
        cls, source_rel: str, exclude_pk: int | None = None
    ) -> NovelFromSource | None:
        """The row (other than ``exclude_pk``) whose source folder is ``source_rel``, if any.

        ``source_rel`` is a path relative to LNCRAWL_OUTPUT_PATH: its parent is the
        novel folder and its last part the source folder.
        """
        novel_rel, folder = os.path.split(source_rel)
        if not novel_rel or not folder:
            return None
        rows = cls.objects.filter(novel__novel_path=novel_rel, source_folder=folder)
        if exclude_pk is not None:
            rows = rows.exclude(pk=exclude_pk)
        return rows.order_by("pk").first()

    @classmethod
    def _consolidate_source_directory(
        cls,
        source_dir: str,
        output_path: str,
        novel: Novel,
        existing_source: NovelFromSource | None,
        title: str = "",
        edition: str = "",
    ) -> tuple[str, str]:
        """
        Return the canonical ``(source_dir, source_folder)`` for a source,
        relocating its files when needed. ``source_folder`` is the folder name
        inside the novel folder.

        Destination preference:
          1. where the existing ``NovelFromSource`` row already lives, so
             updates stay anchored to the canonical folder,
          2. the canonical novel folder (``novel.novel_path``) plus the folder's
             own name (``site``, ``site [ln]``, ``site [2]``), used for a
             brand-new source.

        Whenever the preferred folder is owned by another row of the novel, a
        free ``<site> [..]`` folder is chosen beside it instead, so two works of
        one site never share files. A folder owned by another row is never
        moved: that raises ``SourceFolderConflict``.
        """
        # Local: the folder guard imports the models.
        from lncrawler_api.services.folder_guard import locked

        # Only a source folder is added inside the novel folder; the novel folder itself does
        # not move here, so an active crawl of this novel does not block the import.
        with locked(novel):
            # Re-read under the lock: the novel folder may have been renamed since the caller loaded it.
            novel.refresh_from_db(fields=["novel_path"])
            own_pk = existing_source.pk if existing_source is not None else None
            source_rel = os.path.relpath(source_dir, settings.LNCRAWL_OUTPUT_PATH)
            owner = cls._folder_owner(source_rel, exclude_pk=own_pk)
            if owner is not None:
                # Moving it would carry another source's files away and leave that
                # row pointing at nothing. Fail the import of this folder instead.
                logger.error(
                    "Refusing to import '%s': it belongs to source %s ('%s')",
                    source_rel,
                    owner.pk,
                    owner.title,
                )
                raise SourceFolderConflict(
                    f"'{source_rel}' belongs to another source ('{owner.title}'); "
                    "the import was cancelled."
                )

            target_abs = None
            if existing_source is not None and existing_source.source_path:
                target_abs = os.path.join(output_path, existing_source.source_path)
                parent_abs = os.path.dirname(target_abs)
            else:
                if not novel.novel_path:
                    raise ValueError(f"Novel {novel.pk} has no novel folder recorded")
                parent_abs = os.path.join(output_path, novel.novel_path)
                # Keep the folder's own name (``site [ln]``, ``site [2]``) unless
                # another row of this novel already uses it.
                target_abs = os.path.join(parent_abs, os.path.basename(source_dir))

            if target_abs is not None:
                taken = cls._taken_folder_names(novel, exclude_pk=own_pk)
                target_rel = os.path.relpath(target_abs, settings.LNCRAWL_OUTPUT_PATH)
                target_owned = (
                    cls._folder_owner(target_rel, exclude_pk=own_pk) is not None
                )
                name_taken = (
                    existing_source is None and os.path.basename(target_abs) in taken
                )
                if target_owned or name_taken:
                    # Never merge into another row's folder: pick a free one beside it.
                    folder = lncrawler_paths.free_source_folder(
                        parent_abs,
                        lncrawler_paths.site_name_from_folder(
                            os.path.basename(source_dir)
                        ),
                        edition or edition_label_from_title(title),
                        taken,
                    )
                    target_abs = os.path.join(parent_abs, folder)

            old_novel_dir = os.path.dirname(source_dir)
            if target_abs and os.path.abspath(target_abs) != os.path.abspath(
                source_dir
            ):
                lncrawler_paths.move_and_merge_directory(source_dir, target_abs)
                source_dir = target_abs
                # Remove the old novel folder if this was its only source.
                lncrawler_paths.remove_empty_directory(old_novel_dir)

            # The folder sits directly in the novel folder: every branch above builds
            # its target from novel.novel_path (or the existing row, in that folder).
            return source_dir, os.path.basename(source_dir)

    @classmethod
    def resolve_existing_novel(cls, novel_path: str) -> Novel | None:
        """The Novel that already owns the novel folder ``novel_path`` (relative to LNCRAWL_OUTPUT_PATH), or None.

        Order: the folder path, then the legacy slug, then a NovelAlias of the slug.
        """
        # The folder is the real identity: resolve by path first so a change in
        # the slug algorithm cannot spawn a duplicate for an existing folder
        # whose stored slug was derived the old way.
        # ponytail: novel_path has no unique constraint; order_by('pk') keeps a
        # shared path deterministic. Add a partial unique index if dupes appear.
        novel_slug = slugify(os.path.basename(novel_path), max_length=255)
        novel = Novel.objects.filter(novel_path=novel_path).order_by("pk").first()
        if novel is None:
            # Rows imported before novel_path was recorded, or before the switch
            # to python-slugify, still carry a slug derived by Django's slugify
            # (which differs on apostrophes and non-ASCII). Match that too so a
            # re-crawl reattaches instead of creating a duplicate.
            legacy_slug = django_slugify(os.path.basename(novel_path))
            if legacy_slug != novel_slug:
                novel = Novel.objects.filter(slug=legacy_slug).first()
        if novel is None:
            alias = (
                NovelAlias.objects.filter(slug=novel_slug)
                .select_related("novel")
                .first()
            )
            if alias is not None:
                novel = alias.novel
        return novel

    @classmethod
    def from_meta_json(
        cls,
        meta_json_path: str,
        added_by: CustomUser | None = None,
        job: Job | None = None,
    ) -> NovelFromSource:
        """Import one ``meta.json`` — a v3 record — into the database.

        The one implementation (``services/importer.py``): it reads the file
        through ``read_record``, which refuses anything but a v3 record.
        ``added_by`` is recorded on a newly created Novel only; an update of an existing novel
        never rewrites its original contributor. ``job`` is the crawl job the import writes for:
        its ``attempt`` is checked and the row locked inside the import's transaction.
        """
        # Local: the importer imports this module's models.

        from lncrawler_api.services.importer import import_source

        return import_source(meta_json_path, added_by=added_by, job=job)

    def generate_overview_image(self) -> bool:
        """
        Generate an overview image for this novel source
        """
        try:
            # Use dynamic import to avoid circular dependency
            from lncrawler_api.services.covers.overview import generate_overview

            return bool(generate_overview(self))
        except Exception as e:  # noqa: BLE001 -- cover generation is best-effort and must never fail the import
            logger.error(f"Error generating overview image for {self.title}: {e}")
            return False

    def generate_cover_min(
        self, width: int = 200, height: int = 300, quality: int = 80
    ) -> bool:
        """
        Generate a miniature WebP version of the cover image
        """
        try:
            # Use dynamic import to avoid circular dependency
            from lncrawler_api.services.covers.resize import generate_cover_min

            return bool(generate_cover_min(self, width, height, quality))
        except Exception as e:  # noqa: BLE001 -- cover generation is best-effort and must never fail the import
            logger.error(f"Error generating miniature cover for {self.title}: {e}")
            return False

    def delete(
        self, *args: Any, files: Any = None, **kwargs: Any
    ) -> tuple[int, dict[str, int]]:
        """
        Delete the row and its source folder, under the folder guard of its novel.

        The folder is renamed aside (``.deleting-<uuid>``) inside the transaction, so its name is
        free at once, and removed once the deletion commits. The rename is recorded in ``files``
        (a FileJournal): a failure puts the folder back. A caller whose transaction may roll back
        after this returns passes its own journal; without one, the journal covers this call only.
        A folder another row of the novel also uses is left alone.
        """
        # Local: the folder guard and the file journal import the models.
        from lncrawler_api.services.folder_guard import locked_move
        from lncrawler_api.services.novel_operations import file_journal
        from lncrawler_api.utils.lncrawler_paths import (
            new_quarantine_path,
            remove_quarantined,
        )

        with (
            nullcontext(files) if files is not None else file_journal() as journal,
            locked_move(self.novel),
        ):
            full_source_path = self.absolute_source_path
            shared = (
                self.source_folder
                and NovelFromSource.objects.filter(
                    novel_id=self.novel_id, source_folder=self.source_folder
                )
                .exclude(pk=self.pk)
                .exists()
            )
            if full_source_path and not shared and os.path.isdir(full_source_path):
                quarantine = new_quarantine_path()
                journal.move(full_source_path, quarantine)
                transaction.on_commit(
                    partial(remove_quarantined, quarantine), robust=True
                )

            # Call the parent delete method to delete the database record
            return super().delete(*args, **kwargs)
