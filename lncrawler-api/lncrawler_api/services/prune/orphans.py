"""Phase 1: novels with no source left."""

from datetime import datetime
from functools import partial
from uuid import UUID

from django.db import transaction
from django.db.models import Exists, OuterRef

from lncrawler_api.models import Novel, NovelAlias, NovelFromSource
from lncrawler_api.services.folder_guard import FolderBusy
from lncrawler_api.services.merge_service import move_user_data
from lncrawler_api.services.novel_deletion import delete_novel
from lncrawler_api.services.novel_operations import file_journal

from .common import logger
from .cursor import CursorMixin
from .deletion import DeletionMixin


def _user_data_counts(novel: Novel) -> dict[str, int]:
    """How many rows of user data a deletion of ``novel`` takes with it, by kind."""
    return {
        "bookmarks": novel.bookmarked_by_users.count(),  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        "reviews": novel.reviews.count(),  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        "comments": novel.comments.count(),  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        "reading_list_items": novel.in_reading_lists.count(),  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        "ratings": novel.ratings.count(),  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
    }


def _alias_target(novel: Novel, age_cutoff: datetime) -> Novel | None:
    """The novel this orphan's slug redirects to, when a merge recorded one.

    A merge leaves ``NovelAlias`` rows so a crawl of the discarded name attaches to
    the survivor. A sourceless novel with such a redirect is a discarded copy: the
    user data still attached to it belongs to the survivor, not to the trash.

    A survivor that is itself a sourceless novel past the cutoff is no survivor: this
    same phase is about to delete it (rows are windowed by uuid, so the order is not
    known here), and moving the rows there would only record an audit entry naming a
    novel deleted in the same run.
    """
    alias = (
        NovelAlias.objects.filter(slug=novel.slug)
        .exclude(novel_id=novel.pk)
        .select_related("novel")
        .first()
    )
    if alias is None:
        return None
    target = alias.novel
    if (
        target.created_at < age_cutoff
        and not NovelFromSource.objects.filter(novel_id=target.pk).exists()
    ):
        return None
    return target


class OrphanNovelsMixin(CursorMixin, DeletionMixin):
    def _phase_orphan_novels(self) -> None:
        """Delete novels that have no source, with their user data (bookmarks, reviews, lists, comments).

        A novel without a source is not readable anywhere: the same rule as deleting a novel's last
        source. Its folder goes to the prune trash, like the source folders of the other phases. The
        audit entry and the dry-run line count the user data that goes with each novel. A novel whose
        slug a merge redirected elsewhere moves that user data to the surviving novel first, in the
        same transaction as the deletion, and only the rest is deleted.
        """
        self.stdout.write("Phase 1: orphan novels")
        orphans = self._sample(
            Novel.objects.filter(
                ~Exists(NovelFromSource.objects.filter(novel_id=OuterRef("pk"))),
                created_at__lt=self.age_cutoff,
            )
        )
        examined = 0
        last_pk: UUID | None = None
        for novel in self._window(orphans, "novel").iterator():
            last_pk = novel.pk
            examined += 1
            nid, ntitle = novel.id, str(novel)
            counts = _user_data_counts(novel)
            summary = ", ".join(f"{name} {count}" for name, count in counts.items())
            target = _alias_target(novel, self.age_cutoff)
            moved = (
                f"; user data to novel {target.pk} {str(target)!r}"
                if target is not None
                else ""
            )
            if not self.apply:
                self.stdout.write(
                    f"  [DRY-RUN] would delete novel {nid} {ntitle!r} "
                    f"(folder {novel.novel_path!r}; {summary}{moved})"
                )
            else:
                try:
                    # One transaction: a folder that turns out busy leaves the user data in place.
                    with file_journal() as files, transaction.atomic():
                        if target is not None:
                            move_user_data(novel, target)
                        trash_path = delete_novel(
                            novel,
                            trash=partial(self._move_to_trash, files=files),
                            files=files,
                        )
                except FolderBusy:
                    self.stdout.write(
                        f"  busy, novel {nid} {ntitle!r} kept for a later run"
                    )
                    continue
                except Exception as exc:  # noqa: BLE001 -- failed prune deletion is logged and skipped
                    logger.error(
                        "prune_library: failed deleting novel %s: %s", nid, exc
                    )
                    continue
                self._audit(
                    {
                        "kind": "novel",
                        "id": nid,
                        "title": ntitle,
                        "reason": "orphan",
                        "user_data": counts,
                        "moved_to": None if target is None else target.pk,
                        "trash_path": trash_path,
                    }
                )
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  deleted novel {nid} {ntitle!r} ({summary}{moved})"
                    )
                )
            self.deleted += 1
            self._maybe_sleep()
        self._advance("novel", last_pk, examined)
