"""Reading history: where each user is in each novel."""

from uuid import UUID

from django.db import transaction
from django.db.models import Prefetch, QuerySet
from rest_framework.exceptions import NotFound

from auth_app.models import CustomUser
from lncrawler_api.errors import ConflictError
from lncrawler_api.models import Chapter, Novel, NovelFromSource
from lncrawler_api.models.users_models import ReadingHistory
from lncrawler_api.utils import resolve_novel_slug
from lncrawler_api.utils.novel_resolution import get_chapter_or_404, get_source_or_404
from lncrawler_api.utils.query_helpers import exclude_adult, novel_queryset


def set_reading_position(
    user: CustomUser,
    novel: Novel,
    source: NovelFromSource,
    chapter: Chapter,
    position: float,
    forward_only: bool = False,
) -> ReadingHistory:
    """Point the user's reading history of ``novel`` at ``chapter``, ``position`` (0 to 1) into it.

    With ``forward_only``, a row already further on stays as it is: a chapter before its current one, or the
    same chapter at or past ``position``. The row is locked for the check, so concurrent saves cannot both
    pass it. Returns the row.
    """
    position = min(max(position, 0), 1)
    with transaction.atomic():
        reading_history, created = ReadingHistory.objects.get_or_create(
            user=user,
            novel=novel,
            defaults={
                "source": source,
                "current_chapter": chapter,
                "position": position,
            },
        )
        if created:
            return reading_history
        reading_history = (
            ReadingHistory.objects.select_for_update(of=("self",))
            .select_related("current_chapter")
            .get(pk=reading_history.pk)
        )
        current = reading_history.current_chapter
        if (
            forward_only
            and current is not None
            and (
                chapter.chapter_id < current.chapter_id
                or (
                    chapter.chapter_id == current.chapter_id
                    and position <= reading_history.position
                )
            )
        ):
            return reading_history
        reading_history.source = source
        reading_history.current_chapter = chapter
        reading_history.position = position
        reading_history.save()
    return reading_history


def history_queryset(user: CustomUser) -> QuerySet[ReadingHistory]:
    """The viewer's reading entries, newest first, card-prefetched."""
    return (
        exclude_adult(ReadingHistory.objects.filter(user=user), user, "novel__")
        .order_by("-last_read_at", "pk")
        .prefetch_related(
            Prefetch(
                "novel",
                queryset=novel_queryset(Novel.objects.all(), user),
                to_attr="history_card_novel",
            )
        )
    )


def delete_history(user: CustomUser, history_id: UUID) -> None:
    """Delete one of ``user``'s reading history entries, or 404."""
    try:
        ReadingHistory.objects.get(id=history_id, user=user).delete()
    except ReadingHistory.DoesNotExist:
        raise NotFound("Reading history entry not found") from None


def save_reading_position(
    user: CustomUser,
    novel_slug: str,
    source_slug: str,
    chapter_number: int,
    progress: float,
) -> ReadingHistory:
    """Point ``user``'s history at ``chapter_number`` (aliases followed).

    A chapter without content is a 409; unknown novel/source/chapter a 404.
    """
    novel = resolve_novel_slug(novel_slug)
    source = get_source_or_404(novel, source_slug)
    chapter = get_chapter_or_404(source, chapter_number)
    if not chapter.has_content:
        raise ConflictError("This chapter has no content to read.")
    return set_reading_position(user, novel, source, chapter, progress)
