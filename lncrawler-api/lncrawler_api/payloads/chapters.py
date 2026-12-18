from decimal import Decimal
from typing import Any, ClassVar, TypedDict, cast

from django.db.models import QuerySet, Subquery

from lncrawler_api.models import Chapter
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.payloads import _repr
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.utils import build_media_url
from lncrawler_api.utils.chapter_access import display_number


class _NeighbourRow(TypedDict):
    prev_chapter: int | None
    next_chapter: int | None
    next_chapter_number: Decimal | None
    prev_chapter_id: int | None
    next_chapter_id: int | None


class ChapterTopCommentPayload(ProfiledPayload[Comment]):
    """The highest-voted root comment on a chapter, as summarized for the reader."""

    default_profile = "summary"
    profiles: ClassVar[dict[str, list[str]]] = {
        "summary": ["id", "author_name", "message", "contains_spoiler", "vote_score"],
    }

    def get_id(self, obj: Comment) -> str | None:
        return _repr.char(obj.id)

    def get_author_name(self, obj: Comment) -> str | None:
        return _repr.char(obj.author_name)

    def get_message(self, obj: Comment) -> str | None:
        # A spoiler's text stays hidden in the summary; the flag tells the reader why.
        return _repr.char(None if obj.contains_spoiler else obj.message[:160])

    def get_contains_spoiler(self, obj: Comment) -> bool | None:
        return _repr.boolean(obj.contains_spoiler)

    def get_vote_score(self, obj: Comment) -> int | None:
        return _repr.integer(obj.vote_score)


