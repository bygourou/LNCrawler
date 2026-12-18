from typing import Any, ClassVar, NamedTuple, cast

from lncrawler_api.models import Chapter, ReadingHistory
from lncrawler_api.payloads import _repr
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads.chapters import ChapterPayload

# From this position on the user has finished the chapter, so Continue opens the next one.
FINISHED_POSITION = 0.95


class ResumePoint(NamedTuple):
    """The chapter Continue opens and how far through it the user is."""

    chapter: Chapter
    progress: float


class ReadingResumePayload(ProfiledPayload[ResumePoint]):
    """What Continue opens: the chapter card and how far through it (0..1)."""

    default_profile = "default"
    profiles: ClassVar[dict[str, list[str]]] = {"default": ["chapter", "progress"]}

    def get_chapter(self, obj: ResumePoint) -> dict[str, Any]:
        return self.child(ChapterPayload).build(obj.chapter)

    def get_progress(self, obj: ResumePoint) -> float:
        # Passed through as stored, so a finished chapter's resume stays the literal int 0. DRF served
        # that int too: SerializerMethodField returns get_resume's dict unchanged, and the
        # ReadingResumeSerializer's FloatField never coerces it. No served difference.
        return obj.progress


class ReadingHistoryPayload(ProfiledPayload[ReadingHistory]):
    """
    Where the user is in a novel.

    ``card`` is the pointer (default): the current chapter and the position in it. ``library`` is the progress
    a library item shows (source name and slug, unread count, latest chapter, and what Continue opens);
    ``detail`` adds the novel and source slugs.
    """

    default_profile = "card"
    profiles: ClassVar[dict[str, list[str]]] = {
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

    def build(self, obj: ReadingHistory) -> dict[str, Any]:
        # The chapter cards label their title in the source's language: hand them the source the history row
        # already selected rather than letting each chapter fetch it.
        chapter = obj.current_chapter
        if chapter is not None:
            chapter.novel_from_source = obj.source
        return super().build(obj)

    def get_id(self, obj: ReadingHistory) -> str | None:
        return _repr.uuid_str(obj.id)

    def get_current_chapter(self, obj: ReadingHistory) -> dict[str, Any] | None:
        chapter = obj.current_chapter
        if chapter is None:
            return None
        return self.child(ChapterPayload).build(chapter)

    def get_position(self, obj: ReadingHistory) -> float | None:
        return _repr.floating(obj.position)

    def get_last_read_at(self, obj: ReadingHistory) -> str | None:
        return _repr.datetime_iso(obj.last_read_at)

    def get_novel_slug(self, obj: ReadingHistory) -> str:
        return obj.novel.slug

    def get_source_slug(self, obj: ReadingHistory) -> str:
        return obj.source.source_slug

    def get_source_name(self, obj: ReadingHistory) -> str:
        return obj.source.external_source.source_name

    def _card(self, obj: ReadingHistory, chapter: Chapter) -> dict[str, Any]:
        chapter.novel_from_source = obj.source
        return self.child(ChapterPayload).build(chapter)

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

    def _resume(
        self, obj: ReadingHistory, chapter: Chapter, progress: float
    ) -> dict[str, Any]:
        chapter.novel_from_source = obj.source
        return self.child(ReadingResumePayload).build(
            ResumePoint(chapter=chapter, progress=progress)
        )

    def get_resume(self, obj: ReadingHistory) -> dict[str, Any] | None:
        """What Continue opens: the current chapter from ``position`` while the user is still in it, else the
        next chapter with content from its top. None without a current chapter, or when nothing follows."""
        if obj.current_chapter_id is None or obj.current_chapter is None:
            return None
        if obj.position < FINISHED_POSITION:
            return self._resume(obj, obj.current_chapter, obj.position)
        next_chapter = self._next_chapter(obj)
        if next_chapter is None:
            return None
        return self._resume(obj, next_chapter, 0)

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

    def get_source_latest_chapter(self, obj: ReadingHistory) -> dict[str, Any] | None:
        # The source's stored latest chapter: history querysets select it with the source.
        latest_chapter = obj.source.latest_available_chapter
        if latest_chapter is None:
            return None
        latest_chapter.novel_from_source = obj.source
        return self.child(ChapterPayload).build(latest_chapter)
