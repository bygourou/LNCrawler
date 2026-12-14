import uuid
from collections.abc import Iterable
from datetime import date
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import IntegrityError, models, transaction
from django.db.models import F, QuerySet
from django.db.models.functions import Upper
from django.utils import timezone as dj_timezone

from lncrawler_api.db_functions import search_norm
from lncrawler_api.utils.author_names import normalize_author
from lncrawler_api.utils.tag_utils import normalize_tag

if TYPE_CHECKING:
    from lncrawler_api.models.sources_models import NovelFromSource


class Novel(models.Model):
    """
    Main novel model that groups together different sources of the same novel
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(max_length=255, unique=True)
    novel_path = models.CharField(
        max_length=500, db_index=True
    )  # Novel folder name, relative to settings.LNCRAWL_OUTPUT_PATH
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    comment_count = models.PositiveIntegerField(default=0)
    is_dmca = models.BooleanField(default=False, db_index=True)
    # Derived: adult when more than half of its sources are (see refresh_novel_adult).
    # Never edit it directly; every read filters on this column.
    is_adult = models.BooleanField(default=False, editable=False)

    # Scheduler-refreshed projections of the sources' views, the ratings and the latest chapter update
    # (rank_last_update). Search sorts and the popular/similar fallbacks read them; cards still show live
    # values. The rank_ prefix avoids clashing with the total_views/week_views/avg_rating annotations used
    # across the code.
    rank_total_views = models.BigIntegerField(default=0)
    rank_week_views = models.BigIntegerField(default=0)
    rank_avg_rating = models.FloatField(default=0.0)
    # Most recent last_chapter_update over the novel's sources (NULL when none was ever updated).
    rank_last_update = models.DateTimeField(null=True, editable=False)

    # The user whose download job first imported this novel (null for
    # anonymous submissions and for novels imported before this was tracked).
    # Set once on creation and never rewritten by later updates.
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="added_novels",
    )
    # The source whose title names this novel: its slug and folder follow it (see services/novel_naming.py).
    canonical_source = models.ForeignKey(
        "NovelFromSource",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        indexes: ClassVar[list[Any]] = [
            models.Index(fields=["-created_at"], name="novel_created_at_idx"),
            models.Index(fields=["added_by", "-created_at"], name="novel_added_by_idx"),
            models.Index(
                fields=["-rank_total_views", "slug"], name="novel_rank_views_idx"
            ),
            models.Index(
                fields=["-rank_week_views", "slug"], name="novel_rank_week_idx"
            ),
            models.Index(
                fields=["-rank_avg_rating", "slug"], name="novel_rank_rating_idx"
            ),
        ]

    def __str__(self) -> str:
        canonical = self.canonical_source
        if self.canonical_source_id and canonical is not None:
            return canonical.title
        return self.slug

    @property
    def sources_count(self) -> int:
        return self.sources.count()  # ty: ignore[missing-attribute] -- reverse-FK manager from Novel.sources related_name

    def increment_comment_count(self) -> None:
        """
        Increment the comment count for the novel
        """
        Novel.objects.filter(pk=self.pk).update(comment_count=F("comment_count") + 1)
        # Refresh from database to get the latest values
        self.refresh_from_db()


class NovelAlias(models.Model):
    """
    Redirect from an obsolete novel slug to the canonical novel it was merged
    into.

    ``NovelFromSource.from_meta_json`` identifies a novel by the slugified name
    of its output folder. When two folders hold the same story and are merged,
    a future crawl of the old folder name would otherwise recreate a fresh
    ``Novel`` and undo the merge. Recording the old slug here makes that future
    crawl attach to the surviving novel instead.
    """

    slug = models.SlugField(max_length=255, unique=True)
    novel = models.ForeignKey(Novel, on_delete=models.CASCADE, related_name="aliases")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Novel alias"
        verbose_name_plural = "Novel aliases"
        ordering: ClassVar[list[str]] = [
            "slug",
        ]

    def __str__(self) -> str:
        return f"{self.slug} -> {self.novel.slug}"


class Person(models.Model):
    """Base model for people involved with novels (authors, editors, translators)"""

    name = models.CharField(max_length=255)

    class Meta:
        abstract = True

    def __str__(self) -> str:
        return self.name


class VisibleAuthorManager(models.Manager["Author"]):
    """Default manager: blocked authors are hidden from every query and relation."""

    def get_queryset(self) -> QuerySet[Author]:
        return super().get_queryset().filter(is_blocked=False)


class Author(Person):
    """Author of a novel"""

    # Comparison key (case/width/spacing/edge-punctuation-insensitive), always derived
    # from ``name`` in save(). Not unique: two authors can share a key until merged.
    normalized = models.CharField(
        max_length=255, db_index=True, blank=True, default="", editable=False
    )
    # Blocked authors are unlinked from their sources and never recreated by an import.
    is_blocked = models.BooleanField(default=False, db_index=True)
    # Distinct novels with a source by this author, refreshed by refresh_name_counts.
    novel_count = models.PositiveIntegerField(default=0, editable=False)

    objects = VisibleAuthorManager()
    all_objects: models.Manager[Author] = models.Manager()

    class Meta:
        indexes: ClassVar[list[Any]] = [
            GinIndex(
                OpClass(Upper("name"), name="gin_trgm_ops"), name="author_name_trgm_idx"
            ),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.normalized = normalize_author(self.name)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "name" in update_fields:
            kwargs["update_fields"] = {*update_fields, "normalized"}
        super().save(*args, **kwargs)

    @classmethod
    def find(cls, name: str) -> Author | None:
        """Return the existing author for ``name`` (or a merged-away alias of it), else None.

        Never creates an author, so read paths such as filters can use it safely.
        Blocked authors are never returned.
        """
        author = cls._find_any(name)
        return None if author is None or author.is_blocked else author

    @classmethod
    def _find_any(cls, name: str) -> Author | None:
        """``find`` without the blocked check: a blocked author is returned as well.

        A visible author wins over a blocked one sharing the key, so blocking one of
        two not-yet-merged duplicates leaves the other one usable.
        """
        key = normalize_author(name)
        if not key:
            return None
        author = (
            cls.all_objects.filter(normalized=key).order_by("is_blocked", "pk").first()
        )
        if author is not None:
            return author
        alias = (
            AuthorAlias.objects.filter(normalized=key)
            .select_related("author")
            .order_by("author__is_blocked", "pk")
            .first()
        )
        return alias.author if alias is not None else None

    @classmethod
    def resolve(cls, name: str | None) -> Author | None:
        """Return the author for ``name``, following a merged-away alias first.

        Keeps re-imports from recreating an author that was merged into another.
        None for a blank name, and for a blocked name (the name is blocklisted).
        """
        name_field = cast(models.CharField, cls._meta.get_field("name"))
        name = (name or "").strip()[: name_field.max_length]
        if not normalize_author(name):
            return None
        author = cls._find_any(name)
        if author is not None and author.is_blocked:
            return None
        if author is None:
            author = cls.objects.create(name=name)
        return author

    @classmethod
    def _find_any_many(cls, names: Iterable[str]) -> dict[str, Author | None]:
        """``_find_any`` for many names at once, keyed by normalized key (one query each for authors and aliases)."""
        keys = list(
            dict.fromkeys(key for name in names if (key := normalize_author(name)))
        )
        if not keys:
            return {}
        direct: dict[str, Author] = {}
        for author in cls.all_objects.filter(normalized__in=keys).order_by(
            "is_blocked", "pk"
        ):
            direct.setdefault(author.normalized, author)
        # Aliases only consulted for keys with no direct author, as in _find_any.
        missing = [key for key in keys if key not in direct]
        aliased: dict[str, Author] = {}
        if missing:
            for alias in (
                AuthorAlias.objects.filter(normalized__in=missing)
                .select_related("author")
                .order_by("author__is_blocked", "pk")
            ):
                aliased.setdefault(alias.normalized, alias.author)
        return {key: direct[key] if key in direct else aliased.get(key) for key in keys}

    @classmethod
    def find_many(cls, names: Iterable[str]) -> list[Author | None]:
        """``find`` for each name in ``names``, in input order, in at most two queries."""
        originals = list(names)
        found = cls._find_any_many(originals)
        result: list[Author | None] = []
        for name in originals:
            author = found.get(normalize_author(name))
            result.append(None if author is None or author.is_blocked else author)
        return result

    @classmethod
    def resolve_many(cls, names: Iterable[str]) -> list[Author | None]:
        """``resolve`` for each name in ``names``, in input order.

        Existing authors and aliases are read in two queries for the whole
        batch; names with no author create one per normalized key (the first
        spelling wins, as in a sequential ``resolve`` loop), in one bulk
        insert. Blocked and blank names resolve to None, as in ``resolve``.
        """
        name_field = cast(models.CharField, cls._meta.get_field("name"))
        cleaned: list[str | None] = []
        for raw in names:
            name = (raw or "").strip()[: name_field.max_length]
            cleaned.append(name if normalize_author(name) else None)
        found = cls._find_any_many(name for name in cleaned if name is not None)
        resolved: dict[str, Author | None] = {}
        missing_keys: list[str] = []
        missing_names: dict[str, str] = {}
        for cleaned_name in cleaned:
            if cleaned_name is None:
                continue
            key = normalize_author(cleaned_name)
            if key in resolved or key in missing_names:
                continue
            author = found.get(key)
            if author is not None and author.is_blocked:
                resolved[key] = None
            elif author is not None:
                resolved[key] = author
            else:
                missing_keys.append(key)
                missing_names[key] = cleaned_name
        if missing_keys:
            created = cls.objects.bulk_create(
                [cls(name=missing_names[key], normalized=key) for key in missing_keys]
            )
            for key, author in zip(missing_keys, created, strict=True):
                resolved[key] = author
        return [
            resolved[normalize_author(name)] if name is not None else None
            for name in cleaned
        ]


class Editor(Person):
    """Editor of a novel"""


class Translator(Person):
    """Translator of a novel"""


class Tag(models.Model):
    """Tags for novels"""

    name = models.CharField(max_length=100, unique=True)
    # Comparison key (case/accent/plural/punctuation-insensitive), always derived
    # from ``name`` in save(). Unique, so two tags can never differ only trivially.
    normalized = models.CharField(max_length=100, unique=True, editable=False)
    # Float32 bytes of the name's embedding, and the model that produced them.
    embedding = models.BinaryField(null=True, editable=False)
    embedding_model = models.CharField(
        max_length=100, blank=True, default="", editable=False
    )
    # R18 tag: any source carrying it is treated as adult (see refresh_adult).
    is_adult = models.BooleanField(default=False, db_index=True)
    # Distinct novels with a source carrying this tag, refreshed by refresh_name_counts.
    novel_count = models.PositiveIntegerField(default=0, editable=False)
    # The genre vote (refresh_name_counts): voting sites that link this tag as a genre
    # (`genre_sites`) or only as a tag (`tag_sites`); `is_genre` is the outcome.
    genre_sites = models.PositiveIntegerField(default=0, editable=False)
    tag_sites = models.PositiveIntegerField(default=0, editable=False)
    is_genre = models.BooleanField(default=False, editable=False)

    class Meta:
        indexes: ClassVar[list[Any]] = [
            GinIndex(
                OpClass(Upper("name"), name="gin_trgm_ops"), name="tag_name_trgm_idx"
            ),
            GinIndex(
                OpClass("normalized", name="gin_trgm_ops"),
                name="tag_normalized_trgm_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.normalized = normalize_tag(self.name)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "name" in update_fields:
            kwargs["update_fields"] = {*update_fields, "normalized"}
        super().save(*args, **kwargs)

    @classmethod
    def find(cls, name: str) -> Tag | None:
        """Return the existing tag for ``name`` (or a merged-away alias of it), else None.

        Never creates a tag, so read paths such as filters can use it safely.
        """
        key = normalize_tag(name)
        tag = cls.objects.filter(normalized=key).first()
        if tag is not None:
            return tag
        alias = TagAlias.objects.filter(normalized=key).select_related("tag").first()
        return alias.tag if alias is not None else None

    @classmethod
    def resolve(cls, name: str) -> Tag:
        """Return the tag for ``name``, following a merged-away alias first.

        Keeps re-imports from recreating a tag that was merged into another, and
        folds case/accent/plural variants onto the existing tag.
        """
        name_field = cast(models.CharField, cls._meta.get_field("name"))
        name = name.strip()[: name_field.max_length]
        tag = cls.find(name)
        if tag is not None:
            return tag
        key = normalize_tag(name)
        try:
            tag, _ = cls.objects.get_or_create(normalized=key, defaults={"name": name})
        except IntegrityError:
            # Lost a race with a concurrent import of the same tag (or alias).
            tag = cls.find(name)
            if tag is None:
                raise
        return tag

    @classmethod
    def _find_many(cls, names: Iterable[str]) -> dict[str, Tag | None]:
        """``find`` for many names at once, keyed by normalized key (one query each for tags and aliases)."""
        keys = list(dict.fromkeys(normalize_tag(name) for name in names))
        if not keys:
            return {}
        direct = {
            tag.normalized: tag for tag in cls.objects.filter(normalized__in=keys)
        }
        # Aliases only consulted for keys with no direct tag, as in find.
        missing = [key for key in keys if key not in direct]
        aliased: dict[str, Tag] = {}
        if missing:
            for alias in (
                TagAlias.objects.filter(normalized__in=missing)
                .select_related("tag")
                .order_by("name", "pk")
            ):
                aliased.setdefault(alias.normalized, alias.tag)
        return {key: direct[key] if key in direct else aliased.get(key) for key in keys}

    @classmethod
    def find_many(cls, names: Iterable[str]) -> list[Tag | None]:
        """``find`` for each name in ``names``, in input order, in at most two queries."""
        originals = list(names)
        found = cls._find_many(originals)
        return [found.get(normalize_tag(name)) for name in originals]

    @classmethod
    def resolve_many(cls, names: Iterable[str]) -> list[Tag]:
        """``resolve`` for each name in ``names``, in input order.

        Existing tags and aliases are read in two queries for the whole
        batch; names with no tag create one per normalized key (the first
        spelling wins, as in a sequential ``resolve`` loop), in one bulk
        insert. A lost create race falls back to ``resolve`` per missing
        name, as in ``resolve``.
        """
        name_field = cast(models.CharField, cls._meta.get_field("name"))
        cleaned = [name.strip()[: name_field.max_length] for name in names]
        found = cls._find_many(cleaned)
        resolved: dict[str, Tag] = {}
        missing_keys: list[str] = []
        missing_names: dict[str, str] = {}
        for name in cleaned:
            key = normalize_tag(name)
            if key in resolved or key in missing_names:
                continue
            tag = found.get(key)
            if tag is not None:
                resolved[key] = tag
            else:
                missing_keys.append(key)
                missing_names[key] = name
        if missing_keys:
            created: list[Tag]
            try:
                with transaction.atomic():
                    created = Tag.objects.bulk_create(
                        [
                            Tag(name=missing_names[key], normalized=key)
                            for key in missing_keys
                        ]
                    )
            except IntegrityError:
                created = [Tag.resolve(missing_names[key]) for key in missing_keys]
            for key, tag in zip(missing_keys, created, strict=True):
                resolved[key] = tag
        return [resolved[normalize_tag(name)] for name in cleaned]


class TagAlias(models.Model):
    """A merged-away tag name pointing at its canonical Tag."""

    name = models.CharField(max_length=100, unique=True)
    normalized = models.CharField(max_length=100, db_index=True, editable=False)
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="aliases")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "tag alias"
        verbose_name_plural = "tag aliases"
        ordering: ClassVar[list[str]] = [
            "name",
        ]
        indexes: ClassVar[list[Any]] = [
            GinIndex(
                OpClass(Upper("name"), name="gin_trgm_ops"),
                name="tagalias_name_trgm_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} -> {self.tag.name}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.normalized = normalize_tag(self.name)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "name" in update_fields:
            kwargs["update_fields"] = {*update_fields, "normalized"}
        super().save(*args, **kwargs)


class AuthorAlias(models.Model):
    """A merged-away author name pointing at its canonical Author."""

    name = models.CharField(max_length=255, unique=True)
    normalized = models.CharField(max_length=255, db_index=True, editable=False)
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name="aliases")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "author alias"
        verbose_name_plural = "author aliases"
        ordering: ClassVar[list[str]] = [
            "name",
        ]
        indexes: ClassVar[list[Any]] = [
            GinIndex(
                OpClass(Upper("name"), name="gin_trgm_ops"),
                name="authoralias_name_trgm_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} -> {self.author.name}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.normalized = normalize_author(self.name)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "name" in update_fields:
            kwargs["update_fields"] = {*update_fields, "normalized"}
        super().save(*args, **kwargs)


class AlternativeTitle(models.Model):
    """Alternative / native title a novel is known by on a given source."""

    name = models.CharField(max_length=500, unique=True)
    # Accent/case-folded title for search (see utils/search.py).
    search_name = models.GeneratedField(
        expression=search_norm("name"), output_field=models.TextField(), db_persist=True
    )

    class Meta:
        ordering: ClassVar[list[str]] = [
            "name",
        ]
        indexes: ClassVar[list[Any]] = [
            GinIndex(
                OpClass(Upper("name"), name="gin_trgm_ops"),
                name="alttitle_name_trgm_idx",
            ),
            GinIndex(
                fields=["search_name"],
                opclasses=["gin_trgm_ops"],
                name="alttitle_search_name_trgm_idx",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class NovelRating(models.Model):
    """
    Tracks user ratings for novels (1-5 stars)
    """

    RATING_CHOICES: ClassVar[list[tuple[int, str]]] = [
        (1, "1 Star"),
        (2, "2 Stars"),
        (3, "3 Stars"),
        (4, "4 Stars"),
        (5, "5 Stars"),
    ]

    novel = models.ForeignKey(Novel, on_delete=models.CASCADE, related_name="ratings")
    # Logged-in users are keyed by user; anonymous visitors fall back to IP.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="novel_ratings",
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    rating = models.IntegerField(choices=RATING_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints: ClassVar[list[Any]] = [
            models.UniqueConstraint(
                fields=["novel", "user"],
                condition=models.Q(user__isnull=False),
                name="unique_rating_per_user",
            ),
            models.UniqueConstraint(
                fields=["novel", "ip_address"],
                condition=models.Q(user__isnull=True),
                name="unique_rating_per_anon_ip",
            ),
        ]

    def __str__(self) -> str:
        who = (
            self.user.username
            if self.user_id and self.user is not None
            else self.ip_address
        )
        return f"Rating {self.rating} for {self.novel} by {who}"


class WeeklySourceView(models.Model):
    """
    Views for one source (NovelFromSource) as time buckets. Recent views are
    stored one row per day (granularity='day', day = the calendar day); buckets
    older than the consolidation window are rolled up by
    ``consolidate_source_views`` into one row per ISO week (granularity='week',
    day = that week's Monday).

    Views are tracked per source because a novel can be available in several
    languages and popularity must be attributable to a language. The all-time
    total is a rebuildable projection kept on NovelFromSource.total_views, so
    this table stays the single event record.

    The trailing WINDOW_DAYS days of daily buckets are summed to produce the
    rolling "weekly views" shown in the UI, so the number slides day by day
    instead of resetting at the start of each calendar week.
    """

    WINDOW_DAYS = 7
    CONSOLIDATION_DAYS = 30  # Keep daily buckets this long before rolling up

    DAY = "day"
    WEEK = "week"
    GRANULARITY_CHOICES: ClassVar[list[tuple[Any, str]]] = [
        (DAY, "day"),
        (WEEK, "week"),
    ]

    source = models.ForeignKey(
        "NovelFromSource", on_delete=models.CASCADE, related_name="weekly_views"
    )
    day = models.DateField()  # Day for daily rows, Monday for weekly rows
    granularity = models.CharField(
        max_length=4, choices=GRANULARITY_CHOICES, default=DAY
    )
    views = models.PositiveIntegerField(default=0)
    # Views from crawlers/bots (see utils/bot_detection.py). Kept apart so admin can
    # tell them from readers; user-facing counts sum both.
    is_bot = models.BooleanField(default=False)

    class Meta:
        unique_together = ("source", "granularity", "day", "is_bot")
        indexes: ClassVar[list[Any]] = [
            models.Index(fields=["granularity", "day"]),
            models.Index(fields=["source", "granularity", "day"]),
        ]

    def __str__(self) -> str:
        period = self.day if self.granularity == self.DAY else f"week of {self.day}"
        return f"{self.source.title}: {self.views} views ({period})"

    @classmethod
    def window_start(cls) -> date:
        """First day included in the trailing window (today inclusive)."""
        from datetime import timedelta

        return dj_timezone.localdate() - timedelta(days=cls.WINDOW_DAYS - 1)

    @classmethod
    def increment_for_source(
        cls, source: NovelFromSource, is_bot: bool = False
    ) -> None:
        """
        Increment today's view count for a source and its all-time projection.

        Today's bucket is bumped with a single upsert (no read-back), so the
        transaction stays two statements long. Bot and user views land in
        separate buckets; the all-time projection counts both.
        """
        from django.db import connection, transaction

        from lncrawler_api.models.sources_models import NovelFromSource

        table = cls._meta.db_table
        source_col = cast(models.Field, cls._meta.get_field("source")).column
        granularity_col = cast(models.Field, cls._meta.get_field("granularity")).column
        day_col = cast(models.Field, cls._meta.get_field("day")).column
        views_col = cast(models.Field, cls._meta.get_field("views")).column
        is_bot_col = cast(models.Field, cls._meta.get_field("is_bot")).column

        today = dj_timezone.localdate()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} ({source_col}, {granularity_col}, {day_col}, {views_col}, {is_bot_col}) "  # noqa: S608 -- table/column identifiers come from model _meta; all values are bound parameters
                f"VALUES (%s, %s, %s, 1, %s) "
                f"ON CONFLICT ({source_col}, {granularity_col}, {day_col}, {is_bot_col}) "
                f"DO UPDATE SET {views_col} = {table}.{views_col} + 1",
                [source.pk, cls.DAY, today, is_bot],
            )
            NovelFromSource.objects.filter(pk=source.pk).update(
                total_views=F("total_views") + 1
            )


class NovelSimilarity(models.Model):
    """
    Stores similarity scores between novels
    """

    from_novel = models.ForeignKey(
        Novel, on_delete=models.CASCADE, related_name="similar_to"
    )
    to_novel = models.ForeignKey(
        Novel, on_delete=models.CASCADE, related_name="similar_from"
    )
    similarity = models.FloatField(
        default=0.0, help_text="Similarity score between 0 and 1"
    )

    class Meta:
        unique_together = ("from_novel", "to_novel")
        verbose_name_plural = "Novel Similarities"

    def __str__(self) -> str:
        return f"{self.from_novel} → {self.to_novel}: {self.similarity}"