class ChapterPayload(ProfiledPayload[Chapter]):
    """
    Chapter information, as the chapter endpoints send it.

    ``card`` is the lightweight chapter row (default); ``content`` adds the
    chapter body, navigation and the comment summary of the chapter.
    """

    default_profile = "card"
    profiles: ClassVar[dict[str, list[str]]] = {
        "card": [
            "id",
            "chapter_id",
            "number",
            "title",
            "display_title",
            "url",
            "volume",
            "volume_title",
            "has_content",
        ],
        "content": [
            "id",
            "chapter_id",
            "number",
            "title",
            "display_title",
            "url",
            "novel_title",
            "novel_id",
            "novel_slug",
            "source_id",
            "source_name",
            "source_slug",
            "language",
            "body",
            "prev_chapter",
            "next_chapter",
            "next_chapter_number",
            "prev_chapter_id",
            "next_chapter_id",
            "images_path",
            "source_overview_image_url",
            "comment_count",
            "top_comment",
        ],
        "unavailable": [
            "chapter_id",
            "number",
            "title",
            "display_title",
            "novel_title",
            "prev_chapter",
            "next_chapter",
        ],
    }

    def get_id(self, obj: Chapter) -> int | None:
        return _repr.integer(obj.id)

    def get_chapter_id(self, obj: Chapter) -> int | None:
        return _repr.integer(obj.chapter_id)

    def get_title(self, obj: Chapter) -> str | None:
        return _repr.char(obj.title)

    def get_url(self, obj: Chapter) -> str | None:
        return _repr.char(obj.url)

    def get_volume(self, obj: Chapter) -> int | None:
        return _repr.integer(obj.volume)

    def get_volume_title(self, obj: Chapter) -> str | None:
        return _repr.char(obj.volume_title)

    def get_has_content(self, obj: Chapter) -> bool | None:
        return _repr.boolean(obj.has_content)

    def get_display_title(self, obj: Chapter) -> str:
        return obj.display_title

    def get_number(self, obj: Chapter) -> int | float:
        """The number readers see: the parsed/site number, else the position."""
        return display_number(obj)

    def get_body(self, obj: Chapter) -> str | None:
        return cast("str | None", obj.body)

    def _neighbours(self, obj: Chapter) -> _NeighbourRow:
        # Every neighbour value comes from one SELECT, memoized on the chapter
        # so the prev/next fields of a single response cost one query.
        cached = getattr(obj, "_neighbours", None)
        if cached is not None:
            return cast(_NeighbourRow, cached)

        siblings = Chapter.objects.filter(novel_from_source_id=obj.novel_from_source_id)

        def first_id(qs: QuerySet[Chapter]) -> Subquery:
            return Subquery(qs.values("chapter_id")[:1])

        # The chapter the next link opens: the first one with content after this one.
        next_available = siblings.filter(
            chapter_id__gt=obj.chapter_id, has_content=True
        ).order_by("chapter_id")

        row = (
            Chapter.objects.filter(pk=obj.pk)
            .values(
                prev_chapter=first_id(
                    siblings.filter(
                        chapter_id__lt=obj.chapter_id, has_content=True
                    ).order_by("-chapter_id")
                ),
                next_chapter=first_id(next_available),
                # That chapter's stored number, so its display number costs no second query.
                next_chapter_number=Subquery(next_available.values("number")[:1]),
                # Immediate neighbour regardless of content, so the reader can detect a
                # gap between the current chapter and the next/prev *available* one.
                prev_chapter_id=first_id(
                    siblings.filter(chapter_id__lt=obj.chapter_id).order_by(
                        "-chapter_id"
                    )
                ),
                next_chapter_id=first_id(
                    siblings.filter(chapter_id__gt=obj.chapter_id).order_by(
                        "chapter_id"
                    )
                ),
            )
            .first()
        )
        if row is None:
            row = {
                "prev_chapter": None,
                "next_chapter": None,
                "next_chapter_number": None,
                "prev_chapter_id": None,
                "next_chapter_id": None,
            }
        cast(
            Any, obj
        )._neighbours = row  # memoized dynamic attribute, not a model field
        return cast(_NeighbourRow, row)

    def get_prev_chapter(self, obj: Chapter) -> int | None:
        return self._neighbours(obj)["prev_chapter"]

    def get_next_chapter(self, obj: Chapter) -> int | None:
        return self._neighbours(obj)["next_chapter"]

    def get_next_chapter_number(self, obj: Chapter) -> int | float | None:
        """The number readers see for the next available chapter (``display_number``), else None.

        The reader's end-of-chapter block labels the link with the number the chapter list
        shows, not the chapter's position, which differ on a v3 source.
        """
        row = self._neighbours(obj)
        if row["next_chapter"] is None:
            return None
        # An unsaved Chapter from the same SELECT's columns is exactly what
        # ``display_number`` reads (``number``, else the position), so this costs no query.
        return display_number(
            Chapter(chapter_id=row["next_chapter"], number=row["next_chapter_number"])
        )

    def get_prev_chapter_id(self, obj: Chapter) -> int | None:
        return self._neighbours(obj)["prev_chapter_id"]

    def get_next_chapter_id(self, obj: Chapter) -> int | None:
        return self._neighbours(obj)["next_chapter_id"]

    def get_novel_title(self, obj: Chapter) -> str:
        return obj.novel_from_source.title

    def get_novel_id(self, obj: Chapter) -> str:
        return str(obj.novel_from_source.novel.id)

    def get_novel_slug(self, obj: Chapter) -> str:
        return obj.novel_from_source.novel.slug

    def get_source_id(self, obj: Chapter) -> str:
        return str(obj.novel_from_source.id)

    def get_source_name(self, obj: Chapter) -> str:
        return obj.novel_from_source.external_source.source_name

    def get_source_slug(self, obj: Chapter) -> str:
        return obj.novel_from_source.source_slug

    def get_language(self, obj: Chapter) -> str:
        return obj.novel_from_source.language

    def get_images_path(self, obj: Chapter) -> str | None:
        if obj.images:  # no need if no images
            return build_media_url(f"{obj.novel_from_source.source_path}/images")
        return None

    def get_source_overview_image_url(self, obj: Chapter) -> str | None:
        return build_media_url(obj.novel_from_source.overview_picture_path)

    def get_comment_count(self, obj: Chapter) -> int:
        # Every comment on this chapter number, across all sources, replies included.
        return Comment.objects.for_chapter_number(
            obj.novel_from_source.novel_id, obj.chapter_id
        ).count()

    def get_top_comment(self, obj: Chapter) -> dict[str, Any] | None:
        # Highest vote score among the root comments, newest first on ties.
        top = (
            Comment.objects.for_chapter_number(
                obj.novel_from_source.novel_id, obj.chapter_id
            )
            .roots()
            .ranked()
            .first()
        )
        if top is None:
            return None
        return self.child(ChapterTopCommentPayload).build(top)
