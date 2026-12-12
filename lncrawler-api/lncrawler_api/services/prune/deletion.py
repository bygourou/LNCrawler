"""Deleting a source row and moving its folder to the trash."""

import time
from collections.abc import Callable
from functools import partial

from lncrawler_api.models import NovelFromSource
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.models.sources_models import refresh_novel_adult
from lncrawler_api.services.folder_guard import FolderBusy, locked_move
from lncrawler_api.services.novel_deletion import after_source_deleted
from lncrawler_api.services.novel_operations import FileJournal, file_journal

from .common import logger
from .trash import TrashMixin


class StaleNovel(Exception):
    """The source (or its receiver) moved to another novel while the lock was taken.

    Raised by a ``prepare`` hook that re-reads the sources' novels under ``locked_move``
    (Purge v2's apply step): the pre-lock check is stale, so the moves must not run — a
    chapter of a different novel could receive them. The deletion lets it propagate (the
    transaction and the file journal have already rolled back) so the caller can record the
    attempt as failed and retry it on the next run, against the novel the source lives on now.

    ``gone``/``side`` carry which stale check fired so the caller can map the outcome:
    ``gone`` is set when the *source* row itself, or its *novel* row, no longer exists
    (the caller records ``gone`` for any side, not a failure to retry); a missing
    *target* is a retryable stale failure (``gone`` stays False), because the pre-lock
    check already refused a gone target and the next run recomputes the decision.
    ``side`` names the side that went stale: ``"source"``, ``"target"`` or ``"novel"``
    (the novel itself is gone, or stopped being last-source). Callers that pass no
    ``prepare`` (``empty.py``) can never raise it: both novel-gone raises below are
    guarded on ``prepare is not None``, and the no-prepare path keeps its
    ``refresh_from_db`` exactly as before. (A novel gone with a live source row is
    also unreachable there: ``NovelFromSource.novel`` is a CASCADE FK, so deleting
    the novel takes the source row with it.)
    """

    def __init__(
        self, message: str, *, gone: bool = False, side: str | None = None
    ) -> None:
        super().__init__(message)
        self.gone = gone
        self.side = side


class DeletionMixin(TrashMixin):
    def _delete_source_named(
        self,
        source: NovelFromSource,
        reason: str,
        prepare: Callable[[FileJournal], None] | None = None,
    ) -> bool:
        """Delete one source.

        Returns True when the source is (or in a dry run would be) deleted. The
        row and the folder move to the trash happen in one locked transaction: a
        failure of either undoes both, so a folder is never moved for a row that
        still exists. A novel with an active crawl is skipped (FolderBusy).

        ``prepare`` is an optional callable ``prepare(files)`` run inside that transaction,
        under the lock and before the row is deleted: Purge v2 passes the user-data move there,
        so the moves and the deletion commit together or not at all. An exception in it
        is handled like any other failure of the deletion (logged, rolled back, retried next
        run).
        """
        title = source.title
        source_name = source.external_source.source_name
        source_id = source.id
        novel_id = source.novel_id
        if not self.apply:
            self.stdout.write(
                f"  [DRY-RUN] would delete source {source_id} {title!r} "
                f"({source_name}): {reason}"
            )
        else:
            trash_path = None
            novel_deletion = None
            try:
                with file_journal() as files, locked_move(source.novel):
                    if prepare is not None:
                        # Prepare first: its in-lock re-read maps a source (or,
                        # by cascade, its novel) deleted since the pre-lock
                        # re-read to StaleNovel before anything touches
                        # ``novel_path`` — a refresh here would instead raise
                        # Novel.DoesNotExist into the generic handler below
                        # and record a benign both-gone as a failure.
                        prepare(files)
                        novel = Novel.objects.filter(pk=novel_id).first()
                        if novel is None:
                            raise StaleNovel(
                                f"novel {novel_id} no longer exists: source "
                                f"{source_id} and its novel are gone",
                                gone=True,
                                side="novel",
                            )
                        # Under the lock: the folder name may have changed
                        # since the scan, and ``source_path`` reads it through
                        # the novel.
                        source.novel = novel
                    else:
                        source.novel.refresh_from_db(fields=["novel_path"])
                    rel = source.source_path
                    # Unlink the folder first: delete() would rmtree it otherwise.
                    source.source_folder = None
                    source.save(update_fields=["source_folder"])
                    source.delete(files=files)
                    refresh_novel_adult([novel_id])  # type: ignore[no-untyped-call]  # refresh_novel_adult is untyped in models.sources_models (cross-group)
                    trash_path = self._move_to_trash(rel, files) if rel else None
                    # Last source of its novel: the novel goes too, its folder to the trash.
                    novel_deletion = after_source_deleted(
                        novel_id,
                        trash=partial(self._move_to_trash, files=files),
                        files=files,
                    )
            except StaleNovel:
                # Not a failure of the deletion itself: the caller records it as one (stale
                # novel, retried next run) and the rollback above has already undone the moves.
                raise
            except FolderBusy:
                # ``locked_move`` raises FolderBusy before yielding when the novel
                # row is already gone, so prepare never ran: with a prepare hook
                # that is the benign both-gone case, not a busy novel. Without
                # one (``empty.py``) the busy handling below is unchanged.
                if (
                    prepare is not None
                    and Novel.objects.filter(pk=novel_id).first() is None
                ):
                    raise StaleNovel(
                        f"novel {novel_id} no longer exists: source {source_id} "
                        f"and its novel are gone",
                        gone=True,
                        side="novel",
                    )
                self.stdout.write(
                    f"  busy, source {source_id} {title!r} kept for a later run"
                )
                return False
            except Exception as exc:  # noqa: BLE001 -- a failed deletion is logged and the source kept, never propagated
                logger.error(
                    "prune_library: failed deleting source %s: %s", source_id, exc
                )
                return False

            self._audit(
                {
                    "kind": "source",
                    "id": source_id,
                    "title": title,
                    "source_name": source_name,
                    "reason": reason,
                    "trash_path": trash_path,
                }
            )
            if novel_deletion is not None:
                self._audit(
                    {
                        "kind": "novel",
                        "id": novel_id,
                        "reason": "last source deleted",
                        "trash_path": novel_deletion.trash_path,
                    }
                )
            self.stdout.write(
                self.style.SUCCESS(
                    f"  deleted source {source_id} {title!r} ({source_name}): {reason}"
                )
            )
        self.deleted += 1
        self._maybe_sleep()
        return True

    def _maybe_sleep(self) -> None:
        if self.apply and self.sleep > 0:
            time.sleep(self.sleep)
