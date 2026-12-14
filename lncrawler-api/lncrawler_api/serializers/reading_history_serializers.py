from typing import Any, ClassVar, cast

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from lncrawler_api.models import Chapter, ReadingHistory
from lncrawler_api.serializers.chapter_serializers import ChapterSerializer
from lncrawler_api.serializers.mixins import ProfileFieldsMixin

# From this position on the user has finished the chapter, so Continue opens the next one.
FINISHED_POSITION = 0.95


class ReadingResumeSerializer(serializers.Serializer[Any]):
    """What Continue opens: the chapter card and how far through it (0..1)."""

    chapter = ChapterSerializer(read_only=True)
    progress = serializers.FloatField(read_only=True)


class ReadingHistorySerializer(
    ProfileFieldsMixin, serializers.ModelSerializer[ReadingHistory]
):
    """
    Serializes the ReadingHistory model: where the user is in a novel.

    ``card`` is the pointer (default): the current chapter and the position in it. ``library`` is the progress
    a library item shows (source name and slug, unread count, latest chapter, and what Continue opens);
    ``detail`` adds the novel and source slugs.
    """

    current_chapter = ChapterSerializer(read_only=True)
    resume = serializers.SerializerMethodField(allow_null=True)
    unread_chapters = serializers.SerializerMethodField()
    novel_slug = serializers.SerializerMethodField()
    source_slug = serializers.SerializerMethodField()
    source_name = serializers.SerializerMethodField()
    source_latest_chapter = serializers.SerializerMethodField(allow_null=True)
    # A model field with a default: always sent, so the schema marks it required.
    position = serializers.FloatField(read_only=True)

    default_profile = "card"
    field_profiles: ClassVar[dict[str, list[str]]] = {
        "card": ["id", "current_chapter", "position", "last_read_at"],
        "library": [
            "source_slug",
            "source_name",
            "current_chapter",
            "position",
            "unread_chapters",
            "source_latest_chapter",
            "resume",
        ],
        "detail": [
            "id",
            "novel_slug",
            "source_slug",
            "source_name",
            "current_chapter",
            "position",
            "last_read_at",
            "resume",
            "unread_chapters",
            "source_latest_chapter",
        ],
    }

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = ReadingHistory
        read_only_fields = ("id", "last_read_at", "resume", "source_latest_chapter")

    def to_representation(self, instance: ReadingHistory) -> dict[str, Any]:
        # The chapter cards label their title in the source's language: hand them the source the history row
        # already selected rather than letting each chapter fetch it.
        chapter = instance.current_chapter
        if chapter is not None:
            chapter.novel_from_source = instance.source
        return super().to_representation(instance)

    def get_novel_slug(self, obj: ReadingHistory) -> str:
        return obj.novel.slug

    def get_source_slug(self, obj: ReadingHistory) -> str:
        return obj.source.source_slug

    def get_source_name(self, obj: ReadingHistory) -> str:
        return obj.source.external_source.source_name

    def _card(self, obj: ReadingHistory, chapter: Chapter) -> dict[str, Any]:
        chapter.novel_from_source = obj.source
        return self._child(ChapterSerializer).to_representation(chapter)

    def _next_chapter(self, obj: ReadingHistory) -> Chapter | None:
        """The content chapter after the current one, or None."""
        # Prefetched histories carry the next chapter's card columns (see annotate_reading_history);
        # an unsaved Chapter built from them serializes exactly like a fetched one.
        if "annotated_next_chapter" in obj.__dict__:
            annotated = cast(
                "dict[str, Any] | None", obj.__dict__["annotated_next_chapter"]
            )
            if annotated is None:
                return None
            return Chapter(**annotated, novel_from_source=obj.source)
        current = obj.current_chapter
        if current is None:
            return None
        return (
            Chapter.objects.filter(
                novel_from_source=obj.source,
                chapter_id__gt=current.chapter_id,
                has_content=True,
            )
            .order_by("chapter_id")
            .first()
        )

    @extend_schema_field(ReadingResumeSerializer)
    def get_resume(self, obj: ReadingHistory) -> dict[str, Any] | None:
        """What Continue opens: the current chapter from ``position`` while the user is still in it, else the
        next chapter with content from its top. None without a current chapter, or when nothing follows."""
        if obj.current_chapter_id is None or obj.current_chapter is None:
            return None
        if obj.position < FINISHED_POSITION:
            return {
                "chapter": self._card(obj, obj.current_chapter),
                "progress": obj.position,
            }
        next_chapter = self._next_chapter(obj)
        if next_chapter is None:
            return None
        return {"chapter": self._card(obj, next_chapter), "progress": 0}

    def get_unread_chapters(self, obj: ReadingHistory) -> int | None:
        """How many available (has_content) chapters follow the current one.

        Counting ``latest - current`` ids would include gaps left by failed
        downloads, so the unread badge must count only chapters with content.
        Prefetched histories carry ``annotated_unread_chapters`` (one query for
        the whole page); the annotation vs a per-row COUNT is detected via
        ``__dict__`` like the other queryset-annotated fields.
        """
        if not obj.current_chapter_id or obj.current_chapter is None:
            return None
        if "annotated_unread_chapters" in obj.__dict__:
            return cast("int | None", obj.__dict__["annotated_unread_chapters"]) or 0
        return Chapter.objects.filter(
            novel_from_source=obj.source_id,
            chapter_id__gt=obj.current_chapter.chapter_id,
            has_content=True,
        ).count()

    @extend_schema_field(ChapterSerializer)
    def get_source_latest_chapter(self, obj: ReadingHistory) -> dict[str, Any] | None:
        # The source's stored latest chapter: history querysets select it with the source.
        latest_chapter = obj.source.latest_available_chapter
        if latest_chapter is None:
            return None
        latest_chapter.novel_from_source = obj.source
        return self._child(ChapterSerializer).to_representation(latest_chapter)
