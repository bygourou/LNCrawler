from typing import Any, ClassVar

from django.contrib.postgres.fields import ArrayField
from django.db import models

from lncrawler_api.utils import chapter_access, chapter_utils
from lncrawler_api.utils.chapter_label import format_chapter_label


class Volume(models.Model):
    """
    Represents a volume within a novel from a specific source
    """

    novel_from_source = models.ForeignKey(
        "lncrawler_api.NovelFromSource",
        on_delete=models.CASCADE,
        related_name="volumes",
        db_index=False,
    )
    volume_id = models.IntegerField()
    title = models.CharField(max_length=500)
    start_chapter = models.IntegerField(null=True, blank=True)
    final_chapter = models.IntegerField(null=True, blank=True)
    chapter_count = models.IntegerField(default=0)
    # v3 metadata: the volume's own number on the site (`volume_id` stays the
    # crawler's index), and what the site shows about it.
    number = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    cover_file = models.CharField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    synopsis = models.TextField(blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    release_date = models.DateField(null=True, blank=True)
    isbn = models.CharField(max_length=32, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    class Meta:
        unique_together = ("novel_from_source", "volume_id")

    def __str__(self) -> str:
        return f"{self.title} - {self.novel_from_source.title}"


class Chapter(models.Model):
    """
    Represents a chapter within a novel from a specific source
    """

    novel_from_source = models.ForeignKey(
        "lncrawler_api.NovelFromSource",
        on_delete=models.CASCADE,
        related_name="chapters",
        db_index=False,
    )
    chapter_id = models.IntegerField()
    # The identity of the chapter within its source: a module-level
    # `chapter_key(url)` result, never derived from the position. The v3 importer writes it
    # and so does the structural upgrade; it is model-written, so the admin
    # shows it read-only. Null until then, so no default; two rows of a source may not share
    # one (chapter_key_uniq).
    key = models.CharField(max_length=500, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    url = models.URLField(max_length=500)
    title = models.CharField(max_length=500)
    volume = models.IntegerField(default=0)
    volume_title = models.CharField(max_length=500, blank=True, null=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration
    images = ArrayField(
        models.CharField(max_length=500), default=list
    )  # store only image filenames
    has_content = models.BooleanField(
        default=False
    )  # New field to track content availability
    word_count = models.PositiveIntegerField(
        null=True, blank=True
    )  # null = not counted yet

    # --- v3 metadata ---------------------------------------------------
    # The file (or json.7z member) holding the body, named by the crawler. NULL means
    # the legacy name, json/<position:05>.json. Written by the importer for every row it
    # writes, so a renumbering never has to move a file.
    body_ref = models.CharField(max_length=500, null=True, blank=True)  # noqa: DJ001 -- legacy nullable column (existing rows hold NULL); removing null=True needs a data migration

    NUMBER_SOURCE_NONE = 0
    NUMBER_SOURCE_PARSED = 1
    NUMBER_SOURCE_SITE = 2
    NUMBER_SOURCE_CHOICES: ClassVar[list[tuple[Any, str]]] = [
        (NUMBER_SOURCE_NONE, "None"),
        (NUMBER_SOURCE_PARSED, "Parsed from the title"),
        (NUMBER_SOURCE_SITE, "Given by the site"),
    ]
    KIND_MAIN = 0
    KIND_CHOICES: ClassVar[list[tuple[Any, Any]]] = [
        (KIND_MAIN, "Main"),
        (1, "Side story"),
        (2, "Prologue"),
        (3, "Epilogue"),
        (4, "Illustration"),
        (5, "Notice"),
    ]

    # The number readers see, when there is one; NULL falls back to the position.
    number = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    number_source = models.SmallIntegerField(
        choices=NUMBER_SOURCE_CHOICES, default=NUMBER_SOURCE_NONE
    )
    kind = models.SmallIntegerField(choices=KIND_CHOICES, default=KIND_MAIN)
    number_in_volume = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )
    published_at = models.DateTimeField(null=True, blank=True)
    # The site requires a login/purchase to read this one.
    locked = models.BooleanField(default=False)

    class Meta:
        ordering: ClassVar[list[str]] = [
            "chapter_id",
        ]
        # One covering unique index serves both the uniqueness check and the
        # has_content neighbour/count lookups (index-only), replacing a separate
        # partial index that duplicated it. The window migration hands that role
        # to the deferrable ``chapter_pos_uniq`` and drops this constraint, which is why it
        # is no longer declared here: Django cannot express a deferrable constraint, nor a
        # unique index with INCLUDE (django/db/models/constraints.py).
        constraints: ClassVar[list[Any]] = [
            # Built concurrently before the window, so the v3 importer can match
            # chapters on it. A NULL key never collides: the rows are not upgraded yet.
            models.UniqueConstraint(
                fields=["novel_from_source", "key"],
                condition=models.Q(key__isnull=False),
                name="chapter_key_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.title} - {self.novel_from_source.title}"

    @property
    def display_title(self) -> str:
        """How readers see the chapter: numbered, in the novel's language. Lists should call
        get_labeler(language) once instead, this reads the source."""
        return format_chapter_label(
            self.title,
            chapter_access.display_number(self),
            self.novel_from_source.language,
        )

    @property
    def body(self) -> Any:
        """Read the chapter body from the file (or the ``json.7z`` member) it names."""
        absolute_path = self.novel_from_source.absolute_source_path
        if not absolute_path:
            return None
        parsed_chapter = chapter_utils.get_chapter(
            absolute_path,
            body_path=chapter_access.body_path(self),
        )
        if parsed_chapter:
            return parsed_chapter.get("body", None)

        return None


class ChapterFingerprint(models.Model):
    """The simhash of a chapter's body, in its own narrow table.

    Per-chapter derived data stays out of the wide Chapter row: inserted once, upserted
    when the body changes, never touched by a renumbering. Only chapters whose body is
    complete get a row; short chapters (< 200 tokens) never do.
    """

    chapter = models.OneToOneField(
        "lncrawler_api.Chapter",
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="fingerprint",
    )
    # BIGINT is signed in Postgres: the crawler folds the 64-bit simhash into it.
    fingerprint = models.BigIntegerField()
    norm_length = models.IntegerField()

    def __str__(self) -> str:
        return f"fingerprint of chapter {self.chapter_id}"
